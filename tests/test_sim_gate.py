"""每天一批的把關：屬性格子排得平均、人物描述太像會被丟、操作軌跡同一模式收夠就不收、分流不會把考卷的人混進訓練。"""

import json
import os
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import audit  # noqa: E402
import daily  # noqa: E402
import grid  # noqa: E402


def _day_for_sort(tmp_path, holdout=(), today=(), audit_n=0):
    """只測分流與抽查時用：不跑 Day.__init__（不碰帳本、不建 client），需要的屬性都在這裡設。"""
    day = daily.Day.__new__(daily.Day)
    day.a = type("A", (), {"audit": audit_n, "max_odd": 0.3, "date": "2026-12-03"})
    day.audit, day.rng, day.meter, day.client = audit, random.Random(0), {"usd": 0.0}, None
    day.today, day.audits, day.audit_usd, day.bad_lines = list(today), [], 0.0, 0
    day.dropped, day.holdout, day.traj_today = {"personas": 0, "runs": 0, "audit": 0, "broken": 0}, set(holdout), []
    day.traj = audit.TrajIndex(tmp_path / "idx.jsonl")
    day.out = {k: tmp_path / "out" / k for k in ("train", "held", "dropped")}
    return day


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
                text = json.dumps([{"i": 0, "name": "阿明", "who": "物理系碩一", "habits": "很怕按錯", "tasks": ["請 AI 寫一個查儀器的模組", "看行事曆"]},
                                   {"i": 7, "name": "超出範圍", "tasks": ["x", "y"]}, {"i": 1, "name": "沒事做", "tasks": []},
                                   {"i": 1, "name": "只有一件", "tasks": ["看行事曆"]}],
                                  ensure_ascii=False)
                return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})]})

    out = grid.write(Client, "m", attrs, [])
    assert [p["name"] for p in out] == ["阿明"]
    assert out[0]["attrs"] == attrs[0] and out[0]["computer_skill"] == attrs[0]["電腦熟練度"]
    assert out[0]["today"] == "請 AI 寫一個查儀器的模組"  # 第一件一定是寫模組，少了第二件（只有一件）的整筆不收
    assert {"怎麼寫模組", "寫出來的品質", "取名習慣"} <= set(out[0]["attrs"])


def test_dedup_drops_near_copies_and_same_names():
    a = {"name": "小林", "who": "化學系博士生，管儀器排程", "habits": "按很快常按錯再回頭", "tasks": ["幫學弟排下週的儀器時段"]}
    d = grid.Dedup([a])
    assert d.accept(dict(a, name="小王"))[0] is False
    other = {"name": "小林", "who": "完全不同的人：經濟系系辦", "habits": "只用滑鼠", "tasks": ["寄公文"]}
    assert d.accept(other)[0] is True and other["name"] == "小林2"  # 撞名不丟人，加區別字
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
    dirs, bad = daily.route(tmp_path, lambda persona, run: fate[run])
    assert bad == 0
    assert "\"h\"" not in (dirs["train"] / "trace.jsonl").read_text(encoding="utf-8") + (dirs["train"] / "events.jsonl").read_text(encoding="utf-8")
    assert (dirs["held"] / "events.jsonl").read_text(encoding="utf-8").count("\"h\"") == 1
    assert "r3" in (dirs["dropped"] / "trace.jsonl").read_text(encoding="utf-8")


def _day(ledger, budget=5.0, cap=175.0, date="2026-12-03"):
    d = daily.Day.__new__(daily.Day)
    d.a = type("A", (), {"budget": budget, "month_cap": cap, "date": date})
    d.ledger, d.month = ledger, date[:7]
    return d


