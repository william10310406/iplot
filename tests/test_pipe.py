"""管道上只走 JSON（D201）：列出來的幾種資料原樣來回，其他的說得出是什麼；對方送來看不懂的，不執行、不讓面板跟著壞。
另外守著「更新」換了磁碟上的核心、面板還沒重新啟動的那一段：舊面板配新工作程序，每個模組（包括「重新啟動」）照樣按得動。"""

import io
import json
import math
import os
import pickle
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FakeView, make_module
from test_workshop_every_core import TAGS

from core import pipe, worker
from core.core import Core
from core.pipe import BadMessage, NotPassable, Pipe
from core.scan import module_info
from core.types import DEFAULT_CONFIG, ErrorInfo, Meta, Result

ROOT = Path(__file__).resolve().parents[1]


def frame(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def receive(data: bytes):
    return Pipe(io.BytesIO(data), io.BytesIO()).recv()


def across(value):
    """value 送過一條管道之後的樣子。"""
    out = io.BytesIO()
    Pipe(io.BytesIO(), out).send(value)
    json.loads(out.getvalue()[4:])  # 走的真的是 JSON
    return receive(out.getvalue())


ERROR = ErrorInfo("KeyError", "'a'", Path("/x/iplot.py"), 3, "Traceback…", "module", "W")
VALUES = [
    None, True, 0, -7, 2 ** 70, -(3 ** 20000), 1.5, "字", "\udce9", "", b"\x00\xff", [], (), {}, set(), [1, [2, (3,)]], (1, "二", None), {"a": 1, 2: (3,), (4, 5): None},
    {"tuple": [1]}, {"path": "/x"}, {1, 2}, frozenset({"a"}), Path("/x/中文 檔.txt"), ERROR, Result(False, ERROR, 0.5, "out"),
    Result(True, None, 0.0, "", {"n": [Path("a")]}), DEFAULT_CONFIG, {Path("/m"): ((1, 2, 3), Meta(None, "", True, False, None, provides=(("a", "b"),)))},
]


@pytest.mark.parametrize("value", VALUES, ids=lambda v: repr(v)[:40] if not isinstance(v, int) else hex(v)[:20])
def test_every_listed_kind_comes_back_the_same(value):
    back = across(value)
    assert back == value and type(back) is type(value)


def test_infinite_and_nan_floats_come_back():
    assert across([math.inf, -math.inf]) == [math.inf, -math.inf] and math.isnan(across(math.nan))


@pytest.mark.parametrize("exc", [ValueError("壞了", 3), AttributeError("x"), KeyError("k"), FileNotFoundError(2, "No such file", "/x/a"),
                                 UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")], ids=repr)
def test_builtin_exceptions_come_back_as_the_same_type(exc):
    back = across(exc)
    assert type(back) is type(exc) and str(back) == str(exc)


def test_other_exceptions_come_back_as_the_nearest_builtin_with_their_message():
    class Mine(LookupError):
        pass

    class Picky(UnicodeDecodeError):
        def __init__(self):
            super().__init__("utf-8", b"", 0, 1, "挑剔")

    back = across(Mine("找不到"))
    assert type(back) is LookupError and str(back) == "找不到"
    assert "挑剔" in str(across(Picky()))  # 內建的那一種自己建不起來：還是有一個帶著原句的例外，不會卡住
    assert str(across(ValueError(object))) == str(object)  # 參數是傳不了的東西：換成它的文字


def test_what_cannot_cross_says_which_type():
    loop: list = []
    loop.append(loop)
    for value, kind in [(lambda: 0, "function"), ([1, {"a": object()}], "object"), (loop, "自己"), ({"m": sys}, "module")]:
        with pytest.raises(NotPassable, match=kind):
            across(value)


def test_a_message_over_the_limit_is_neither_sent_nor_read(monkeypatch):
    monkeypatch.setattr(pipe, "LIMIT", 100)
    out = io.BytesIO()
    with pytest.raises(NotPassable, match="MB"):
        Pipe(io.BytesIO(), out).send("x" * 200)
    assert out.getvalue() == b""  # 一個位元組都沒送：之後的訊息還接得上
    source = io.BytesIO(struct.pack(">I", 101) + b"x" * 101)
    with pytest.raises(BadMessage):
        Pipe(source, io.BytesIO()).recv()
    assert source.tell() == 4  # 只看了長度，沒有把內容讀進記憶體


BAD = [b"", b"not json", b"\xff\xfe\xff", b"NaN", b'{"a": 1, "b": 2}', b"{}", b'{"nope": 1}', b'{"tuple": 5}', b'{"tuple": "ab"}', b'{"dict": [[1]]}',
       b'{"dict": [[[1], 2]]}', b'{"set": [[1]]}', b'{"bytes": "!"}', b'{"bytes": 5}', b'{"path": 5}', b'{"float": []}', b'{"record": ["Popen", []]}',
       b'{"record": ["Result", [1]]}', b'{"record": [["Result"], []]}', b'{"error": ["eval", ["1"]]}', b'{"error": ["SystemExit", []]}',
       b'{"error": ["nope", []]}', b'{"error": 5}', b"[" * 200000, pickle.dumps(("done", 1))]


@pytest.mark.parametrize("data", BAD, ids=[repr(b[:30]) for b in BAD])
def test_anything_else_is_refused(data):
    with pytest.raises(BadMessage):
        receive(frame(data))


def test_a_cut_off_message_is_the_end_of_the_pipe():
    for data in (b"", b"\x00\x00", struct.pack(">I", 9) + b"[1]"):
        with pytest.raises(EOFError):
            receive(data)


class Said:
    """假的工作程序：不管收到什麼，都照稿子回。"""

    def __init__(self, data: bytes):
        self.stdin, self.stdout, self.killed = io.BytesIO(), io.BytesIO(data), False

    def kill(self):
        self.killed = True

    def wait(self):
        return 0


def spawn(tmp_path, monkeypatch, data: bytes, args: tuple = ()):
    make_module(tmp_path / "modules", "W")
    info = module_info(tmp_path / "modules" / "W", (tmp_path / "modules").resolve(), "here")
    said, core = Said(data), Core(tmp_path, DEFAULT_CONFIG, FakeView())
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **k: said)
    return worker.spawn(core, info, "run", args), said, core


def message(value) -> bytes:
    out = io.BytesIO()
    Pipe(io.BytesIO(), out).send(value)
    return out.getvalue()


GOOD = Result(True, None, 0.0, "")
WRONG = {"不是 JSON": frame(b"?"), "空的": message(()), "不是 tuple": message([1, 2]), "沒聽過": message(("hi", 1, 2, 3)), "少一格": message(("done", GOOD)),
         "結果不是 Result": message(("done", 1, ({}, []), [])), "錯誤不是 ErrorInfo": message(("done", Result(False, "x", 0.0, ""), ({}, []), [])),
         "輸出不是文字": message(("done", Result(True, None, 0.0, 5), ({}, []), [])), "記憶不是路徑": message(("done", GOOD, ({1: "{}"}, []), [])),
         "記憶不是文字": message(("done", GOOD, ({Path("a"): 1}, []), [])), "存不了的不是路徑": message(("done", GOOD, ({}, [1]), [])),
         "事件不是清單": message(("done", GOOD, ({}, []), 5)), "要做的事不是文字": message(("req", 1, 2, ())), "參數不是 tuple": message(("req", 1, "log", 5))}


@pytest.mark.parametrize("data", WRONG.values(), ids=WRONG.keys())
def test_a_worker_that_sends_nonsense_is_stopped_and_the_panel_says_so(tmp_path, monkeypatch, data):
    result, said, core = spawn(tmp_path, monkeypatch, data)
    assert not result.ok and result.error.kind == "BadMessage" and result.error.module == "W" and said.killed
    assert core.view.logs == []


def test_a_good_answer_still_gets_through(tmp_path, monkeypatch):
    result, said, _ = spawn(tmp_path, monkeypatch, message(("done", Result(True, None, 0.1, "", [1]), ({}, []), [])))
    assert result.ok and result.value == [1] and not said.killed


def test_arguments_that_cannot_cross_become_an_error_instead_of_a_crash(tmp_path, monkeypatch):
    result, said, _ = spawn(tmp_path, monkeypatch, b"", (object(),))
    assert not result.ok and result.error.kind == "NotPassable" and "object" in result.error.message and said.killed


def test_an_answer_that_cannot_cross_is_raised_in_the_module_instead_of_hanging_it(tmp_path):
    class Odd(FakeView):
        def ask(self, *args):
            return object()

    out = io.BytesIO()
    worker._serve(Core(tmp_path, DEFAULT_CONFIG, Odd()), Pipe(io.BytesIO(), out), 4, "ask", ("?",))
    kind, n, ok, exc = receive(out.getvalue())
    assert (kind, n, ok) == ("res", 4, False) and isinstance(exc, TypeError) and "object" in str(exc)


# ── 更新了核心、面板還沒重新啟動：記憶體裡是舊面板，新開的工作程序是磁碟上的新核心 ──

OLD_PANEL = """
import json, sys
from pathlib import Path
old, new, home = map(Path, sys.argv[1:4])
sys.path.insert(0, str(old))
from core import worker
from core.core import Core
from core.scan import module_info
from core.types import DEFAULT_CONFIG
seen = {"logs": [], "restarted": 0, "reports": []}
class View:
    name = "網頁"
    def show(self, *a): pass
    def log(self, text): seen["logs"].append(text)
    def report(self, error): seen["reports"].append(f"{error.kind}: {error.message}")
    def ask(self, prompt, default=""): return "小華"
    def confirm(self, prompt): raise RuntimeError("面板壞了")
    def restart(self): seen["restarted"] += 1
worker.__file__ = str(new / "core" / "worker.py")  # 磁碟上已經換成新的
core = Core(home, DEFAULT_CONFIG, View(), separate=True)
core.rescan()
for name in ("W", "重新啟動"):
    result = core.press(module_info(home / "modules" / name, (home / "modules").resolve(), "here"))
    seen[name] = [result.ok, str(result.value)]
print(json.dumps(seen))
"""


def speaks_pickle(tag: str) -> bool:
    """這一版的面板用 pickle 跟工作程序說話。1.0.x 不算：它多傳一個 1.1.0 拿掉的 Scope，在 D201 之前更新後就已經要自己重開。"""
    ran = subprocess.run(["git", "show", f"{tag}:modules/核心/core/pipe.py"], cwd=ROOT, capture_output=True, encoding="utf-8", check=False)
    return "pickle.loads" in ran.stdout and not tag.startswith("v1.0.")


PICKLE_TAGS = [t for t in TAGS if speaks_pickle(t)]


@pytest.mark.skipif(not PICKLE_TAGS, reason="這個 clone 沒有 git tag（淺 clone）")
@pytest.mark.parametrize("tag", PICKLE_TAGS)
def test_modules_still_run_between_an_update_and_the_restart(tmp_path, tag):
    old, home = tmp_path / "old", tmp_path / "iplot"
    old.mkdir()
    archive = subprocess.run(["git", "archive", f"{tag}:modules/核心", "core"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(old)], input=archive, check=True)
    make_module(home / "modules", "W", 'def run(app):\n    app.log("嗨")\n    name = app.ask("名字？")\n    app.memory["n"] = 1\n'
                '    try:\n        app.confirm("？")\n    except RuntimeError as exc:\n        return (name, str(exc), app.module.folder)\n')
    make_module(home / "modules", "重新啟動", (ROOT / "modules" / "重新啟動" / "iplot.py").read_text(encoding="utf-8"))
    ran = subprocess.run([sys.executable, "-c", OLD_PANEL, str(old), str(ROOT / "modules" / "核心"), str(home)], capture_output=True,
                         encoding="utf-8", timeout=60, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert ran.returncode == 0, ran.stderr
    seen = json.loads(ran.stdout)
    assert seen["reports"] == [] and seen["W"][0] and "小華" in seen["W"][1] and "面板壞了" in seen["W"][1]
    assert "嗨" in seen["logs"] and seen["restarted"] == 1
    assert json.loads((home / "modules" / "W" / ".local" / "memory.json").read_text(encoding="utf-8")) == {"n": 1}


class Trap:
    """讀回來就會做事的物件：受限的讀法要在做事之前就拒絕。"""

    def __reduce__(self):
        return (time.sleep, (0,))


def test_the_transitional_reader_only_builds_the_listed_types():
    from core.oldpipe import OldPipe

    def read(value):
        return OldPipe(io.BytesIO(frame(pickle.dumps(value))), io.BytesIO()).recv()

    assert read(("start", {"home": Path("/x"), "config": DEFAULT_CONFIG, "e": [ERROR]})) == ("start", {"home": Path("/x"), "config": DEFAULT_CONFIG, "e": [ERROR]})
    assert isinstance(read(AttributeError("x")), AttributeError)
    for value in (Trap(), print, subprocess.Popen, SystemExit(1)):
        with pytest.raises(BadMessage):
            read(value)


@pytest.mark.parametrize("speak", ["Pipe", "OldPipe"])
def test_a_worker_that_cannot_read_the_panel_ends_instead_of_waiting_forever(speak):
    code = ("import io, struct, sys, time; sys.path.insert(0, sys.argv[1]); from core import worker; "
            "remote = worker.Remote(getattr(worker, sys.argv[2])(io.BytesIO(struct.pack('>I', 1) + b'?'), io.BytesIO())); remote.listen()")
    ran = subprocess.run([sys.executable, "-c", code, str(ROOT / "modules" / "核心"), speak], capture_output=True, encoding="utf-8", timeout=30)
    assert ran.returncode == 1 and "BadMessage" in ran.stderr


def test_the_guard_also_watches_what_the_transitional_pipe_inherits(monkeypatch):
    from types import SimpleNamespace

    from core.guard import Guard
    from core.oldpipe import OldPipe

    me = SimpleNamespace(asker=worker.Remote(OldPipe(io.BytesIO(), io.BytesIO())))
    before = Guard.asking(me)
    monkeypatch.setattr(Pipe, "send", lambda self, message: None)
    assert Guard.asking(me) != before
