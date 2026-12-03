"""每天一批的把關：屬性格子排得平均、人物描述太像會被丟、操作軌跡同一模式收夠就不收、分流不會把考卷的人混進訓練。"""

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import audit  # noqa: E402
import daily  # noqa: E402
import grid  # noqa: E402


def test_grid_spreads_every_value_evenly_and_continues_across_waves():
    s = grid.Sampler(random.Random(1))
    rows = s.take(40) + s.take(40)
    for k, vals in grid.ATTRS.items():
        counts = [sum(r[k] == v for r in rows) for v in vals]
        assert max(counts) - min(counts) <= 1, (k, counts)


def test_write_keeps_attrs_and_drops_rows_that_do_not_match():
    attrs = grid.Sampler(random.Random(2)).take(2)

    class Client:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                text = json.dumps([{"i": 0, "name": "阿明", "who": "物理系碩一", "habits": "很怕按錯", "tasks": ["看行事曆"]},
                                   {"i": 7, "name": "超出範圍", "tasks": ["x"]}, {"i": 1, "name": "沒事做", "tasks": []}],
                                  ensure_ascii=False)
                return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})]})

    out = grid.write(Client, "m", attrs, [])
    assert [p["name"] for p in out] == ["阿明"]
    assert out[0]["attrs"] == attrs[0] and out[0]["computer_skill"] == attrs[0]["電腦熟練度"]


def test_dedup_drops_near_copies_and_same_names():
    a = {"name": "小林", "who": "化學系博士生，管儀器排程", "habits": "按很快常按錯再回頭", "tasks": ["幫學弟排下週的儀器時段"]}
    d = grid.Dedup([a])
    assert d.accept(dict(a, name="小王"))[0] is False
    assert d.accept(dict(a, name="小林", who="完全不同的人"))[0] is False
    ok, sim = d.accept({"name": "阿珠", "who": "會計系工讀生", "habits": "只看中文", "tasks": ["印出報帳單"]})
    assert ok and sim < 0.45


def test_same_trajectory_kept_only_up_to_keep(tmp_path):
    idx = audit.TrajIndex(tmp_path / "t.jsonl")
    toks = ["press:行事曆", "call:month", "quit"]
    got = [idx.add(f"r{i}", f"p{i}", "2026-12-03", toks)["keep"] for i in range(audit.KEEP + 2)]
    assert got == [True] * audit.KEEP + [False, False]
    assert idx.add("rx", "px", "2026-12-03", ["press:整理", "menu:A", "pick:改名…", "answer"])["keep"] is True
    again = audit.TrajIndex(tmp_path / "t.jsonl")  # 跨天累積：從檔案讀回來還記得
    assert again.add("ry", "py", "2026-12-04", toks)["keep"] is False


def test_route_never_puts_holdout_people_in_train(tmp_path):
    lines = [{"persona": "a", "sim_run": "r1", "action": {"do": "quit"}},
             {"persona": "h", "sim_run": "r2", "action": {"do": "quit"}},
             {"persona": "b", "sim_run": "r3", "action": {"do": "quit"}}]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    (tmp_path / "events.jsonl").write_text(json.dumps({"tags": {"persona": "h", "run_id": "r2"}}) + "\n", encoding="utf-8")
    fate = {"r1": "train", "r2": "held", "r3": "dropped"}
    dirs = daily.route(tmp_path, lambda persona, run: fate[run])
    assert "\"h\"" not in (dirs["train"] / "trace.jsonl").read_text() + (dirs["train"] / "events.jsonl").read_text()
    assert (dirs["held"] / "events.jsonl").read_text().count("\"h\"") == 1
    assert "r3" in (dirs["dropped"] / "trace.jsonl").read_text()


def test_month_cap_limits_today(tmp_path):
    ledger = {"2026-12": {"before": 33, "reserve": 20, "days": {"2026-12-03": 4.0}}}
    assert daily.month_spent(ledger, "2026-12") == 57
    assert daily.cost({"model": "claude-haiku-5-5", "input": 1_000_000, "output": 0}) == 0.10
