"""每個模組自己就是一顆神經元（D194）：記憶在模組自己的 .local/neuron.json，核心只照同一套規則交接，沒有中央在猜。"""

import json

import pytest
from conftest import FakeView, make_module

from core import neuron
from core.core import Core, load_config
from core.types import DEFAULT_CONFIG, Config

NAMES = ["A", "B", "C", "D", "E", "F"]


# ── 一顆神經元自己的規則 ──

def test_too_little_history_lights_nothing():
    assert neuron.fire({"out": {"B": 1}}, NAMES, seed=1) == []


def test_two_follow_ups_are_enough_to_have_an_idea():
    """D200：門檻原本是 5，要來回按五輪才亮，用的人等不到；接著用過兩次就有想法。"""
    assert [x["name"] for x in neuron.fire({"out": {"B": 2}, "eps": 0.0}, NAMES, seed=1)] == ["B"]


def test_the_strongest_links_light_up_with_their_share():
    lit = neuron.fire({"out": {"B": 6, "C": 3, "D": 1}, "eps": 0.0}, NAMES, seed=1)
    assert [x["name"] for x in lit] == ["B", "C", "D"] and not any(x["dice"] for x in lit)
    assert lit[0]["strength"] == pytest.approx(6.5 / 13) and lit[0]["strength"] > lit[1]["strength"] > lit[2]["strength"]


def test_a_link_never_used_does_not_light_without_curiosity():
    lit = neuron.fire({"out": {"B": 9}, "eps": 0.0}, NAMES, seed=1)
    assert [x["name"] for x in lit] == ["B"]


def test_a_curious_neuron_swaps_the_weakest_for_a_rarely_used_one():
    for seed in range(20):
        lit = neuron.fire({"out": {"B": 6, "C": 3, "D": 1}, "eps": 1.0}, NAMES, seed=seed)
        assert [x["name"] for x in lit[:2]] == ["B", "C"]
        assert lit[2]["dice"] and lit[2]["name"] in ("A", "E", "F")


def test_the_same_seed_fires_the_same_way():
    state = {"out": {"B": 6, "C": 3}, "eps": 0.5}
    assert neuron.fire(state, NAMES, seed=7) == neuron.fire(state, NAMES, seed=7)


def test_learning_strengthens_the_link_and_settles_curiosity():
    state = neuron.learn({"out": {"B": 2}, "eps": 0.1, "said": {"to": "F", "dice": True}}, "B")
    assert state["out"] == {"B": 3} and state["eps"] == pytest.approx(0.08) and "said" not in state
    state = neuron.learn({"eps": 0.05, "said": {"to": "F", "dice": True}}, "F")
    assert state["out"] == {"F": 1} and state["eps"] == pytest.approx(0.0625)
    assert neuron.learn({"eps": 0.03, "said": {"to": "B", "dice": False}}, "C")["eps"] == 0.03  # 不是意外：好奇心不動
    assert neuron.learn({"eps": 0.02, "said": {"to": "F", "dice": True}}, "B")["eps"] == neuron.FLOOR


def test_a_broken_memory_starts_fresh(tmp_path):
    seed(tmp_path, "[1, 2", raw=True)
    assert neuron.read(tmp_path) == {}
    (tmp_path / ".local" / "neuron.json").write_text("[1, 2]", encoding="utf-8")
    assert neuron.read(tmp_path) == {}
    assert neuron.learn({"out": [1]}, "B")["out"] == {"B": 1}


def test_writing_leaves_no_half_file_and_keeps_a_replay_log(tmp_path):
    neuron.write(tmp_path, {"out": {"B": 1}}, {"seed": 3})
    neuron.write(tmp_path, {"out": {"B": 2}}, {"seed": 4})
    assert sorted(p.name for p in (tmp_path / ".local").iterdir()) == [".gitignore", "neuron.json", "neuron.jsonl"]
    assert (tmp_path / ".local" / ".gitignore").read_text(encoding="utf-8") == "*\n"  # 使用軌跡不會被 git add 帶走
    assert neuron.read(tmp_path) == {"out": {"B": 2}}
    assert [json.loads(x)["seed"] for x in (tmp_path / ".local" / "neuron.jsonl").read_text(encoding="utf-8").splitlines()] == [3, 4]


