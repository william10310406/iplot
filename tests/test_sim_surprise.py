"""tools/simulate/surprise.py：意外只換最後一格、off 跟今天一樣、同種子可重播、被忽略就降 eps、好的意外怎麼算。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SIM = Path(__file__).parents[1] / "tools/simulate"
sys.path.insert(0, str(SIM))
import sim  # noqa: E402
from surprise import HOME, Surprise, load_prior, main, score  # noqa: E402

MODS = [f"m{i}" for i in range(8)]


def _trained(mode, **kw):
    s = Surprise(mode, **kw)
    for m, n in (("m0", 9), ("m1", 5), ("m2", 3)):
        for _ in range(n):
            s.observe(HOME, m)
    return s


def test_off_is_plain_top_k_and_never_surprises():
    s = _trained("off", eps=1.0)
    for _ in range(20):
        r = s.suggest(HOME, MODS)
        assert [x["module"] for x in r["slots"]] == ["m0", "m1", "m2"]
        assert not any(x["surprise"] for x in r["slots"])


@pytest.mark.parametrize("mode", ["on", "random"])
def test_surprise_replaces_only_the_last_slot_with_something_outside_top_k(mode):
    s = _trained(mode, eps=1.0, budget=100)
    r = s.suggest(HOME, MODS)
    names = [x["module"] for x in r["slots"]]
    assert names[:2] == ["m0", "m1"] and len(names) == 3
    last = r["slots"][-1]
    assert last["surprise"] and last["rank"] > 3 and last["module"] not in ("m0", "m1", "m2")


def test_same_seed_replays_the_same_suggestions():
    a, b = _trained("on", eps=0.5, seed=7), _trained("on", eps=0.5, seed=7)
    assert [a.suggest(HOME, MODS) for _ in range(30)] == [b.suggest(HOME, MODS) for _ in range(30)]


def test_budget_stops_surprises():
    s = _trained("on", eps=1.0, budget=2)
    flags = [any(x["surprise"] for x in s.suggest(HOME, MODS)["slots"]) for _ in range(5)]
    assert flags == [True, True, False, False, False]


def test_ignored_surprise_cools_this_neuron_and_accepted_warms_it_back():
    s = _trained("on", eps=0.2, budget=100)
    s.cool, s.floor = 0.5, 0.05
    s.eps[HOME] = 1.0  # 一定出意外，好測
    r = s.suggest(HOME, MODS)
    out = s.feedback(r, None)
    assert out["accepted"] is False and s.eps[HOME] == 0.5
    s.eps[HOME] = 1.0
    r = s.suggest(HOME, MODS)
    pick = next(x["module"] for x in r["slots"] if x["surprise"])
    assert s.feedback(r, pick)["accepted"] is True
    assert s.eps[HOME] == 0.2  # 不超過起始值
    assert s.eps.get("m0", 0.2) == 0.2  # 別的神經元不受影響


def test_on_prefers_what_the_neuron_has_seen_over_random():
    """神經元自己的想法：前 k 名以外，走過的比沒走過的常被挑；random 不管這個。"""
    counts = {"on": 0, "random": 0}
    for mode in counts:
        s = Surprise(mode, eps=1.0, budget=10_000, alpha=0.1, seed=3)
        for m, n in (("m0", 50), ("m1", 40), ("m2", 30), ("m3", 20)):
            for _ in range(n):
                s.observe(HOME, m)
        for _ in range(400):
            r = s.suggest(HOME, MODS)
            counts[mode] += r["slots"][-1]["module"] == "m3"
    assert counts["on"] > 300 and counts["random"] < 150


def test_load_prior_reads_press_order_per_run(tmp_path):
    rows = [{"kind": "press", "module": "a", "run": "r1", "t": "1"}, {"kind": "press", "module": "b", "run": "r1", "t": "2"},
            {"kind": "call", "module": "x", "run": "r1", "t": "3"}, {"kind": "press", "module": "a", "run": "r2", "t": "1"}]
    f = tmp_path / "events.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    s = Surprise("on")
    assert load_prior(s, f) == (3, 1)
    assert s.counts[HOME]["a"] == 2 and s.counts["a"]["b"] == 1


def _rec(run, n, slots, chosen):
    return {"run": run, "n_before": n, "chosen": chosen, "accepted": chosen is not None and any(
        s["surprise"] and s["module"] == chosen for s in slots), "slots": slots}


def test_score_counts_good_surprises_only_when_used_again():
    sur = [{"module": "a", "p": 0.5, "surprise": False}, {"module": "z", "p": 0.25, "surprise": True}]
    recs = [_rec("r", 0, sur, "z"), _rec("r", 2, sur, "z"), _rec("r", 3, sur, None)]
    presses = {"r": ["z", "a", "z", "a"]}  # 第一次的 z 之後又按了 z；第二次之後沒有
    out = score(recs, presses, again=1, window=10)
    assert out["surprises"] == 3 and out["accepted"] == 2 and out["good"] == 1
    assert out["good_rate"] == pytest.approx(1 / 3, abs=1e-4) and out["bits"] == 2.0


def test_main_groups_by_mode(tmp_path, capsys):
    rows = [{"mode": "on", "run": "r", "n_before": 0, "pressed": "a", "chosen": "a", "accepted": False,
             "slots": [{"module": "a", "p": 0.9, "surprise": False}]}]
    (tmp_path / "surprise.jsonl").write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
    out = main([str(tmp_path)])
    assert out["on"]["top_accept_rate"] == 1.0 and out["on"]["surprises"] == 0


def test_main_skips_cut_lines_and_missing_files(tmp_path, capsys):
    good = {"mode": "off", "run": "r", "n_before": 0, "pressed": None, "chosen": None, "accepted": False,
            "slots": [{"module": "a", "p": 1.0, "surprise": False}]}
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "surprise.jsonl").write_text(json.dumps(good) + '\n{"mode": "of', encoding="utf-8")
    out = main([str(tmp_path / "a"), str(tmp_path / "沒有這個")])
    assert out["off"]["suggestions"] == 1
    assert "略過 1 行" in capsys.readouterr().err


class _Mod:
    def __init__(self, name, has_run=True):
        self.name, self.title, self.has_run = name, name.upper(), has_run


class _Rec:
    run_id, persona = "r1", {"id": "p1", "task": "做事"}


def test_hint_wiring_keeps_n_before_aligned_with_presses_and_main_scores_it(tmp_path):
    """sim.py 的 Hint 記下的 n_before 要跟 surprise.main 拼出來的按下序列對得上，好意外才算得對。"""
    engine = Surprise("on", eps=1.0, budget=100, seed=1)
    for m in ("a", "b", "c"):  # a、b、c 是前三名，d、e 只會以意外出現
        for _ in range(5):
            engine.observe(HOME, m)
    hint = sim.Hint(engine, tmp_path, _Rec())
    mods = [_Mod(x) for x in "abcde"] + [_Mod("folder", has_run=False)]
    picked = []
    for _ in range(3):
        screen = {"kind": "panel"}
        shown = hint.show(mods, screen)
        assert [s["module"] for s in screen["suggest"]] == [s["module"] for s in shown["slots"]]
        assert "p" not in screen["suggest"][0] and "folder" not in {s["module"] for s in shown["slots"]}
        pick = next(s["module"] for s in shown["slots"] if s["surprise"])
        picked.append(pick)
        hint.after(shown, pick)  # 每次都按意外
    shown = hint.show(mods, {"kind": "panel"})
    hint.after(shown, None)  # 這次沒按任何模組（例如進下一層）
    hint.after(hint.show(mods, {"kind": "panel"}), "zzz")  # 按了不在建議裡的
    hint.close(seen=False)
    rows = [json.loads(x) for x in (tmp_path / "surprise.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["n_before"] for r in rows] == [0, 1, 2, 3, 3]
    assert [r["chosen"] for r in rows][-1] is None and rows[-1]["pressed"] == "zzz"
    assert all(r["accepted"] for r in rows[:3])
    out = main([str(tmp_path)])["on"]
    seq = picked + ["zzz"]
    expect_good = sum(1 for i, m in enumerate(picked) if m in seq[i + 1:i + 11])
    assert out["accepted"] == 3 and out["good"] == expect_good


def test_merge_includes_surprise_jsonl(tmp_path):
    parts = []
    for i in range(2):
        d = tmp_path / f"p{i}"
        d.mkdir()
        (d / "surprise.jsonl").write_text(f'{{"i": {i}}}\n', encoding="utf-8")
        parts.append(d)
    sim._merge(tmp_path, parts)
    assert (tmp_path / "surprise.jsonl").read_text(encoding="utf-8") == '{"i": 0}\n{"i": 1}\n'


@pytest.mark.parametrize("bad", [{"temperature": 0}, {"temperature": -1}, {"alpha": 0}])
def test_temperature_and_alpha_must_be_positive(bad):
    with pytest.raises(ValueError):
        Surprise("on", **bad)


def test_a_real_session_logs_one_row_per_main_panel_decision(tmp_path):
    """sim.py 的 session 接線：只在主面板給建議、每次主面板做決定記一行、n_before 跟著按下走。用亂按的大腦，不花錢。"""
    out = tmp_path / "out"
    env = {**os.environ, "SIM_SANDBOX": str(tmp_path / "sb")}
    res = subprocess.run([sys.executable, str(SIM / "sim.py"), "--brain", "random", "--steps", "25", "--out", str(out),
                          "--only", "ang1", "--surprise", "on", "--surprise-eps", "1"],
                         capture_output=True, text=True, timeout=300, cwd=SIM, env=env, encoding="utf-8")
    assert res.returncode == 0, res.stderr[-2000:]
    rows = [json.loads(x) for x in (out / "surprise.jsonl").read_text(encoding="utf-8").splitlines()]
    steps = [json.loads(x) for x in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    top = [s for s in steps if s.get("screen") == "panel" and not s["view"].get("where")]
    assert rows and len(rows) == len(top)
    assert all("suggest" in s["view"] for s in top)
    assert not any("suggest" in s["view"] for s in steps if s.get("screen") == "panel" and s["view"].get("where"))
    n = 0
    for r in rows:
        assert r["n_before"] == n
        n += 1 if r["pressed"] else 0


def test_sim_view_has_panel_name_and_does_not_spawn_main_panel(tmp_path):
    """SimView 代表已開在模擬面板內：app.panel 不可為 None，按到主控面板時不可另開脫離的 main.py。"""
    import importlib.util

    from conftest import make_module

    from core.app import App
    from core.core import Core
    from core.types import Config

    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True)
    root = Path(__file__).resolve().parents[1]
    panel_dir = make_module(home / "modules", "主控面板", (root / "modules" / "主控面板" / "iplot.py").read_text(encoding="utf-8"))
    rec = sim.Recorder(tmp_path, {"id": "t"}, "r1")
    try:
        view = sim.SimView(brain=None, rec=rec, steps=0)
        core = Core(home, Config(roots=("modules",), editor=None, history_keep=5, neurons=False), view)
        core.rescan()
        panel_info = next(m for g in core.top() for m in g.modules if m.name == "主控面板")
        app = App(core, panel_info)
        assert app.panel is not None

        spec = importlib.util.spec_from_file_location("test_panel_mod", panel_dir / "iplot.py")
        panel_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(panel_mod)
        spawned = []
        panel_mod.open_panel(app, home, popen=lambda *a, **kw: spawned.append(a))
        assert spawned == []
        assert any("主控面板已經開著" in line for line in view.logs)
    finally:
        rec.close()
