"""每按一次、每次角色被叫，記一筆事件到 .local/events/（D182）：只記形狀、只有主程序寫。"""

import json

from conftest import FakeView, make_module

from core import events
from core.core import Core
from core.types import DEFAULT_CONFIG


def press(core, name):
    return core.press(next(m for g in core.top() for m in g.modules if m.name == name))


def written(home):
    return [json.loads(line) for f in sorted((home / ".local" / "events").glob("*.jsonl"))
            for line in f.read_text(encoding="utf-8").splitlines()]


def test_a_press_and_the_role_it_calls_are_both_recorded(home):
    make_module(home / "modules", "叫", 'NEEDS = ("加",)\ndef run(app):\n    return app.call("加", "秘密的字", 2)\n')
    b = make_module(home / "modules", "答", 'PROVIDES = {"加": "add"}\ndef add(app, text, n):\n    return [text] * n\n')
    (b / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n## [1.2.0] - 2026-12-01\n", encoding="utf-8")
    assert press(Core(home, DEFAULT_CONFIG, FakeView()), "叫").value == ["秘密的字", "秘密的字"]
    call, top = written(home)
    assert (call["module"], call["kind"], call["role"], call["handler"], call["caller"]) == ("答", "call", "加", "add", "叫")
    assert call["ver"] == "1.2.0" and call["args"] == ["str", "int"] and call["result"] == {"type": "list", "size": 2}
    assert (top["module"], top["kind"], top["role"], top["caller"], top["ok"], top["error"]) == ("叫", "press", None, None, True, None)
    assert top["run"] == call["run"] and top["source"] == "user" and top["privacy"] == "shared" and top["v"] == 1
    assert "秘密的字" not in json.dumps(written(home), ensure_ascii=False)  # 只記形狀，不記內容


def test_an_error_is_recorded_by_kind(home):
    make_module(home / "modules", "壞", "def run(app):\n    return 1 / 0\n")
    press(Core(home, DEFAULT_CONFIG, FakeView()), "壞")
    (event,) = written(home)
    assert event["ok"] is False and event["error"] == "ZeroDivisionError"


def test_a_simulated_user_stamps_its_events(home, monkeypatch):
    monkeypatch.setenv("IPLOT_EVENT_SOURCE", "synthetic")
    monkeypatch.setenv("IPLOT_EVENT_TAGS", '{"persona": "大一新生", "run_id": "r1"}')
    make_module(home / "modules", "甲", "def run(app):\n    pass\n")
    press(Core(home, DEFAULT_CONFIG, FakeView()), "甲")
    (event,) = written(home)
    assert event["source"] == "synthetic" and event["tags"] == {"persona": "大一新生", "run_id": "r1"}


def test_events_that_cannot_be_written_are_said_once_and_do_not_stop_modules(home, monkeypatch):
    make_module(home / "modules", "甲", "def run(app):\n    return 1\n")
    view = FakeView()
    core = Core(home, DEFAULT_CONFIG, view)

    def fail(home, found):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(events, "write", fail)
    assert press(core, "甲").value == 1 and press(core, "甲").value == 1
    assert sum("使用紀錄寫不進" in line for line in view.logs) == 1


def test_a_worker_hands_its_events_back_instead_of_writing(home):
    core = Core(home, DEFAULT_CONFIG, FakeView(), remote=lambda *a: None)
    make_module(home / "modules", "甲", "def run(app):\n    pass\n")
    press(core, "甲")
    assert [e["module"] for e in core.events] == ["甲"] and not (home / ".local").exists()


def test_shape_never_keeps_content():
    assert events.shape("密碼123") == {"type": "str", "size": 5}
    assert events.shape(3) == {"type": "int"}