def test_month_cap_limits_today():
    ledger = {"2026-12": {"before": 33, "reserve": 20, "days": {"2026-12-03": 4.0}}}
    assert daily.month_spent(ledger, "2026-12") == 57
    assert daily.cost({"model": "claude-haiku-5-5", "input": 1_000_000, "output": 0}) == 0.10
    with pytest.raises(ValueError, match="PRICE"):  # 不認得的模型不猜價錢
        daily.cost({"model": "claude-tiny-9", "input": 1})
    assert _day(ledger).allowed() == 1.0  # 今天已經花 4，預算 5
    assert _day(ledger, cap=58.5).allowed() == 1.0  # 整月只剩 1.5，但今天的預算剩 1
    assert _day(ledger, cap=57.5).allowed() == 0.5  # 整月只剩 0.5
    assert _day(ledger, cap=50).allowed() == 0.0  # 已經超過整月上限：一塊都不花
    assert _day({}, budget=5).allowed() == 5.0  # 這個月還沒有帳


def test_wave_results_read_from_log_even_if_sim_died(tmp_path):
    log = tmp_path / "sim.log"
    log.write_text('{"persona": "a", "usage": {"model": "claude-haiku-5-5", "input": 1000000}}\n'
                   "Traceback (most recent call last):\n{不是 JSON\n"
                   '{"persona": "b", "status": "failed"}\n', encoding="utf-8")
    rows = daily.finished(log)
    assert [r["persona"] for r in rows] == ["a", "b"]
    assert sum(daily.cost(r.get("usage")) for r in rows) == 0.10


def test_audit_drops_unreasonable_runs_and_stops_the_day(tmp_path, monkeypatch):
    lines = [{"persona": "p1", "sim_run": f"r{i}", "task": 0, "action": {"do": "quit"}} for i in range(2)]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    day = _day_for_sort(tmp_path, today=[{"id": "p1", "tasks": ["看行事曆"]}], audit_n=20)
    verdicts = iter(["no", "yes"])
    monkeypatch.setattr(audit, "check", lambda client, p, s, model: {"reasonable": next(verdicts), "consistent": "yes"})
    fate = {"r0": "train", "r1": "train"}
    day.check(fate, audit.sessions(tmp_path / "trace.jsonl"))
    assert sorted(fate.values()) == ["dropped", "train"] and day.dropped["audit"] == 1
    assert not day.too_odd()  # 才 2 段，不夠判斷
    day.audits += [{"reasonable": "no"}] * 2 + [{"reasonable": "yes"}] * 2
    assert day.too_odd()  # 6 段裡 3 段不合理


def test_half_written_last_line_is_skipped_not_fatal(tmp_path):
    good = {"persona": "a", "sim_run": "r1", "action": {"do": "press", "module": "行事曆"}}
    (tmp_path / "trace.jsonl").write_text(json.dumps(good) + "\n" + '{"persona": "a", "sim_ru', encoding="utf-8")
    dirs, bad = daily.route(tmp_path, lambda persona, run: "train")
    assert bad == 1 and (dirs["train"] / "trace.jsonl").read_text(encoding="utf-8").count("\n") == 1
    assert audit.sessions(tmp_path / "trace.jsonl")["r1"]["tokens"] == ["press:行事曆"]


def test_audit_dropped_run_does_not_use_up_the_pattern_quota(tmp_path, monkeypatch):
    """抽查丟掉的段落不登記進軌跡索引：同一模式後面正常的段落仍然收得進來。"""
    steps = [{"persona": "p1", "sim_run": f"r{i}", "task": 0, "action": {"do": "press", "module": "行事曆"}}
             for i in range(audit.KEEP + 1)]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in steps), encoding="utf-8")
    day = _day_for_sort(tmp_path, today=[{"id": "p1", "tasks": ["看行事曆"]}], audit_n=1)
    monkeypatch.setattr(audit, "check", lambda client, p, s, model: {"reasonable": "no", "consistent": "no"})
    summary = [{"persona": "p1", "run_id": s["sim_run"], "status": "done"} for s in steps]
    day.sort(tmp_path, summary)
    kept = json.loads((day.out["train"] / "summary.json").read_text(encoding="utf-8"))
    assert day.dropped == {"personas": 0, "runs": 0, "audit": 1, "broken": 0}
    assert len(kept) == audit.KEEP  # 被抽查丟掉的那一段沒佔名額，其餘 KEEP 段都收得進去


