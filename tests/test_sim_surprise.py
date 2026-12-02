"""tools/simulate/surprise.py：意外只換最後一格、off 跟今天一樣、同種子可重播、被忽略就降 eps、好的意外怎麼算。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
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
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    s = Surprise("on")
    assert load_prior(s, f) == 3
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
    (tmp_path / "surprise.jsonl").write_text(json.dumps(rows[0]) + "\n")
    out = main([str(tmp_path)])
    assert out["on"]["top_accept_rate"] == 1.0 and out["on"]["surprises"] == 0
