"""修 H200 產的軌跡：壓掉同畫面連續重複、拿掉無效動作接著用（或 --strict 截斷）、空程式碼截斷、修過的有標記。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import repair  # noqa: E402


def _step(i, do, view=None, **kw):
    return {"t": f"2026-12-23T00:00:{i:02d}", "id": f"s{i}", "persona": "p1", "run": "r1",
            "view": view or {"kind": "panel", "logs": []}, "think": f"想{i}", "action": {"do": do, **kw}}


def _write(tmp_path, rows):
    src = tmp_path / "src"
    src.mkdir()
    (src / "trace.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (src / "summary.json").write_text("[]", encoding="utf-8")
    return src


def _out(tmp_path):
    return [json.loads(x) for x in (tmp_path / "dst/trace.jsonl").read_text(encoding="utf-8").splitlines()]


def test_same_move_on_same_screen_is_kept_once_and_marked(tmp_path):
    rows = [_step(0, "press", module="A"), _step(1, "press", module="B"), _step(2, "press", module="B"),
            _step(3, "press", module="B"), _step(4, "quit")]
    s = repair.repair(_write(tmp_path, rows), tmp_path / "dst")
    out = _out(tmp_path)
    assert [r["id"] for r in out] == ["s0", "s1", "s4"]
    assert {r["repair"] for r in out} == {"collapsed"} and s["collapsed_steps"] == 2 and s["kinds"] == {"collapsed": 1}
    assert out[1]["action"] == rows[1]["action"] and out[1]["think"] == rows[1]["think"]  # 動作與想法都沒改
    assert (tmp_path / "dst/summary.json").exists()


def test_same_move_after_the_screen_changed_is_not_a_loop(tmp_path):
    other = {"kind": "panel", "where": ["科學計算"], "logs": ["存好了"]}  # 進了下一層（頁面上不收 press，見 halluc 的測試）
    rows = [_step(0, "press", module="A"), _step(1, "press", module="A", view=other), _step(2, "quit")]
    repair.repair(_write(tmp_path, rows), tmp_path / "dst")
    out = _out(tmp_path)
    assert len(out) == 3 and {r["repair"] for r in out} == {"none"}


def _invalid_rows():
    bad = {"kind": "panel", "logs": ["（沒有這個動作：{\"do\": \"fly\"}）"]}
    return [_step(0, "press", module="A"), _step(1, "press", module="B"), _step(2, "view_code", module="B"),
            _step(3, "fly"), _step(4, "press", module="C", view=bad), _step(5, "quit", view=bad)]


def test_move_the_screen_did_not_have_is_removed_and_the_run_goes_on(tmp_path):
    s = repair.repair(_write(tmp_path, _invalid_rows()), tmp_path / "dst")
    out = _out(tmp_path)
    assert [r["id"] for r in out] == ["s0", "s1", "s2", "s4", "s5"] and {r["repair"] for r in out} == {"edited"}
    assert all("沒有這個動作" not in json.dumps(r["view"], ensure_ascii=False) for r in out)
    assert s["edited_steps"] == 1 and s["kinds"] == {"edited": 1}


def test_strict_cuts_at_the_move_the_screen_did_not_have(tmp_path):
    s = repair.repair(_write(tmp_path, _invalid_rows()), tmp_path / "dst", strict=True)
    out = _out(tmp_path)
    assert [r["id"] for r in out] == ["s0", "s1", "s2"] and {r["repair"] for r in out} == {"truncated"}
    assert s["truncated_steps"] == 3


def test_empty_code_edit_cuts_and_short_leftovers_are_dropped(tmp_path):
    rows = [_step(0, "press", module="A"), _step(1, "edit_code", module="A", code="  "), _step(2, "quit")]
    s = repair.repair(_write(tmp_path, rows), tmp_path / "dst")
    assert _out(tmp_path) == [] and s["too_short"] == 1 and s["steps_out"] == 0


def test_repaired_steps_train_but_never_become_test_items():
    import to_train

    def ex(i, rep):
        return {"id": f"e{i}", "run": f"r{i}", "persona": "p", "task": "next", "source": "synthetic", "repair": rep,
                "messages": [{"role": "system", "content": ""}, {"role": "user", "content": str(i)},
                             {"role": "assistant", "content": "{}"}]}

    examples = [ex(0, "none"), ex(1, "edited"), ex(2, "collapsed"), ex(3, "none")]
    parts, _ = to_train.split(examples, {"e0", "e1", "e2"}, 0.9, 3, 0.0, True, 1)
    assert [e["id"] for e in parts["test"]] == ["e0"]
    assert {"e1", "e2"} <= {e["id"] for e in parts["train"] + parts["valid"]}


def test_page_moves_that_were_retargeted_are_not_kept_as_answers(tmp_path):
    """12/25：format（頁面功能名當 do）、off_page（頁面上做主面板的動作）不算幻覺，但 sim.py 是幫它改寫才做到的；
    留著當訓練答案，0.5B 就學會在頁面上做做不到的事（qwen 0% 組 8.9% 這種題，Haiku 0.8%）。拿掉、標 edited。"""
    page = {"kind": "page", "title": "行事曆", "methods": ["add(日期, 事情)"], "logs": []}
    rows = [_step(0, "press", module="行事曆"), _step(1, "add", view=page), _step(2, "press", module="B", view=page),
            _step(3, "call", view=page, method="add"), _step(4, "quit")]
    s = repair.repair(_write(tmp_path, rows), tmp_path / "dst")
    out = _out(tmp_path)
    assert [r["id"] for r in out] == ["s0", "s3", "s4"] and {r["repair"] for r in out} == {"edited"}
    assert s["edited_steps"] == 2


def test_run_without_any_action_is_dropped_not_a_crash(tmp_path):
    """A11 中斷那次有 25 場一步動作都沒有（只有開頭的紀錄）：當成太短丟掉，不能讓整批當掉。"""
    rows = [{"t": "2026-12-24T10:00:00", "id": "x0", "persona": "p1", "run": "r9", "view": {"kind": "panel", "logs": []}},
            _step(0, "press", module="A"), _step(1, "press", module="B"), _step(2, "quit")]
    s = repair.repair(_write(tmp_path, rows), tmp_path / "dst")
    assert s["too_short"] == 1 and [r["id"] for r in _out(tmp_path)] == ["s0", "s1", "s2"]