def test_sort_keeps_holdout_people_out_of_train(tmp_path):
    trace = [{"persona": p, "sim_run": r, "task": 0, "action": {"do": "press", "module": m}}
             for p, r, m in (("p1", "r1", "行事曆"), ("p2", "r2", "整理"))]
    events = [{"tags": {"persona": p, "run_id": r}} for p, r in (("p1", "r1"), ("p2", "r2"))]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in trace), encoding="utf-8")
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in events), encoding="utf-8")
    day = _day_for_sort(tmp_path, holdout={"p1"})
    day.sort(tmp_path, [{"persona": "p1", "run_id": "r1", "status": "done"}, {"persona": "p2", "run_id": "r2", "status": "done"}])
    train, held = day.out["train"], day.out["held"]
    for name in ("trace.jsonl", "events.jsonl", "summary.json"):
        assert "p1" not in (train / name).read_text(encoding="utf-8") and "p2" in (train / name).read_text(encoding="utf-8")
        assert "p1" in (held / name).read_text(encoding="utf-8") and "p2" not in (held / name).read_text(encoding="utf-8")


def test_spend_is_saved_even_if_the_day_crashes(tmp_path, monkeypatch):
    meter = {"usd": 0.0}
    monkeypatch.setattr(daily, "client_with_meter", lambda: (None, meter))
    args = type("A", (), {"root": tmp_path, "date": "2026-12-03", "budget": 5.0, "month_cap": 175.0, "hours": 1,
                          "dry_run": False, "sonnet_share": 0.0, "wave": 20, "reserve": 20.0})
    calls = []

    def wave(self, model):
        calls.append(1)
        meter["usd"] += 0.3
        if len(calls) == 2:
            raise RuntimeError("API 限流")
        return True

    monkeypatch.setattr(daily.Day, "wave", wave)
    day = daily.Day(args)
    with pytest.raises(RuntimeError):
        day.run()
    spent = json.loads((tmp_path / "spend.json").read_text(encoding="utf-8"))["2026-12"]["days"]["2026-12-03"]
    assert spent == 0.6  # 兩輪都花了錢，第二輪出錯也記得到
    assert not day.work.exists()  # 暫存資料夾也清掉了


def test_write_drops_rows_whose_tasks_are_a_string_or_index_is_bool():
    attrs = grid.Sampler(random.Random(3)).take(2)

    class Client:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                text = json.dumps([{"i": 0, "name": "甲", "tasks": "看行事曆"}, {"i": True, "name": "乙", "tasks": ["x", "y"]},
                                   {"i": 1, "name": "丙", "tasks": ["改點名模組", "收作業"]}], ensure_ascii=False)
                return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})]})

    assert [p["name"] for p in grid.write(Client, "m", attrs, [])] == ["丙"]


def test_ledger_write_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "spend.json"
    daily._save_json(path, {"a": 1})

    def boom(*a, **k):
        raise OSError("磁碟滿了")

    monkeypatch.setattr(daily.os, "replace", boom)
    with pytest.raises(OSError):
        daily._save_json(path, {"a": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}  # 換上去之前失敗：舊帳還在、完整


def test_failed_or_killed_runs_never_reach_train(tmp_path):
    trace = [{"persona": p, "sim_run": r, "task": 0, "action": {"do": "press", "module": m}}
             for p, r, m in (("p1", "ok", "行事曆"), ("p2", "failed", "整理"), ("p3", "killed", "頁面"))]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in trace), encoding="utf-8")
    events = [{"tags": {"persona": "p1", "run_id": "ok"}}, {"tags": {"persona": "p4", "run_id": "early"}}]  # p4 還沒寫軌跡就被殺
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in events), encoding="utf-8")
    day = _day_for_sort(tmp_path)
    day.sort(tmp_path, [{"persona": "p1", "run_id": "ok", "status": "done"},
                        {"persona": "p2", "run_id": "failed", "status": "failed"},  # p3 被殺掉，沒有結果
                        {"persona": "p5", "run_id": "boot", "status": "failed"}])  # p5 一開始就壞，沒有軌跡也沒有事件
    text = (day.out["train"] / "trace.jsonl").read_text(encoding="utf-8")
    assert "p1" in text and "p2" not in text and "p3" not in text
    ev = (day.out["train"] / "events.jsonl").read_text(encoding="utf-8")
    assert "p1" in ev and "p4" not in ev
    assert "p5" not in (day.out["train"] / "summary.json").read_text(encoding="utf-8")
    assert day.dropped["broken"] == 3 and len(day.traj.rows) == 1  # p2、p3、p5；壞的不佔軌跡名額


