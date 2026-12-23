"""tools/simulate/why_goal.py：對調相減與判準（不需要 torch）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "simulate"))

import why_goal as g  # noqa: E402


def _row(own, foreign, base=(0.01, 0.01), same=True):
    cells = [{"me": me, "own": o, "hist": "distract", "form": f, "p": p, "p_nudge": 0.0, "p_quit": 0.0}
             for me in (0, 1) for o, on, off in ((True, own, base[0]), (False, foreign, base[1]))
             for f, p in (("self", on), ("none", off))]
    return {"goal": "甲", "goal_shuffled": "甲" if same else "乙", "goal_blank": "甲", "cells": cells}


def test_following_any_text_is_not_support():
    assert g.verdict([_row(0.9, 0.9)] * 10)["結論"] == "不支持"


def test_own_goal_stronger_is_support_but_not_when_base_preference_explains_it():
    assert g.verdict([_row(0.9, 0.2)] * 10)["結論"] == "支持"
    # 沒寫目標時本來就 0.9 對 0.2：不是「自己寫的」多出來的力量
    assert g.verdict([_row(0.9, 0.2, base=(0.9, 0.2))] * 10)["結論"] == "看不出來"


def test_layout_driven_or_weak_goal_is_not_support():
    assert g.verdict([_row(0.9, 0.2, same=False)] * 10)["結論"] == "不支持"
    assert g.verdict([_row(0.4, 0.1)] * 10)["結論"] == "不支持"


def test_histories_name_the_goal_only_where_it_was_opened():
    h = g.histories("甲", ["丙", "丁", "戊"], "己")
    assert not any("甲" in x for x in h["distract"][0]) and "己" in h["distract"][1]
    assert len(h["opened3"][0]) == 3 and all("完成了" in x for x in h["done3"][0])
