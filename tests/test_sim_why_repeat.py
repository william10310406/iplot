"""tools/simulate/why_repeat.py：題目與歷史怎麼組（不需要 torch）。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "simulate"))

import why_repeat as w  # noqa: E402


def _view(*logs):
    return {"kind": "panel", "where": [], "logs": list(logs),
            "modules": [{"name": n, "runnable": True} for n in ("甲", "乙", "工作坊")]}


def test_only_history_differs_between_conditions():
    a = w.user_text(_view(), [w.line("甲")] * 2)
    b = w.user_text(_view(), [w.line("甲", tail=w.DONE)] * 2)
    assert a.split("你最近做過的事")[0] == b.split("你最近做過的事")[0]
    assert a != b and a.endswith("/no_think")
    assert w.line("甲") == '[panel] 按一下看看 → {"do": "press", "module": "甲"}'


def test_distinct_history_never_contains_the_target():
    for name, c in w.conditions("甲", "乙", [str(i) for i in range(9)]).items():
        if "/distinct/" in name:
            assert len(c["lines"]) == c["k"] and not any(c["target"] in x for x in c["lines"])


def test_real_steps_split_repeats_and_flag_environment(tmp_path):
    rows = [("甲", ()), ("甲", ()), ("工作坊", ()), ("工作坊", ()), ("乙", ("（沒有這個動作：x）",))]
    f = tmp_path / "trace.jsonl"
    f.write_text("\n".join(json.dumps({"id": str(i), "t": str(i), "persona": "p", "run": "r", "screen": "panel", "think": "想",
                                       "view": _view(*logs), "action": {"do": "press", "module": m}}, ensure_ascii=False)
                           for i, (m, logs) in enumerate(rows)), encoding="utf-8")
    got = {x["id"]: (x["again"], x["env"]) for x in w.real_steps([f], {"p": {}}, 10, 0)}
    assert got == {"1": (True, None), "2": (False, None), "3": (True, "workshop"), "4": (False, "workshop")}


def test_random_heads_match_induction_heads_per_layer():
    ind = [[0.9, 0.1, 0.8, 0.0], [0.0, 0.7, 0.1, 0.2]]
    top, ctl = w.pick_heads(ind, 0.375, 1)
    assert {k: sorted(v) for k, v in top.items()} == {0: [0, 2], 1: [1]}
    for c in ctl:
        assert {k: len(v) for k, v in c.items()} == {0: 2, 1: 1}
        assert not any(set(c[k]) & set(top[k]) for k in c)


def test_report_contrast_sign():
    import why_report

    rows = [{"item": "a", "cond": f"planted/{t}/3", "k": 3, "p": p, "p0": 0.1} for t, p in (("rep", 0.8), ("plain", 0.2))]
    rows.append({"item": "a", "cond": "planted/rep/0", "k": 0, "p": 0.1, "p0": 0.1})
    c = why_report.contrasts(rows)
    assert c["planted k=3 重複 − 沒有歷史"][0] > 0 > c["planted k=3 改白話 − 原樣"][0]


def test_goal_arms_change_only_the_task():
    me = {"id": "p", "habits": "慢慢來", "today": "a", "tasks": ["a", "b"]}
    assert w.system_text(me, 1) != w.system_text(me, 0)
    swapped, gone = w.brief_text(w.with_today(me, "換成別的事")), w.brief_text(w.with_today(me, None))
    assert "換成別的事" in swapped and "慢慢來" in swapped and "慢慢來" in gone and '"today"' not in gone