def test_violations_of_written_modules():
    assert audit.violations("def run(app):\n    app.log('好')\n") == []
    assert audit.violations("from core import scan\ndef run(app): pass\n") == ["import core／ui"]
    assert audit.violations("def run(app):\n    app.call('page.top')\n") == ["用了 app.call 沒寫 NEEDS"]
    assert audit.violations("NEEDS = ('page.top',)\ndef run(app):\n    app.call('page.top')\n") == []
    assert audit.violations("def run(app):\n    p = app.module.folder.parent / '行事曆'\n") == ["寫死別的模組路徑"]
    assert audit.violations("import random\ndef run(app):\n    app.log(random.choice('ab'))\n") == ["run 裡抽籤"]
    assert audit.violations("def run(app)\n    pass\n") == ["跑不起來（語法錯）"]
    assert audit.violations("x = 1\n") == ["跑不起來（沒有 run）"]


def test_module_stats_count_writes_first_press_and_reuse(tmp_path):
    trace = tmp_path / "trace.jsonl"
    rows = [{"persona": "p1", "task": 0, "action": {"do": "create", "name": "我的", "code": "import random\ndef run(app):\n    app.log(random.random())"},
             "origin": "own"},
            {"persona": "p1", "task": 0, "screen": "created", "asked": "我的", "module": "我的", "ok": True, "origin": "own"},
            {"persona": "p1", "task": 0, "action": {"do": "press", "module": "我的"}, "origin": "own"},
            {"persona": "p1", "task": 1, "action": {"do": "press", "module": "我的"}, "origin": "own"},
            {"persona": "p2", "task": 0, "action": {"do": "create", "name": "他的", "code": "def run(app): pass"},
             "origin": "own"},
            {"persona": "p2", "task": 0, "screen": "created", "asked": "他的", "module": "他的", "ok": True, "origin": "own"},
            {"persona": "p2", "task": 0, "screen": "created", "asked": "行事曆", "module": None, "ok": False},
            {"persona": "p2", "task": 0, "action": {"do": "edit_code", "module": "行事曆", "code": "def run(app): pass"},
             "origin": "edited"}]
    trace.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    events = tmp_path / "events.jsonl"
    evs = [{"module": "我的", "kind": "press", "ok": False, "tags": {"persona": "p1", "origin": "own"}},
           {"module": "我的", "kind": "press", "ok": True, "tags": {"persona": "p1", "origin": "own"}},
           {"module": "他的", "kind": "press", "ok": True, "tags": {"persona": "p2", "origin": "own"}}]
    events.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in evs), encoding="utf-8")
    people = {"p1": {"attrs": {"寫出來的品質": "能跑但違反規則：run 裡自己抽籤（random）"}}, "p2": {"attrs": {"寫出來的品質": "能跑"}}}
    st = audit.module_stats([trace], [events], people)
    assert (st["people"], st["made"], len(st["writes"])) == (2, 2, 3)
    assert (st["pressed"], st["ran_ok"], st["reused"]) == (2, 1, 1)
    assert st["create_failed"] == 1  # 跟隨附模組撞名、建不成的那一次  # p1 第一次按失敗；p1 的模組第 2 段又用到
    text = "\n".join(audit.module_report(st, 2))
    assert "run 裡抽籤 1" in text and "第一次按就成功 1 個" in text


def test_own_module_steps_share_one_token():
    assert audit.token({"action": {"do": "press", "module": "阿明的工具"}, "origin": "own"}) == "press:(own)"
    assert audit.token({"action": {"do": "press", "module": "行事曆"}}) == "press:行事曆"


