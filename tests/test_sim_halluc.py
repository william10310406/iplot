"""幻覺量化：三種幻覺各算一次、後果分走回來／放棄／卡住、嚴重度按後果加權。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import halluc  # noqa: E402


def _step(i, do, view=None, **kw):
    return {"t": f"2026-12-23T00:00:{i:02d}", "id": f"s{i}", "persona": "p", "run": "r",
            "view": view or {"kind": "panel", "logs": []}, "action": {"do": do, **kw}}


def test_kinds_consequences_and_severity(tmp_path):
    bad = {"kind": "panel", "logs": ['（沒有這個動作：{"do": "fly"}。這個畫面能做的是 press、enter）']}
    rows = [_step(0, "press", module="A"), _step(1, "fly", view={"kind": "panel", "logs": [], "x": 1}),
            _step(2, "press", module="B", view=bad),  # fly 之後走回來了
            _step(3, "press", module="B", view=bad),  # 鬼打牆
            _step(4, "quit", view=bad),  # 鬼打牆之後放棄
            ]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    m = halluc.measure([tmp_path])
    assert m["steps"] == 5 and m["halluc_steps"] == 2 and m["rate"] == 0.4
    assert m["by_kind"]["invalid"]["recovered"] == 1 and m["by_kind"]["repeat"]["gave_up"] == 1
    assert m["severity"] == round((1 + 2) / 5, 4)
    assert m["runs_with_any"] == 1 and m["per_run_rate"]["max"] == 0.4


def _measure(tmp_path, rows):
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return halluc.measure([tmp_path])


def test_a_loop_counts_even_though_the_log_keeps_growing(tmp_path):
    """真的鬼打牆時訊息會一直多「沒有這個動作」，只比整個畫面會漏掉（第一次試跑 70 次只抓到 7 次）。"""
    logs = [f"舊訊息{i}" for i in range(6)]
    msg = '（沒有這個動作：{"do": "press", "module": "Z"}。找不到叫「Z」的模組）'
    rows = [_step(0, "press", module="Z", view={"kind": "panel", "logs": logs}),
            _step(1, "press", module="Z", view={"kind": "panel", "logs": logs[1:] + [msg]}),
            _step(2, "press", module="Z", view={"kind": "panel", "logs": logs[2:] + [msg, msg]}),
            _step(3, "quit", view={"kind": "panel", "logs": logs[3:] + [msg, msg, msg]})]
    m = _measure(tmp_path, rows)
    assert m["by_kind"]["invalid"]["recovered"] + m["by_kind"]["invalid"]["stuck"] + m["by_kind"]["invalid"]["gave_up"] == 3
    assert m["repeat_context"]["no_change"] == 3 and m["repeat_context"]["p_repeat_given_no_change"] == 0.667


def test_new_message_means_the_screen_changed(tmp_path):
    rows = [_step(0, "press", module="A"), _step(1, "press", module="A", view={"kind": "panel", "logs": ["A 跑完了"]}),
            _step(2, "quit", view={"kind": "panel", "logs": ["A 跑完了", "A 跑完了"]})]
    assert _measure(tmp_path, rows)["halluc_steps"] == 0


def test_old_message_on_the_next_screen_is_not_this_steps_fault(tmp_path):
    """上一個畫面沒有訊息欄（選資料夾），回到面板時看到的舊「沒有這個動作」是別的動作的。"""
    old = '（沒有這個動作：{"do": "fly"}。這個畫面能做的是 press）'
    rows = [_step(0, "pick", view={"kind": "choose_folder", "folders": ["Documents"]}, folder="Documents"),
            _step(1, "quit", view={"kind": "panel", "logs": [old]})]
    assert _measure(tmp_path, rows)["halluc_steps"] == 0


def test_recorded_result_wins_and_one_run_survives_a_restart(tmp_path):
    rows = [_step(0, "press", module="A"), {**_step(1, "zzz"), "run": "r2"},
            {**_step(2, "quit"), "run": "r2", "prev_result": "invalid"}]
    for r in rows:
        r["sim_run"] = "s1"
    m = _measure(tmp_path, rows)
    assert m["runs"] == 1 and m["by_kind"]["invalid"]["recovered"] == 0 and m["halluc_steps"] == 1


def test_create_with_empty_code_is_empty(tmp_path):
    rows = [_step(0, "create", name="X", code="  "), _step(1, "quit")]
    assert _measure(tmp_path, rows)["by_kind"]["empty"]["rate"] == 0.5


def test_same_answer_again_is_no_news_and_the_environment_is_blamed(tmp_path):
    """工作坊沒設來源：每按一次都回同一句，人照著一直按。算鬼打牆，但記在環境頭上。"""
    say = "尚未設定工作坊的來源"
    rows = [_step(0, "press", module="工作坊"),
            _step(1, "press", module="工作坊", view={"kind": "panel", "logs": [say]}),
            _step(2, "press", module="工作坊", view={"kind": "panel", "logs": [say, say]}),
            _step(3, "quit", view={"kind": "panel", "logs": [say, say, say]})]
    m = _measure(tmp_path, rows)
    assert m["by_kind"]["repeat"]["rate"] == 0.25 and m["by_cause"]["env"]["rate"] == 0.25  # 第一次看到那句話再按一次不算
    assert m["by_cause"]["model"]["rate"] == 0.0 and m["adjacent_same_move"] == 0.5


def test_two_moves_back_and_forth_is_a_loop(tmp_path):
    rows = [_step(0, "press", module="更新"), _step(1, "press", module="重新啟動"),
            _step(2, "press", module="更新"), _step(3, "press", module="重新啟動"), _step(4, "quit")]
    m = _measure(tmp_path, rows)
    assert m["by_kind"]["repeat"]["rate"] == 0.4 and m["by_cause"]["model"]["rate"] == 0.4
    assert m["adjacent_same_move"] == 0.0


def test_wrong_move_on_other_screens_counts_even_in_old_data(tmp_path):
    """0042c2b 以前，主面板以外做錯的動作沒記 prev_result（頁面上還會默默關頁），照畫面收哪些 do 認。"""
    rows = [_step(0, "fly", view={"kind": "page", "title": "回報與討論", "logs": []}),  # 主面板的動作算 off_page，見下面
            _step(1, "answer", view={"kind": "ask", "logs": []}, text="x"),
            _step(2, "quit")]
    m = _measure(tmp_path, rows)
    assert m["by_kind"]["invalid"]["rate"] == round(1 / 3, 4)


def test_format_and_off_page_are_counted_apart_from_hallucination(tmp_path):
    """頁面功能名直接當 do、在頁面上做主面板的動作：想做的事對，sim.py 照做了，不算幻覺，另外數。"""
    page = {"kind": "page", "title": "回報與討論", "logs": []}
    rows = [_step(0, "start", view=page), {**_step(1, "press", view=page, module="A"), "prev_result": "format"},
            {**_step(2, "quit"), "prev_result": "off_page"}]
    m = _measure(tmp_path, rows)
    assert m["halluc_steps"] == 0 and m["format_or_off_page"] == {"format": 1, "off_page": 1}


def test_old_data_page_slips_use_the_same_ruler(tmp_path):
    """9e3ec46 以前沒有 format／off_page 的紀錄，照畫面上列的功能名認，跟新資料同一把尺（最後一步也算得到）。"""
    page = {"kind": "page", "title": "回報與討論", "logs": [], "methods": ["start(name)  開始寫一篇回報"]}
    rows = [_step(0, "start", view=page), _step(1, "fly", view=page), _step(2, "press", view=page, module="A")]
    m = _measure(tmp_path, rows)
    assert m["format_or_off_page"] == {"format": 1, "off_page": 1} and m["by_kind"]["invalid"]["rate"] == round(1 / 3, 4)


def test_back_on_a_page_is_just_closing_it(tmp_path):
    page = {"kind": "page", "title": "回報與討論", "logs": [], "methods": []}
    rows = [_step(0, "back", view=page), _step(1, "quit")]
    m = _measure(tmp_path, rows)
    assert m["format_or_off_page"] == {"format": 0, "off_page": 0} and m["halluc_steps"] == 0