# ── 核心只照規則交接 ──

class SignalView(FakeView):
    def signal(self, info, lit):
        self.events.append(("signal", (info.name, lit)))

    @property
    def words(self):
        """每次訊號裡它提的那一顆說的話（D200）；沒有想法的那次是空字串。"""
        return [next((x["says"] for x in lit if "says" in x), "") for _, lit in self.signals]

    @property
    def signals(self):
        return [e[1] for e in self.events if e[0] == "signal"]


def press(core, name):
    return core.press(next(m for g in core.top() for m in g.modules if m.name == name))


def seed(folder, data, raw=False):
    """在 folder 放一份 .local/neuron.json：data 是要寫的記憶（raw 時是原封不動的文字）。"""
    (folder / ".local").mkdir(parents=True, exist_ok=True)
    (folder / ".local" / "neuron.json").write_text(data if raw else json.dumps(data), encoding="utf-8")


def memory_of(home, name):
    return json.loads((home / "modules" / name / ".local" / "neuron.json").read_text(encoding="utf-8"))


@pytest.fixture
def two(home):
    for name in "甲乙丙":
        make_module(home / "modules", name, "def run(app):\n    pass\n")
    return home


def test_each_module_keeps_its_own_links_in_its_own_folder(two):
    core = Core(two, DEFAULT_CONFIG, SignalView())
    for name in ["甲", "乙", "甲", "丙", "甲", "乙"]:
        press(core, name)
    assert memory_of(two, "甲")["out"] == {"乙": 2, "丙": 1}
    assert memory_of(two, "乙")["out"] == {"甲": 1} and memory_of(two, "丙")["out"] == {"甲": 1}
    assert not (two / ".local" / "neuron.json").exists()  # 沒有中央的記憶


def test_once_a_module_has_enough_links_it_lights_others_and_says_so(two):
    view = SignalView()
    core = Core(two, DEFAULT_CONFIG, view)
    seed(two / "modules" / "甲", {"out": {"乙": 5}, "eps": 0.0})
    press(core, "甲")
    folder = str(next(m for g in core.top() for m in g.modules if m.name == "乙").folder)
    assert view.signals[-1] == ("甲", [{"name": "乙", "folder": folder, "strength": pytest.approx(5.5 / 6, abs=1e-4), "dice": False,
                                       "says": "「甲」想到：接下來要不要試試「乙」？"}])
    assert view.words[-1] == "「甲」想到：接下來要不要試試「乙」？"  # D200：那句話跟著訊號交給面板，由面板單獨顯示
    assert "「甲」想到：接下來要不要試試「乙」？" not in view.logs  # 不再混在訊息區的「完成」裡
    assert memory_of(two, "甲")["said"] == {"to": "乙", "dice": False}
    assert json.loads((two / "modules" / "甲" / ".local" / "neuron.jsonl").read_text(encoding="utf-8"))["lit"][0]["name"] == "乙"
    assert json.loads((two / "modules" / "甲" / ".local" / "neuron.jsonl").read_text(encoding="utf-8"))["rule"] == 2  # D198 起的規則：重播照版本走


def test_a_curious_module_says_it_with_a_dice(two):
    view = SignalView()
    seed(two / "modules" / "甲", {"out": {"乙": 5}, "eps": 1.0})
    press(Core(two, DEFAULT_CONFIG, view), "甲")
    assert view.words[-1] == "「甲」突然想到一個平常很少接著用的：要不要試試「丙」？🎲"
    assert [x["name"] for x in view.signals[-1][1] if x["dice"]] == ["丙"]


def test_a_role_call_or_another_handler_is_not_a_press(two):
    (two / "modules" / "乙" / "iplot.py").write_text("def run(app):\n    pass\n\ndef other(app):\n    pass\n", encoding="utf-8")
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    info = next(m for g in core.top() for m in g.modules if m.name == "乙")
    core.press(info, role="某個角色")
    core.press(info, "run", quiet=True, role="另一個")
    assert core.press(info, "other").ok  # 右鍵選單的項目走的是別的 handler
    assert core.last[0].name == "甲" and not (two / "modules" / "甲" / ".local").exists()


