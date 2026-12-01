"""app.memory 存在模組自己的 .local/memory.json，iPLoT 重開還在；只收 JSON（D180）。"""

import json

from conftest import FakeView, make_module

from core import memory
from core.core import Core
from core.types import DEFAULT_CONFIG

COUNT = 'def run(app):\n    app.memory["n"] = app.memory.get("n", 0) + 1\n    return app.memory["n"]\n'


def press(core, name):
    return core.press(next(m for g in core.top() for m in g.modules if m.name == name))


def test_memory_survives_a_restart(home):
    folder = make_module(home / "modules", "數", COUNT)
    assert press(Core(home, DEFAULT_CONFIG, FakeView()), "數").value == 1
    assert json.loads((folder / ".local" / "memory.json").read_text(encoding="utf-8")) == {"n": 1}
    again = Core(home, DEFAULT_CONFIG, FakeView())  # iPLoT 關掉再開
    assert press(again, "數").value == 2 and press(again, "數").value == 3


def test_a_module_that_never_writes_memory_gets_no_file(home):
    folder = make_module(home / "modules", "靜", "def run(app):\n    return len(app.memory)\n")
    press(Core(home, DEFAULT_CONFIG, FakeView()), "靜")
    assert not (folder / ".local").exists()


def test_a_value_that_is_not_json_is_not_saved_and_is_said_once(home):
    folder = make_module(home / "modules", "壞", 'def run(app):\n    app.memory["ok"] = 1\n    app.memory["s"] = {1, 2}\n')
    make_module(home / "modules", "別", "def run(app):\n    pass\n")
    view = FakeView()
    core = Core(home, DEFAULT_CONFIG, view)
    press(core, "壞")
    assert not (folder / ".local" / "memory.json").exists()  # 整份不存，不存一半
    assert sum("「壞」的 app.memory" in line for line in view.logs) == 1
    press(core, "別")  # 退回上一次存的：按別的模組不會再說一次
    assert sum("「壞」的 app.memory" in line for line in view.logs) == 1


def test_a_change_written_by_another_process_is_seen(home):
    """工作程序（或另一個面板）寫過磁碟：主程序下次拿到的是新的，不是手上那份舊的。"""
    folder = make_module(home / "modules", "數", COUNT)
    core = Core(home, DEFAULT_CONFIG, FakeView())
    press(core, "數")
    memory.write(folder, json.dumps({"n": 10}))
    assert press(core, "數").value == 11


def test_a_memory_that_cannot_be_written_is_said(home, monkeypatch):
    make_module(home / "modules", "數", COUNT)
    view = FakeView()

    def fail(folder, text):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(memory, "write", fail)
    assert press(Core(home, DEFAULT_CONFIG, view), "數").value == 1  # 模組照常跑完
    assert any("存不進它的 .local/memory.json" in line for line in view.logs)


def test_dump_takes_only_json(tmp_path):
    assert memory.dump({"a": [1, "二", None, {"b": True}]}) == '{"a": [1, "二", null, {"b": true}]}'
    for bad in ({"p": tmp_path}, {"s": {1}}, {"f": float("nan")}, {1: "整數鍵"}, {"x": {1: 1, "a": 2}}):
        assert memory.dump(bad) is None, bad


def test_write_leaves_no_temporary_file(tmp_path):
    memory.write(tmp_path, '{"n": 1}')
    memory.write(tmp_path, '{"n": 2}')
    assert sorted(p.name for p in (tmp_path / ".local").iterdir()) == ["memory.json"]
    assert memory.load(memory.read(tmp_path)) == {"n": 2}