def test_done_run_without_trace_is_not_counted_as_training(tmp_path):
    """逾時整組殺掉時 parts 還沒併：log 裡標 done 的段落沒有軌跡，summary 不准進 train。"""
    trace = [{"persona": "p1", "sim_run": "ok", "task": 0, "action": {"do": "press", "module": "行事曆"}}]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in trace), encoding="utf-8")
    day = _day_for_sort(tmp_path)
    day.sort(tmp_path, [{"persona": "p1", "run_id": "ok", "status": "done"},
                        {"persona": "p6", "run_id": "lost", "status": "done"}])
    kept = json.loads((day.out["train"] / "summary.json").read_text(encoding="utf-8"))
    assert [x["persona"] for x in kept] == ["p1"]
    assert "p6" in (day.out["dropped"] / "summary.json").read_text(encoding="utf-8")


def test_sonnet_wave_cost_is_guessed_before_it_runs():
    day = _day({})
    day.a.wave = 30
    assert day.guess({}, daily.WRITER) == 0.05
    assert day.guess({daily.WRITER: 0.2}, daily.WRITER) == 0.2
    sonnet = day.guess({daily.WRITER: 0.2}, daily.AUDITOR)  # 還沒跑過 Sonnet：照價格比（20 倍）與人數比（6／30）推
    assert sonnet == pytest.approx(0.2 * 20 * 6 / 30)
    assert day.guess({daily.WRITER: 0.2, daily.AUDITOR: 1.5}, daily.AUDITOR) == 1.5


def test_audit_sees_the_real_name_of_own_modules(tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.write_text(json.dumps({"persona": "p1", "sim_run": "r1", "think": "建好了", "origin": "own",
                                 "action": {"do": "create", "name": "test"}}, ensure_ascii=False) + "\n", encoding="utf-8")
    s = audit.sessions(trace)["r1"]
    assert s["tokens"] == ["create:(own)"] and s["lines"] == ["建好了 → create:test（自己做的）"]


def test_violation_checks_do_not_flag_normal_code():
    assert audit.violations("def run(app):\n    log = app.home / 'logs'\n") == []  # 自己的 logs 不是別的模組
    assert audit.violations("import random\n\ndef pick(xs):\n    return random.choice(xs)\n\ndef run(app): pass\n") == []
    assert audit.violations("from random import choice\ndef run(app):\n    app.log(choice('ab'))\n") == ["run 裡抽籤"]


def test_child_gets_the_key_in_a_private_file_not_in_its_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    env = daily.child_env(tmp_path / "work", tmp_path)
    assert "SIM_ANTHROPIC_API_KEY" not in env and "GITHUB_TOKEN" not in env and "sk-test" not in env.values()
    f = Path(env["SIM_KEY_FILE"])
    assert json.loads(f.read_text(encoding="utf-8"))["key"] == "sk-test"
    if os.name == "posix":
        assert f.stat().st_mode & 0o077 == 0  # 只有自己讀得到


def test_cost_without_model_is_not_free():
    assert daily.cost({"model": None, "input": 0, "output": 0}) == 0.0  # 沒用到 token 才算免費
    with pytest.raises(ValueError, match="model"):
        daily.cost({"input": 1000})


def test_new_month_ledger_keeps_the_reviewer_reserve(tmp_path):
    day = _day({}, date="2027-01-02")
    day.a.reserve, day.a.root = 20.0, tmp_path
    day.base, day.meter, day.sim_usd, day.holdout, day.personas = 0.0, {"usd": 1.0}, 0.0, set(), []
    day.save()
    ledger = json.loads((tmp_path / "spend.json").read_text(encoding="utf-8"))
    assert ledger["2027-01"]["reserve"] == 20.0
    assert daily.month_spent(ledger, "2027-01") == 21.0  # 第一天就扣掉保留給審查機器人的


def test_state_files_changed_during_a_wave_are_noticed(tmp_path):
    (tmp_path / "spend.json").write_text("{}", encoding="utf-8")
    before = daily.stamp(tmp_path)
    assert daily.stamp(tmp_path) == before
    (tmp_path / "spend.json").write_text('{"2026-12": {}}', encoding="utf-8")  # 人物寫的程式走出沙盒改了帳本
    assert daily.stamp(tmp_path) != before


def test_mtime_settling_on_a_network_mount_is_not_a_change(tmp_path):
    """/mnt/project-files 寫完幾秒後修改時間會自己再變一次（12/04 的批次因此第 1 輪就誤停）：只看內容。"""
    f = tmp_path / "spend.json"
    f.write_text("{}", encoding="utf-8")
    before = daily.stamp(tmp_path)
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 8_000_000_000))
    assert daily.stamp(tmp_path) == before
    f.write_text("[]", encoding="utf-8")  # 一樣大小、內容不同：要抓到
    assert daily.stamp(tmp_path) != before


