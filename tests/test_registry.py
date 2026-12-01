"""分散式第 1 階段（D178）：模組一多也不慢。
登記表記住每個 iplot.py 讀出來的資訊，沒改過就不再解析；工作程序只拿用到的 memory，交回時只帶變了的。"""

import json
import os
import time

import pytest
from conftest import FakeView, make_module

from core import memory, scan, worker
from core.core import Core
from core.types import DEFAULT_CONFIG


@pytest.fixture
def counted(monkeypatch):
    """數 iplot.py 被 ast 解析了幾次；登記表從空的開始。"""
    calls = []
    real = scan.read_meta
    monkeypatch.setattr(scan, "METAS", {})
    monkeypatch.setattr(scan, "read_meta", lambda file: calls.append(file) or real(file))
    return calls


def test_a_second_lookup_parses_nothing(home, counted):
    for i in range(5):
        make_module(home / "modules", f"m{i}", f'PROVIDES = {{"r{i}": "run"}}\ndef run(app):\n    pass\n')
    core = Core(home, DEFAULT_CONFIG, FakeView())
    assert [m.name for m in core.providers("r3")] == ["m3"]
    assert len(counted) == 5
    assert [m.name for m in core.providers("r4")] == ["m4"]
    assert len(counted) == 5  # 沒改過：一個都不重新解析


def test_an_edited_module_is_read_again(home, counted):
    folder = make_module(home / "modules", "A", 'def run(app):\n    pass\n')
    core = Core(home, DEFAULT_CONFIG, FakeView())
    assert core.providers("x") == []
    (folder / "iplot.py").write_text('PROVIDES = {"x": "run"}\ndef run(app):\n    pass\n', encoding="utf-8")
    st = (folder / "iplot.py").stat()
    os.utime(folder / "iplot.py", ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))  # 檔案系統的時間解析度不夠細也要認得
    assert [m.name for m in core.providers("x")] == ["A"]
    assert len(counted) == 2


def test_the_scan_still_sees_icons_children_and_skips_what_is_not_a_module(home, counted):
    a = make_module(home / "modules", "A")
    (a / "icon.png").write_bytes(b"png")
    make_module(a, "子")
    (home / "modules" / "不是模組").mkdir()
    (home / "modules" / ".藏起來").mkdir()
    make_module(home / "modules" / ".藏起來", "X")
    (home / "modules" / "大寫").mkdir()
    (home / "modules" / "大寫" / "iPLoT.py").write_text("", encoding="utf-8")
    [group] = scan.find_modules(scan.roots_from_config(home, ("modules",)))
    [info] = group.modules
    assert info.name == "A" and info.has_children and info.icon_file == a / "icon.png"
    assert [m.name for m in scan.find_children(a, info.root)] == ["子"]


def test_a_thousand_modules_are_found_quickly_once_registered(home, counted):
    for i in range(1000):
        make_module(home / "modules", f"m{i:04d}", f'PROVIDES = {{"r{i}": "run"}}\n')
    core = Core(home, DEFAULT_CONFIG, FakeView())
    core.providers("r1")
    start = time.perf_counter()
    found = core.providers("r999")
    took = time.perf_counter() - start
    assert [m.name for m in found] == ["m0999"] and len(counted) == 1000
    assert took < 0.5, f"找一次角色花了 {took:.3f} 秒"  # 本機約 0.025 秒；以前每次都全部重新解析，約 0.6 秒


def test_the_worker_asks_for_a_memory_only_when_a_module_uses_it():
    asked = []
    stored = {"/A": json.dumps({"n": 1}), "/B": json.dumps({"n": 7})}
    memories = memory.Memories(lambda folder: asked.append(folder) or stored.get(folder), {"/A": stored["/A"]})
    assert memories.setdefault("/A", {}) == {"n": 1} and asked == []
    assert memories.setdefault("/B", {}) == {"n": 7} and asked == ["/B"]
    assert memories.setdefault("/C", {}) == {} and asked == ["/B", "/C"]


def test_the_worker_hands_back_only_what_changed():
    """以前整份帶回去：頁面開著的模組關掉時，會把開始時那份舊的 memory 蓋回別的程序已經改過的。"""
    memories = memory.Memories(lambda folder: json.dumps({"n": 7}), {"/A": json.dumps({"n": 1})})
    memories.setdefault("/A", {})["n"] = 2
    memories.setdefault("/B", {})  # 拿了但沒改
    memories.setdefault("/C", {})["new"] = True
    changed, bad = memories.changed()
    assert set(changed) == {"/A", "/C"} and bad == []
    assert json.loads(changed["/A"]) == {"n": 2}


def test_a_memory_that_cannot_be_restored_starts_empty():
    for text in ("not json", "[1, 2]", None):
        assert memory.Memories(lambda folder, text=text: text, {}).setdefault("/A", {}) == {}


def test_the_panel_side_answers_a_memory_request_from_disk(home):
    core = Core(home, DEFAULT_CONFIG, FakeView())
    (home / "A").mkdir()
    memory.write(home / "A", json.dumps({"n": 3}))
    replies = []

    class Pipe:
        def send(self, message):
            replies.append(message)

    worker._serve(core, Pipe(), 1, "memory", (home / "A",))
    worker._serve(core, Pipe(), 2, "memory", (home / "B",))
    assert replies == [("res", 1, True, '{"n": 3}'), ("res", 2, True, None)]