def test_the_words_ride_on_the_one_it_suggests_not_on_the_brightest(two):
    """D200 審查：「試試」要跑的就是那句話講的那一顆。好奇時那句話講的是 🎲 那顆，最亮的那顆不帶話。"""
    seed(two / "modules" / "甲", {"out": {"乙": 5}, "eps": 1.0})
    view = SignalView()
    press(Core(two, DEFAULT_CONFIG, view), "甲")
    lit = view.signals[-1][1]
    assert [(x["name"], "says" in x) for x in lit] == [("乙", False), ("丙", True)]
    assert lit[1]["says"].endswith("「丙」？🎲")


def test_a_view_without_signal_still_hears_the_module_speak(two):
    seed(two / "modules" / "甲", {"out": {"乙": 5}, "eps": 0.0})
    view = FakeView()
    press(Core(two, DEFAULT_CONFIG, view), "甲")
    assert view.logs[-1] == "「甲」想到：接下來要不要試試「乙」？"


def test_switched_off_it_is_like_before(two):
    view = SignalView()
    core = Core(two, Config(("modules",), None, 20, neurons=False), view)
    for name in ["甲", "乙", "甲"]:
        press(core, name)
    assert view.signals == [] and not (two / "modules" / "甲" / ".local").exists()


def test_config_can_switch_neurons_off(tmp_path):
    (tmp_path / "config.py").write_text("NEURONS = False\n", encoding="utf-8")
    config, error = load_config(tmp_path / "config.py")
    assert error is None and config.neurons is False
    (tmp_path / "config.py").write_text("NEURONS = 'no'\n", encoding="utf-8")
    config, error = load_config(tmp_path / "config.py")
    assert config.neurons is True and "NEURONS" in error.message