def test_wave_that_touched_the_ledger_still_records_its_spend(tmp_path, monkeypatch):
    meter = {"usd": 0.0}
    monkeypatch.setattr(daily, "client_with_meter", lambda: (None, meter))
    args = type("A", (), {"root": tmp_path, "date": "2026-12-03", "budget": 5.0, "month_cap": 175.0, "hours": 1,
                          "dry_run": False, "sonnet_share": 0.0, "wave": 20, "reserve": 20.0, "holdout": 0.0,
                          "holdout_target": 0})

    def fake_wave(a, ids, model, seed, runs, work):
        (tmp_path / "spend.json").write_text("{}", encoding="utf-8")  # 人物的程式走出沙盒，改了帳本
        return [{"persona": ids[0], "run_id": "r1", "status": "done",
                 "usage": {"model": daily.WRITER, "input": 1_000_000, "output": 0}}]

    monkeypatch.setattr(daily, "run_wave", fake_wave)
    monkeypatch.setattr(daily.Day, "new_people", lambda self, n: [{"id": "p1", "name": "甲", "who": "x", "computer_skill": "1/5", "patience": "低", "habits": "", "tasks": []}])
    day = daily.Day(args)
    day.run()
    assert "被改過" in day.stop
    spent = json.loads((tmp_path / "spend.json").read_text(encoding="utf-8"))["2026-12"]["days"]["2026-12-03"]
    assert spent == pytest.approx(0.10)  # 這一輪 Haiku 一百萬 token 輸入的錢照樣記進帳本


def test_api_refusing_mid_day_still_writes_the_report(tmp_path, monkeypatch):
    """帳戶額度到了（400 usage limits），前面幾輪已經收好的資料要有 day.json 和 report.md，不是整個當掉。"""
    class Refused(Exception):  # 跟 anthropic.BadRequestError 一樣的樣子；測試環境不一定裝了 anthropic
        status_code = 400
        message = "You have reached your specified API usage limits."

    Refused.__module__ = "anthropic._exceptions"
    meter = {"usd": 0.0}
    monkeypatch.setattr(daily, "client_with_meter", lambda: (None, meter))
    args = type("A", (), {"root": tmp_path, "date": "2026-12-03", "budget": 5.0, "month_cap": 175.0, "hours": 1,
                          "dry_run": False, "sonnet_share": 0.0, "wave": 20, "reserve": 20.0})
    calls = []

    def wave(self, model):
        calls.append(1)
        meter["usd"] += 0.3
        if len(calls) == 2:
            raise Refused(Refused.message)
        return True

    monkeypatch.setattr(daily.Day, "wave", wave)
    day = daily.Day(args)
    out = day.run()
    assert "API" in out["stop"] and "usage limits" in out["stop"]
    spent = json.loads((tmp_path / "spend.json").read_text(encoding="utf-8"))["2026-12"]["days"]["2026-12-03"]
    assert spent == 0.6
    assert json.loads((tmp_path / "daily/2026-12-03/day.json").read_text(encoding="utf-8"))["stop"] == out["stop"]
    assert (tmp_path / "daily/2026-12-03/report.md").exists()


def test_only_anthropic_4xx_ends_the_day_quietly():
    class E(Exception):
        pass

    E.__module__ = "anthropic._exceptions"
    for code, quiet in ((400, True), (403, True), (429, False), (500, False), (None, False)):
        E.status_code = code
        assert daily.api_refused(E()) is quiet
    assert not daily.api_refused(RuntimeError("API 限流"))
