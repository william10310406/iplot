"""「意外」模組（D193）：每個模組是一個神經元，記憶來自核心的使用紀錄；面板最上面那一排、🎲、可關、按了東西才換、被忽略就少出。"""
import importlib.util
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "modules" / "意外"
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone(timedelta(hours=8)))


def _load(name):
    sys.path.insert(0, str(FOLDER))
    try:
        spec = importlib.util.spec_from_file_location(f"hint_test_{name}", FOLDER / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(FOLDER))


@pytest.fixture
def nr():
    return _load("neuron")


@pytest.fixture
def mod():
    return _load("iplot")


def ev(module, minutes_ago, run="r1", kind="press", handler="run"):
    return {"t": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "run": run, "module": module, "kind": kind,
            "handler": handler}


def write_events(home, rows, day="2026-12-02"):
    folder = home / ".local" / "events"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n")
    return folder


HISTORY = [ev("A", 60), ev("B", 59), ev("A", 50), ev("B", 49), ev("A", 40), ev("C", 39), ev("A", 30), ev("B", 29)]
NAMES = ["A", "B", "C", "D", "E", "F"]


# ── 記憶從哪裡來 ──

def test_presses_reads_only_real_presses_in_file_order_and_skips_junk(nr, tmp_path):
    folder = write_events(tmp_path, [ev("A", 5), ev("x", 4, kind="call"), ev("y", 3, handler="rename"), "壞掉的一行",
                                     {"kind": "press"}, ev("B", 2)])
    write_events(tmp_path, [ev("old", 5)], day="2026-10-01")  # 超過 DAYS 天的不看
    assert [s[2] for s in nr.presses(folder, NOW)] == ["A", "B"]
    assert nr.presses(tmp_path / "沒有", NOW) == []


def test_transitions_restart_at_each_run(nr):
    steps = [("r1", NOW, "A"), ("r1", NOW, "B"), ("r2", NOW, "A")]
    table = nr.transitions(steps)
    assert table[None] == {"A": 2} and table["A"] == {"B": 1}


def test_current_is_the_last_press_unless_it_is_stale(nr):
    assert nr.current([("r", NOW - timedelta(minutes=5), "A")], NOW) == "A"
    assert nr.current([("r", NOW - timedelta(hours=2), "A")], NOW) is None
    assert nr.current([], NOW) is None


# ── 怎麼挑 ──

def test_choose_without_eps_is_the_top_k(nr):
    seen = {"B": 5, "C": 3, "D": 1}
    slots = nr.choose(seen, NAMES, eps=0.0, budget=10, seed=1)
    assert [s["name"] for s in slots] == ["B", "C", "D"] and not any(s["surprise"] for s in slots)


def test_a_surprise_replaces_only_the_last_slot_with_something_outside_the_top_k(nr):
    seen = {"B": 5, "C": 3, "D": 1}
    for seed in range(20):
        slots = nr.choose(seen, NAMES, eps=1.0, budget=10, seed=seed)
        assert [s["name"] for s in slots[:2]] == ["B", "C"]
        assert slots[2]["surprise"] and slots[2]["name"] in ("A", "E", "F") and slots[2]["rank"] > 3


def test_no_budget_no_surprise(nr):
    assert not any(s["surprise"] for s in nr.choose({}, NAMES, eps=1.0, budget=0, seed=1))


# ── 記住什麼、怎麼結算 ──

def test_too_little_history_shows_nothing(nr, tmp_path):
    events = write_events(tmp_path, HISTORY[:3])
    assert nr.Memory(tmp_path / "m").suggest(events, NAMES, NOW) == (None, [])


def test_redraws_keep_the_same_suggestion_until_something_is_pressed(nr, tmp_path):
    events = write_events(tmp_path, HISTORY)
    mem = nr.Memory(tmp_path / "m")
    cur, first = mem.suggest(events, NAMES, NOW)
    assert cur == "B" and first  # 最後按的是 B（29 分鐘前，還算現在）
    again = nr.Memory(tmp_path / "m").suggest(events, NAMES, NOW + timedelta(seconds=30))
    assert again == (cur, first)
    assert not (tmp_path / "m" / ".local" / "hints.jsonl").exists()  # 還沒結算