def test_a_memory_that_cannot_be_written_does_not_stop_the_module(two, monkeypatch):
    view = SignalView()
    core = Core(two, DEFAULT_CONFIG, view)

    def fail(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(neuron, "write", fail)
    assert press(core, "甲").ok and press(core, "乙").ok
    assert view.signals == [("甲", []), ("乙", [])]  # 寫不了這次就不亮，但照樣發空的訊號，把上一次亮的熄掉


def test_a_press_that_fails_puts_out_the_last_glow(home):
    make_module(home / "modules", "甲", "def run(app):\n    pass\n")
    make_module(home / "modules", "乙", "def run(app):\n    pass\n")
    make_module(home / "modules", "壞", "def run(app):\n    1 / 0\n")
    seed(home / "modules" / "甲", {"out": {"乙": 5}})
    view = SignalView()
    core = Core(home, DEFAULT_CONFIG, view)
    press(core, "甲")
    assert view.signals[-1][1]
    press(core, "壞")
    assert view.signals[-1] == ("壞", [])


def test_a_press_that_fails_does_not_count(home):
    make_module(home / "modules", "甲", "def run(app):\n    pass\n")
    make_module(home / "modules", "壞", "def run(app):\n    1 / 0\n")
    core = Core(home, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    press(core, "壞")
    assert core.last[0].name == "甲" and not (home / "modules" / "甲" / ".local").exists()


def test_a_module_removed_right_after_its_press_is_not_brought_back(two):
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    for p in sorted((two / "modules" / "甲").rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()
    (two / "modules" / "甲").rmdir()
    assert press(core, "乙").ok
    assert not (two / "modules" / "甲").exists()
    assert core.view.signals[-1][0] == "乙"  # 上一顆不在了，這一顆照樣發訊號


@pytest.mark.parametrize("bad", [{"out": {"乙": "x"}}, {"out": {"乙": -9, "丙": 9}}, {"eps": None, "out": {"乙": 9}},
                                 {"eps": "很多"}, {"said": "乙"}, {"said": {"to": 3, "dice": "yes"}}, {"out": {"乙": 1e400}}])
def test_a_memory_with_odd_values_does_not_break_the_press(two, bad):
    seed(two / "modules" / "甲", bad)
    core = Core(two, DEFAULT_CONFIG, SignalView())
    assert press(core, "甲").ok and press(core, "乙").ok
    state = neuron.read(two / "modules" / "甲")
    assert all(isinstance(v, int) and v >= 0 for v in state.get("out", {}).values())


def test_a_module_that_is_gone_is_never_suggested(two):
    view = SignalView()
    seed(two / "modules" / "甲", {"out": {"舊的": 50, "乙": 5}, "eps": 0.0})
    press(Core(two, DEFAULT_CONFIG, view), "甲")
    assert [x["name"] for x in view.signals[-1][1]] == ["乙"]
    assert "舊的" not in view.words[-1]
    assert memory_of(two, "甲")["out"]["舊的"] == 50  # 只是不提，記憶不丟（暫時沒掃到的根目錄回來還在）


def test_inside_a_module_it_lights_its_neighbours_on_that_level(two):
    for name in "子丑":
        make_module(two / "modules" / "甲", name, "def run(app):\n    pass\n")
    seed(two / "modules" / "甲" / "子", {"out": {"丑": 5}, "eps": 0.0})
    view = SignalView()
    core = Core(two, DEFAULT_CONFIG, view)
    core.press(next(m for m in core.children_of(next(m for g in core.top() for m in g.modules if m.name == "甲")) if m.name == "子"))
    assert [x["name"] for x in view.signals[-1][1]] == ["丑"] and view.words[-1] == "「子」想到：接下來要不要試試「丑」？"


def test_a_dice_nobody_followed_still_cools_when_the_same_module_is_pressed_again(two):
    seed(two / "modules" / "甲", 
        {"out": {"乙": 5}, "eps": 0.05, "said": {"to": "丙", "dice": True}})
    press(Core(two, DEFAULT_CONFIG, SignalView()), "甲")
    assert memory_of(two, "甲")["eps"] == pytest.approx(0.04)


@pytest.mark.parametrize("text", [json.dumps({"out": {"乙": 10 ** 400, "丙": 5}}), "[" * 100000 + "]" * 100000], ids=["huge", "deep"])
def test_extreme_memories_do_not_turn_a_good_press_into_a_core_error(two, text):
    seed(two / "modules" / "甲", text, raw=True)
    assert press(Core(two, DEFAULT_CONFIG, SignalView()), "甲").ok


def test_the_replay_log_is_rotated_before_it_grows_without_end(tmp_path, monkeypatch):
    monkeypatch.setattr(neuron, "LOG_MAX", 50)
    for seed in range(5):
        neuron.write(tmp_path, {"out": {}}, {"seed": seed, "pad": "x" * 20})
    names = sorted(p.name for p in (tmp_path / ".local").iterdir())
    assert names == [".gitignore", "neuron.json", "neuron.jsonl", "neuron.jsonl.1"]
    assert (tmp_path / ".local" / "neuron.jsonl").stat().st_size <= 100


def test_a_module_that_another_module_runs_is_not_a_press(two, monkeypatch):
    class Now:  # core.start 另開的執行緒改成當場跑完，不靠 sleep 等
        def __init__(self, target, args=(), kwargs=None, daemon=None):
            self.go = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self.go()

    make_module(two / "modules", "叫", "def run(app):\n    app.run('乙')\n")
    make_module(two / "modules", "丁", "def run(app):\n    (app.module.folder / 'ran').write_text('1')\n")
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    press(core, "叫")
    monkeypatch.setattr("core.core.threading.Thread", Now)
    core.start(next(m for g in core.top() for m in g.modules if m.name == "丁"))
    assert (two / "modules" / "丁" / "ran").exists()
    assert memory_of(two, "甲")["out"] == {"叫": 1} and core.last[0].name == "叫"
    assert not (two / "modules" / "叫" / ".local").exists()


def test_two_presses_ending_together_do_not_lose_a_link(two, monkeypatch):
    import threading
    import time
    real = neuron.write

    inside = threading.Event()

    def slow(folder, data, fired=None):
        inside.set()  # 第一條已經拿到鎖、正在寫
        time.sleep(0.2)
        real(folder, data, fired)

    monkeypatch.setattr(neuron, "write", slow)
    seed(two / "modules" / "乙", {"out": {"甲": 5}, "eps": 0.0})
    core = Core(two, DEFAULT_CONFIG, SignalView())
    mods = {m.name: m for g in core.top() for m in g.modules}
    now = time.time()
    first = threading.Thread(target=core.fire, args=(mods["乙"], (mods["甲"], now - 2), now - 1))
    first.start()
    assert inside.wait(5)
    core.fire(mods["丙"], (mods["乙"], now - 1), now)
    first.join()
    assert memory_of(two, "乙")["out"] == {"甲": 5, "丙": 1}


def test_a_neuron_that_cannot_write_says_why_in_the_log_once(two, monkeypatch):
    def fail(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(neuron, "write", fail)
    core = Core(two, DEFAULT_CONFIG, SignalView())
    for name in ["甲", "乙", "甲", "乙"]:
        assert press(core, name).ok
    text = (two / "logs" / "iplot.log").read_text(encoding="utf-8")
    assert text.count("neuron ") == 2 and "Permission denied" in text  # 甲、乙各一次，不是每按一次就記


def test_each_line_of_the_replay_log_fires_the_same_way_again(two):
    seed(two / "modules" / "甲", 
        {"out": {"乙": 5, "丙": 1}, "eps": 0.1, "said": {"to": "丙", "dice": True}})
    core = Core(two, DEFAULT_CONFIG, SignalView())
    for name in ["甲", "乙", "甲", "丙", "甲"]:
        press(core, name)
    lines = (two / "modules" / "甲" / ".local" / "neuron.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["eps"] == 0.1  # 第一筆：抽籤時的 eps，不是結算 🎲 之後的 0.08
    for line in map(json.loads, lines):
        assert neuron.fire({"out": line["out"], "eps": line["eps"]}, line["names"], line["seed"], line["pull"]) == line["lit"]


def test_a_panel_whose_signal_breaks_does_not_turn_a_good_press_into_an_error(two):
    class Broken(SignalView):
        def signal(self, info, lit):
            raise TypeError("壞掉的面板")

    seed(two / "modules" / "甲", {"out": {"乙": 5}})
    core = Core(two, DEFAULT_CONFIG, Broken())
    assert press(core, "甲").ok
    assert "壞掉的面板" in (two / "logs" / "iplot.log").read_text(encoding="utf-8")


def test_links_follow_the_order_of_presses_not_the_order_they_finish(two):
    """先按 甲（開著頁面，要等關掉才跑完），再按 乙（很快跑完）：記的是 甲→乙，不是反過來。"""
    import threading
    import time

    go = two / "go"
    (two / "modules" / "甲" / "iplot.py").write_text(
        "import time\nfrom pathlib import Path\n\ndef run(app):\n"
        f"    end = time.time() + 10\n    while not Path({str(go)!r}).exists() and time.time() < end:\n        time.sleep(0.01)\n",
        encoding="utf-8")
    core = Core(two, DEFAULT_CONFIG, SignalView())
    first = threading.Thread(target=press, args=(core, "甲"))
    first.start()
    end = time.time() + 10
    while not core.running and time.time() < end:
        time.sleep(0.01)
    press(core, "乙")
    go.write_text("1", encoding="utf-8")
    first.join(10)
    assert memory_of(two, "甲")["out"] == {"乙": 1}
    assert not (two / "modules" / "乙" / ".local").exists() and core.last[0].name == "乙"


def test_a_panel_stuck_in_signal_does_not_stop_the_next_press(two):
    import threading

    stuck, inside = threading.Event(), threading.Event()

    class Stuck(SignalView):
        def signal(self, info, lit):
            if info.name == "甲":  # 視窗正在關、GUI 執行緒在忙：這一次叫面板回不來
                inside.set()
                stuck.wait(10)

    seed(two / "modules" / "甲", {"out": {"乙": 5}})
    core = Core(two, DEFAULT_CONFIG, Stuck())
    first = threading.Thread(target=press, args=(core, "甲"))
    first.start()
    assert inside.wait(5)
    second = threading.Thread(target=press, args=(core, "乙"))
    try:
        second.start()
        second.join(3)
        assert not second.is_alive() and memory_of(two, "甲")["out"]["乙"] == 6
    finally:
        stuck.set()
        first.join(10)


def test_a_name_used_by_two_modules_on_the_same_level_is_never_suggested(two):
    make_module(two / "另一處", "乙", "def run(app):\n    pass\n")
    seed(two / "modules" / "甲", {"out": {"乙": 9, "丙": 5}, "eps": 0.0})
    view = SignalView()
    core = Core(two, Config(("modules", "另一處"), None, 20), view)
    press(core, "甲")
    assert [x["name"] for x in view.signals[-1][1]] == ["丙"]  # 分不出是哪一個「乙」，就不提


def test_a_write_that_cannot_be_swapped_in_leaves_no_temporary_file(tmp_path, monkeypatch):
    def busy(*a):
        raise PermissionError(13, "另一個程序正打開 neuron.json")

    monkeypatch.setattr(neuron.os, "replace", busy)
    with pytest.raises(PermissionError):
        neuron.write(tmp_path, {"out": {"B": 1}})
    assert sorted(p.name for p in (tmp_path / ".local").iterdir()) == [".gitignore"]


def test_a_module_from_the_workshop_does_not_carry_what_was_pressed_after_it(two):
    (two / "modules" / "甲" / ".origin").write_text("工作坊", encoding="utf-8")
    core = Core(two, DEFAULT_CONFIG, SignalView())
    for name in ["甲", "乙", "甲", "丙"]:
        press(core, name)
    assert not (two / "modules" / "甲" / ".local").exists()  # 外來模組自己的資料夾裡沒有別人的名字，打包上傳也帶不走
    [mind] = (two / ".local" / "neurons").iterdir()
    assert neuron.read(mind)["out"] == {"乙": 1, "丙": 1}
    assert memory_of(two, "乙")["out"] == {"甲": 1}  # 自己的模組照舊記在自己的資料夾


def test_the_dice_favours_the_links_used_least():
    state = {"out": {"B": 20, "C": 10, "D": 8, "E": 7}, "eps": 1.0}
    picks = [neuron.fire(state, NAMES, seed=seed)[-1]["name"] for seed in range(200)]
    assert picks.count("F") + picks.count("A") > 3 * picks.count("E")  # 沒走過的比第四常用的更常被提


def test_a_start_asked_by_a_worker_is_not_a_press(two, monkeypatch):
    """模組在工作程序裡 app.start：經管道交回主程序（worker._serve），不算使用者按的。"""
    from core import worker

    class Now:
        def __init__(self, target, args=(), kwargs=None, daemon=None):
            self.go = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self.go()

    class Pipe:
        def send(self, reply):
            self.reply = reply

    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    monkeypatch.setattr("core.core.threading.Thread", Now)
    pipe = Pipe()
    worker._serve(core, pipe, 1, "start", (next(m for g in core.top() for m in g.modules if m.name == "乙"),))
    assert pipe.reply[2] is True and core.last[0].name == "甲" and not (two / "modules" / "甲" / ".local").exists()


# ── 每顆自己的傾向（D198）：想被用的程度、時段偏好、舊搭檔淡掉；亮不亮由收到訊號的那一顆自己的記憶決定 ──

DAY = float(neuron.DAY)


def at_hour(hour, day=0):
    """本地時間某一天某個整點的時間戳（傾向照使用者自己的鐘點算）。"""
    import datetime
    return datetime.datetime(2026, 12, 1 + day, hour, 30).timestamp()


def test_a_module_left_unused_answers_more_eagerly_but_within_bounds():
    now = at_hour(10, 20)
    assert neuron.pull({}, now) == 1.0  # 沒有記憶的：不偏不倚
    assert neuron.pull({"seen": now}, now) == 1.0  # 剛被用過：不急
    assert 1.0 < neuron.pull({"seen": now - DAY}, now) < neuron.pull({"seen": now - 9 * DAY}, now) <= neuron.HIGH


def test_a_module_used_at_this_hour_answers_more_eagerly_at_this_hour():
    state = {}
    for day in range(12):
        neuron.mark(state, at_hour(9, day))
    assert sum(state["hours"]) == 12 and state["seen"] == at_hour(9, 11)
    assert neuron.pull(state, at_hour(9, 11)) > 1.0 > neuron.pull(state, at_hour(21, 11)) >= neuron.LOW


def test_the_same_press_is_marked_only_once():
    state = {}
    neuron.mark(state, at_hour(9))
    neuron.mark(state, at_hour(9))  # 自己亮的時候記了一次，被接著用的時候又來一次
    neuron.mark(state, at_hour(8))  # 比上次還早的不算
    assert sum(state["hours"]) == 1


def test_the_hours_halve_instead_of_growing_forever():
    state = {"hours": [0] * 23 + [neuron.CAP]}
    neuron.mark(state, at_hour(9))
    assert sum(state["hours"]) <= neuron.CAP // 2 + 1 and state["hours"][23] == neuron.CAP // 2
    assert state["hours"][9] == 1  # 剛被按的這一格不跟著減成 0（跟 learn 留住剛學到的連結一樣，審查 PR #54）


def test_old_partners_fade_once_the_links_add_up_too_much():
    state = neuron.learn({"out": {"B": neuron.CAP - 1, "C": 1}}, "B")
    assert state["out"] == {"B": neuron.CAP // 2}  # 只走過一次的舊搭檔淡到沒有


def test_the_receivers_own_eagerness_decides_who_lights_first():
    state = {"out": {"B": 3, "C": 3}, "eps": 0.0}
    assert [x["name"] for x in neuron.fire(state, NAMES, seed=1)] == ["B", "C"]
    lit = neuron.fire(state, NAMES, seed=1, pulls={"C": 2.0})
    assert [x["name"] for x in lit] == ["C", "B"] and lit[0]["strength"] == pytest.approx(7 / 12.5)  # 乙 3.5、丙 3.5×2、沒走過的四顆各 0.5


def test_the_dice_leans_to_modules_that_want_to_be_used():
    state = {"out": {"B": 9, "C": 9, "D": 9}, "eps": 1.0}
    picks = [neuron.fire(state, NAMES, seed=s, pulls={"F": 2.0, "A": 0.5})[-1]["name"] for s in range(300)]
    assert picks.count("F") > 2 * picks.count("A")


@pytest.mark.parametrize("bad", [{"seen": "昨天"}, {"seen": -1}, {"seen": True}, {"hours": [1] * 23}, {"hours": [-1] + [0] * 23},
                                 {"hours": ["1"] * 24}, {"hours": "全天"}, {"seen": float("nan")}, {"seen": 10 ** 30}])
def test_odd_tendencies_are_dropped_not_trusted(tmp_path, bad):
    seed(tmp_path, bad)
    state = neuron.read(tmp_path)
    assert "seen" not in state and "hours" not in state and neuron.pull(state, at_hour(9)) == 1.0


def test_a_neighbour_left_unused_lights_before_one_just_used(two):
    import time
    view = SignalView()
    seed(two / "modules" / "甲", {"out": {"乙": 3, "丙": 3}, "eps": 0.0})
    seed(two / "modules" / "乙", {"seen": time.time()})
    seed(two / "modules" / "丙", {"seen": time.time() - 9 * DAY})
    press(Core(two, DEFAULT_CONFIG, view), "甲")
    assert [x["name"] for x in view.signals[-1][1]] == ["丙", "乙"]
    line = json.loads((two / "modules" / "甲" / ".local" / "neuron.jsonl").read_text(encoding="utf-8"))
    assert line["pull"]["丙"] > line["pull"]["乙"] == 1.0  # 每一顆當時多想被用也記下來，可以重播


def test_a_press_that_was_followed_is_marked_in_its_own_memory(two):
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    press(core, "乙")
    state = memory_of(two, "甲")
    assert sum(state["hours"]) == 1 and state["seen"] == pytest.approx(core.last[1], abs=60)
    assert not (two / "modules" / "乙" / ".local").exists()  # 只問了乙多想被用，沒有替它建記憶


def test_asking_a_workshop_neighbour_how_eager_it_is_makes_no_folder(two):
    (two / "modules" / "乙" / ".origin").write_text("工作坊", encoding="utf-8")
    seed(two / "modules" / "甲", {"out": {"乙": 6}, "eps": 0.0})
    press(Core(two, DEFAULT_CONFIG, SignalView()), "甲")
    assert not (two / ".local" / "neurons").exists()


def test_halving_never_drops_the_partner_just_learned():
    state = neuron.learn({"out": {"B": neuron.CAP}}, "C")
    assert state["out"] == {"B": neuron.CAP // 2, "C": 1}


def test_a_neighbour_whose_memory_cannot_be_read_does_not_stop_this_one(two, monkeypatch):
    view = SignalView()
    seed(two / "modules" / "甲", {"out": {"乙": 6}, "eps": 0.0})
    seed(two / "modules" / "丙", {"seen": 1.0})
    real = neuron.read

    def read(folder):
        if folder.name == "丙":
            raise PermissionError(13, "丙的記憶讀不了")
        return real(folder)

    monkeypatch.setattr(neuron, "read", read)
    core = Core(two, DEFAULT_CONFIG, view)
    press(core, "甲")
    assert [x["name"] for x in view.signals[-1][1]] == ["乙"] and memory_of(two, "甲")["said"] == {"to": "乙", "dice": False}
    assert not any("甲" in str(k[0]) for k in core._mute) and any("丙" in str(k[0]) for k in core._mute)  # 錯記在出事的丙身上，不是甲


def test_a_neuron_without_ideas_yet_does_not_read_its_neighbours(two, monkeypatch):
    seed(two / "modules" / "甲", {"out": {"乙": 1}})
    asked = []
    real = neuron.read
    monkeypatch.setattr(neuron, "read", lambda folder: asked.append(folder.name) or real(folder))
    press(Core(two, DEFAULT_CONFIG, SignalView()), "甲")
    assert asked == ["甲"]


def test_a_module_with_a_memory_marks_every_press_even_without_an_idea(two):
    import time
    seed(two / "modules" / "甲", {"out": {"乙": 1}, "seen": 1.0})
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    press(core, "甲")
    state = memory_of(two, "甲")
    assert state["seen"] == pytest.approx(time.time(), abs=60) and sum(state["hours"]) == 2


def test_a_press_is_marked_once_even_when_the_next_press_hands_over(two):
    """按下甲時 fire 記一次；接著按乙、交接回甲時是同一次按下，不能再記一次（審查 PR #54）。"""
    seed(two / "modules" / "甲", {"out": {"乙": 1}, "seen": 1.0})
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    assert sum(memory_of(two, "甲")["hours"]) == 1
    press(core, "乙")
    state = memory_of(two, "甲")
    assert sum(state["hours"]) == 1 and state["out"]["乙"] == 2


def test_an_empty_memory_is_not_a_memory(two):
    seed(two / "modules" / "甲", {"out": {}})
    press(Core(two, DEFAULT_CONFIG, SignalView()), "甲")
    assert "seen" not in memory_of(two, "甲")


def test_a_press_that_only_marks_the_time_leaves_no_replay_line(two):
    """只記時間（還沒有想法、沒有要結算的）不寫重播紀錄：不然常用的模組很快把評估要用的紀錄輪掉（審查 PR #54）。"""
    seed(two / "modules" / "甲", {"out": {"乙": 1}, "seen": 1.0})
    core = Core(two, DEFAULT_CONFIG, SignalView())
    press(core, "甲")
    press(core, "甲")
    assert sum(memory_of(two, "甲")["hours"]) == 2 and not (two / "modules" / "甲" / ".local" / "neuron.jsonl").exists()


def test_a_seen_stuck_in_the_future_does_not_freeze_the_tendency():
    now = at_hour(9, 5)
    state = neuron.mark({"seen": now + 365 * DAY}, now)  # 時鐘曾經被調到未來
    assert state["seen"] == now and sum(state["hours"]) == 1


def test_ready_is_the_one_place_that_says_a_neuron_has_ideas():
    assert not neuron.ready({"out": {"B": 1, "Z": 9}}, NAMES) and neuron.ready({"out": {"B": 2}}, NAMES)
    assert neuron.fire({"out": {"B": 1, "Z": 9}}, NAMES, seed=1) == []


def test_a_keen_stranger_never_lights_twice_or_pushes_out_a_known_one():
    """審查找到的（PR #54）：乘上 pull 之後，沒走過但很熱切的可以排在走過的前面；亮的不能重複、走過的不能被擠掉。"""
    state = {"out": {"B": 5, "C": 1}, "eps": 1.0}
    pulls = {"C": 0.5, "D": 2.0}
    for seed in range(200):
        lit = neuron.fire(state, ["B", "C", "D", "E"], seed, pulls)
        names = [x["name"] for x in lit]
        assert len(set(names)) == len(names), (seed, lit)
        assert [x["name"] for x in lit if not x["dice"]][:1] == ["B"], (seed, lit)
        assert "C" in names, (seed, lit)  # 走過的兩顆都在（K=3，骰子只換掉第三格）
