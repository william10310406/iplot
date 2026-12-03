"""守門（D196）：從工作坊裝來的模組守兩條硬底線，不能動自己以外的東西、不能偷連外網；連外網是公開申報（NET），
抓的是「表面一套、背地一套」。audit hook 裝了就拿不掉，所以每個情境在自己的程序裡跑。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from core import guard

KERNEL = Path(__file__).resolve().parent.parent / "modules" / "核心"
RUN = """
import json, runpy, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from core.guard import Guard
said = []
home, folder = Path(sys.argv[2]), Path(sys.argv[3])
fence = Guard(home, folder, "外來", said.append)
for picked in sys.argv[4:]:
    fence.picked("choose_folder", picked)  # 像使用者在對話框選了這個資料夾
fence.install()
out = runpy.run_path(str(folder / "iplot.py"))["result"]
print(json.dumps({"out": out, "said": said}))
"""


def guarded(home: Path, body: str, net: str = "", picked: tuple = ()) -> dict:
    """在 home/modules/外來/ 放一個模組，用守門跑它的 iplot.py；回它記下的結果與訊息區說的話。"""
    folder = home / "modules" / "外來"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".origin").write_text("工作坊", encoding="utf-8")
    code = "result = {}\n" + (f"NET = {net}\n" if net else "") + body
    (folder / "iplot.py").write_text(code, encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", RUN, str(KERNEL), str(home), str(folder), *map(str, picked)], capture_output=True, text=True, timeout=60)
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


def test_what_another_iplot_module_does_for_it_is_that_modules_business(tmp_path):
    helper = tmp_path / "modules" / "幫手"
    helper.mkdir(parents=True)
    (helper / "helper_tool.py").write_text("def save(path):\n    open(path, 'w').write('1')\n", encoding="utf-8")
    body = (f"import sys\nsys.path.insert(0, {str(helper)!r})\nimport helper_tool\n"
            + attempt("by_helper", f"helper_tool.save({str(tmp_path / 'shared.txt')!r})"))
    assert guarded(tmp_path, body)["out"] == {"by_helper": "ok"}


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