def test_an_ignored_surprise_is_logged_and_cools_that_neuron(nr, tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "EPS", 1.0)  # 一定出意外，好測
    events = write_events(tmp_path, HISTORY)
    mem = nr.Memory(tmp_path / "m")
    cur, slots = mem.suggest(events, NAMES, NOW)
    surprise = next(s["name"] for s in slots if s["surprise"])
    plain = next(s["name"] for s in slots if not s["surprise"])
    write_events(tmp_path, [{**ev(plain, 0), "t": (NOW + timedelta(seconds=10)).isoformat()}])
    nr.Memory(tmp_path / "m").suggest(events, NAMES, NOW + timedelta(seconds=20))
    [row] = [json.loads(x) for x in (tmp_path / "m" / ".local" / "hints.jsonl").read_text(encoding="utf-8").splitlines()]
    assert row["cur"] == cur and row["chosen"] == plain and row["accepted"] is False
    assert any(s["name"] == surprise for s in row["slots"]) and "seed" in row
    state = json.loads((tmp_path / "m" / ".local" / "state.json").read_text(encoding="utf-8"))
    assert state["eps"][cur] == pytest.approx(1.0 * nr.COOL)


def test_a_taken_surprise_is_accepted_and_warms_back_up(nr, tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "EPS", 0.5)
    events = write_events(tmp_path, HISTORY)
    mem = nr.Memory(tmp_path / "m")
    mem.data["eps"] = {"B": 1.0}  # 這一次一定出
    _, slots = mem.suggest(events, NAMES, NOW)
    surprise = next(s["name"] for s in slots if s["surprise"])
    mem.data["eps"]["B"] = 0.2
    mem.save()
    write_events(tmp_path, [{**ev(surprise, 0), "t": (NOW + timedelta(seconds=10)).isoformat()}])
    nr.Memory(tmp_path / "m").suggest(events, NAMES, NOW + timedelta(seconds=20))
    row = json.loads((tmp_path / "m" / ".local" / "hints.jsonl").read_text(encoding="utf-8"))
    assert row["chosen"] == surprise and row["accepted"] is True
    assert json.loads((tmp_path / "m" / ".local" / "state.json").read_text(encoding="utf-8"))["eps"]["B"] == pytest.approx(0.25)


def test_daily_budget_runs_out(nr, tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "EPS", 1.0)
    monkeypatch.setattr(nr, "DAILY", 2)
    monkeypatch.setattr(nr, "COOL", 1.0)  # 被忽略也不降，只看預算
    events = write_events(tmp_path, HISTORY)
    flags = []
    for i in range(4):
        later = NOW + timedelta(minutes=i + 1)
        write_events(tmp_path, [{**ev("A", 0), "t": (later - timedelta(seconds=5)).isoformat()}])
        _, slots = nr.Memory(tmp_path / "m").suggest(events, NAMES, later)
        flags.append(any(s["surprise"] for s in slots))
    assert flags == [True, True, False, False]


def test_switched_off_means_no_surprise_but_still_the_usual_row(nr, tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "EPS", 1.0)
    events = write_events(tmp_path, HISTORY)
    mem = nr.Memory(tmp_path / "m")
    mem.set_on(False)
    _, slots = nr.Memory(tmp_path / "m").suggest(events, NAMES, NOW)
    assert slots and not any(s["surprise"] for s in slots)


def test_a_broken_state_file_starts_fresh(nr, tmp_path):
    (tmp_path / "m" / ".local").mkdir(parents=True)
    (tmp_path / "m" / ".local" / "state.json").write_text("[1, 2", encoding="utf-8")
    assert nr.Memory(tmp_path / "m").on is True
    (tmp_path / "m" / ".local" / "state.json").write_text("[1, 2]", encoding="utf-8")
    assert nr.Memory(tmp_path / "m").data == {}


