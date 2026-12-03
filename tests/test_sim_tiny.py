"""tools/simulate/tiny.py：次數表當最小的神經元，個人的表以共同表為起點。"""

import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
spec = importlib.util.spec_from_file_location("tiny", Path(__file__).parents[1] / "tools/simulate/tiny.py")
tiny = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tiny)

PANEL = {"kind": "panel", "modules": [{"name": "車車"}, {"name": "行事曆"}]}


def _row(persona, act, prev=("start", None)):
    return {"persona": persona, "kind": "panel", "prev": prev, "act": act, "view": PANEL}


def test_shared_table_picks_the_most_common_next_step():
    rows = [_row("a", ("press", "行事曆"))] * 3 + [_row("b", ("press", "車車"))]
    t = tiny.Tables(rows, beta=5)
    assert t.guess(_row("c", None), personal=False) == {"do": "press", "module": "行事曆"}


def test_personal_table_overrides_the_shared_one_once_it_has_enough_evidence():
    rows = [_row("a", ("press", "行事曆"))] * 1 + [_row("b", ("press", "車車"))] * 10
    t = tiny.Tables(rows, beta=5)
    assert t.guess(_row("a", None), personal=False)["module"] == "車車"
    assert t.guess(_row("a", None), personal=True)["module"] == "車車"  # 1 次還不夠蓋過 beta=5 的共同表
    rows = [_row("a", ("press", "行事曆"))] * 20 + [_row("b", ("press", "車車"))] * 40
    t = tiny.Tables(rows, beta=5)
    assert t.guess(_row("a", None), personal=False)["module"] == "車車"  # 共同表仍偏車車
    assert t.guess(_row("a", None), personal=True)["module"] == "行事曆"


def test_only_guesses_what_is_on_screen():
    rows = [_row("a", ("press", "不在畫面上"))] * 5 + [_row("a", ("press", "車車"))]
    t = tiny.Tables(rows, beta=5)
    assert t.guess(_row("a", None), personal=True) == {"do": "press", "module": "車車"}


def test_sequences_link_each_step_to_the_previous_action():
    view = {"kind": "panel", "modules": [{"name": "車車"}]}
    steps = [{"id": "1", "run": "r", "persona": "p", "t": "1", "view": view, "action": {"do": "press", "module": "車車"}},
             {"id": "2", "run": "r", "persona": "p", "t": "2", "view": view, "action": {"do": "quit"}}]
    s = tiny.sequences(steps)
    assert s["1"]["prev"] == ("start", None) and s["2"]["prev"] == ("press", "車車")


def test_ties_between_a_named_and_an_unnamed_target_do_not_crash():
    rows = [_row("a", ("press", "車車")), _row("a", ("press", None))]
    t = tiny.Tables(rows, beta=5)
    assert t.guess(_row("a", None), personal=True) == {"do": "press", "module": "車車"}


def test_page_guesses_score_as_correct_against_a_method_answer():
    from eval import score  # noqa: PLC0415

    page = {"kind": "page", "methods": ["加總(a, b)", "清除()"]}
    row = {"persona": "a", "kind": "page", "prev": ("start", None), "act": ("call", "加總"), "view": page}
    t = tiny.Tables([row] * 2, beta=5)
    guess = t.guess(row, personal=True)
    assert score([{"do": "call", "method": "加總"}], [guess])["do_and_target_acc"] == 1.0


def test_repeat_splits_by_run_and_reports_mean_and_spread():
    train = []
    for k in range(10):
        for act in (("press", "車車"), ("press", "行事曆")) if k % 2 else (("press", "車車"),):
            x = _row("a", act)
            train.append({**x, "run": f"a/{k}"})
    out = tiny.repeat(train, [], times=5, frac=0.8, beta=5)
    assert out["times"] == 5 and out["runs"] == 10
    assert 0 <= out["held_shared"]["mean"] <= 1 and out["held_shared"]["sd"] >= 0


def test_split_runs_never_puts_a_run_on_both_sides():
    runs = [f"r{k}" for k in range(37)]
    for seed in range(5):
        fit, held = tiny.split_runs(runs, 0.8, seed)
        assert not fit & held and fit | held == set(runs) and len(fit) == round(37 * 0.8)


def test_repeat_scores_the_held_out_runs_with_the_table_built_from_the_others():
    train = [{**_row("a", ("press", "車車")), "run": f"a/{k}"} for k in range(10)]
    out = tiny.repeat(train, [], times=3, frac=0.8, beta=5)
    assert out["held_shared"]["mean"] == 1.0  # 每個 run 都按車車，留下的那份一定全對