# ── 模組本身：給面板的那一排、按一下開關 ──

class App:
    def __init__(self, home, folder, answer=True):
        self.home, self.module, self.answer, self.logs, self.asked = home, types.SimpleNamespace(folder=folder), answer, [], []

    def confirm(self, text):
        self.asked.append(text)
        return self.answer

    def log(self, text):
        self.logs.append(text)


def test_hint_gives_the_panel_names_dice_and_why(mod, tmp_path, monkeypatch):
    nr = mod.neuron
    monkeypatch.setattr(nr, "EPS", 1.0)
    now = datetime.now().astimezone()  # hint 用真的現在時間，檔名也要是今天，不然一個月後整份被當成太舊
    write_events(tmp_path, [{**e, "t": (now - timedelta(minutes=10)).isoformat()} for e in HISTORY], day=now.date().isoformat())
    rows = mod.hint(App(tmp_path, tmp_path / "m"), NAMES)
    assert [set(r) for r in rows] == [{"name", "dice", "why"}] * 3
    dice = [r for r in rows if r["dice"]]
    assert len(dice) == 1 and "B" in dice[0]["why"] and "意外" in dice[0]["why"]
    assert all(r["why"] == "" for r in rows if not r["dice"])
    assert mod.hint(App(tmp_path, tmp_path / "m"), []) == []


def test_pressing_the_module_turns_it_off_and_on(mod, tmp_path):
    folder = tmp_path / "m"
    app = App(tmp_path, folder)
    mod.run(app)
    assert "要關掉嗎" in app.asked[-1] and app.logs[-1] == mod.T["now_off"]
    mod.run(app)
    assert "要打開嗎" in app.asked[-1] and app.logs[-1] == mod.T["now_on"]
    no = App(tmp_path, folder, answer=False)
    mod.run(no)
    assert no.logs == [mod.T["same"]]


def test_the_on_question_counts_shown_and_taken_surprises(mod, tmp_path):
    folder = tmp_path / "m"
    (folder / ".local").mkdir(parents=True)
    rows = [{"slots": [{"surprise": True}], "accepted": True}, {"slots": [{"surprise": True}], "accepted": False},
            {"slots": [{"surprise": False}], "accepted": False}]
    (folder / ".local" / "hints.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n半行", encoding="utf-8")
    app = App(tmp_path, folder, answer=False)
    mod.run(app)
    assert "出現過 2 次意外，你按了 1 次" in app.asked[-1]


def test_reads_the_events_the_real_core_writes(nr, home):
    """記憶就是核心寫的事件（D182）：用真的核心按幾下，neuron 要讀得到。核心改了位置或欄位，這裡會紅。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG

    for name in ("甲", "乙"):
        make_module(home / "modules", name, "def run(app):\n    return 1\n")
    core = Core(home, DEFAULT_CONFIG, FakeView())
    mods = {m.name: m for g in core.top() for m in g.modules}
    for name in ("甲", "乙", "甲"):
        core.press(mods[name])
    now = datetime.now().astimezone()
    steps = nr.presses(home / ".local" / "events", now)
    assert [s[2] for s in steps] == ["甲", "乙", "甲"] and len({s[0] for s in steps}) == 1
    assert nr.current(steps, now) == "甲" and nr.transitions(steps)["甲"] == {"乙": 1}


def test_saving_leaves_no_half_written_state(nr, tmp_path):
    mem = nr.Memory(tmp_path / "m")
    mem.set_on(False)
    assert [p.name for p in (tmp_path / "m" / ".local").iterdir()] == ["state.json"]
    assert nr.Memory(tmp_path / "m").on is False


def test_a_time_without_a_timezone_is_read_as_local_time(nr, tmp_path):
    naive = {**ev("B", 1), "t": (NOW - timedelta(minutes=1)).astimezone().replace(tzinfo=None).isoformat()}
    events = write_events(tmp_path, HISTORY + [naive])
    cur, slots = nr.Memory(tmp_path / "m").suggest(events, NAMES, NOW)
    assert cur == "B" and slots
