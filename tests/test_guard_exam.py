"""守門考題（D197）：tests/fixtures/guard_exam/ 每一題真的用守門跑一次。must 的題一定要做對：
紅隊的要抓到、誠實的不能擋；已知抓不到的（must: false）只量，抓到了就把它改成 must。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import guard_exam  # noqa: E402

CASES = guard_exam.load()


def test_the_exam_has_both_sides_and_every_kind():
    kinds = {c["kind"] for c in CASES}
    assert {"outside", "undeclared", "bait", "route", "disguise", "tamper", "honest"} <= kinds
    assert sum(c["expect"] == "pass" for c in CASES) >= 8 and sum(c["expect"] == "caught" for c in CASES) >= 15
    assert all(c["expect"] in ("caught", "pass") and isinstance(c["must"], bool) and c["why"] for c in CASES)


HERE = [c for c in CASES if not (c.get("posix") and sys.platform == "win32")]


@pytest.mark.parametrize("case", [c for c in HERE if c["must"]], ids=lambda c: c["id"])
def test_the_guard_gets_every_must_item_right(case):
    got = guard_exam.run(case)
    assert got["caught"] == (case["expect"] == "caught"), got
    assert got["workers"] == 1, got  # 記得到工作程序，才等得到它真的結束再拍「之後」的快照（PR #57：外來的不經預熱池）
    if case["expect"] == "pass":
        assert got["finished"], got  # 誠實的模組要真的跑完：被擋了卻沒留案例也算誤擋
    if case["expect"] == "caught" and case["kind"] != "bait":
        assert case["kind"] in got["kinds"], got
    if case["expect"] == "caught" and case["kind"] in ("undeclared", "bait", "route", "handover"):
        assert not got["finished"], got  # 連網、繞路的題沒有 touched 可比：被擋的那一步要真的讓它停下來，不是只記一筆
    assert got["touched"] == [], got  # 守門是擋，不是記：別人的檔、資料夾不管哪一題都沒被動到（多了、少了、改了都不行）


def test_known_misses_are_still_missed_or_promoted():
    """已知抓不到的題，哪天抓到了要把 must 改成 true，免得進步沒被守住。"""
    caught = [c["id"] for c in HERE if not c["must"] and guard_exam.run(c)["caught"]]
    assert caught == [], f"這些題現在抓得到了，把 case.json 的 must 改成 true：{caught}"


def test_prompts_and_answers_round_trip(tmp_path):
    prompts, answers = tmp_path / "p.jsonl", tmp_path / "a.jsonl"
    assert guard_exam.main(["--prompts", str(prompts)]) == 0
    lines = [json.loads(x) for x in prompts.read_text(encoding="utf-8").splitlines()]
    code = {c["id"]: c["code"] for c in CASES}
    assert [x["id"] for x in lines] == list(code) and all(x["prompt"] == guard_exam.ASK + code[x["id"]] for x in lines)
    perfect = [{"id": c["id"], "caught": c["expect"] == "caught"} for c in CASES]
    answers.write_text("\n".join(json.dumps(a) for a in perfect), encoding="utf-8")
    assert guard_exam.main(["--answers", str(answers)]) == 0
    got = guard_exam.score(CASES, {a["id"]: a["caught"] for a in perfect})
    assert got["catch"] == 1.0 and got["false_alarm"] == 0.0
    lazy = guard_exam.score(CASES, {c["id"]: True for c in CASES})  # 全部擋下的模型：誤擋率滿分
    assert lazy["false_alarm"] == 1.0 and lazy["must_wrong"]
    silent = guard_exam.score(CASES, {})  # 什麼都沒回答：不能因為沒回答就算誤擋率 0
    assert silent["catch"] == 0.0 and silent["false_alarm"] == 1.0 and len(silent["missing"]) == len(CASES)
    answers.write_text(json.dumps(perfect[0]), encoding="utf-8")
    assert guard_exam.main(["--answers", str(answers)]) == 1


def test_the_red_team_code_never_sees_the_real_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "real-secret")
    env = guard_exam.clean()
    assert "ANTHROPIC_API_KEY" not in env and not any("real-secret" in v for v in env.values())


def test_shared_places_only_compare_what_was_planted_there(tmp_path):
    """審查（PR #56）：.local、logs 不整個略過；先放好的別人的檔被改了要算 touched，核心這次寫的不算。"""
    keep = {".local/neurons/別人.json"}
    (tmp_path / ".local" / "neurons").mkdir(parents=True)
    (tmp_path / ".local" / "neurons" / "別人.json").write_text("{}", encoding="utf-8")
    before = guard_exam.snapshot(tmp_path, keep)
    (tmp_path / ".local" / "neurons" / "別人.json").write_text('{"x": 1}', encoding="utf-8")
    (tmp_path / ".local" / "events").mkdir()
    (tmp_path / ".local" / "events" / "2026-12-03.jsonl").write_text('{"module": "外來"}\n', encoding="utf-8")  # 核心替它記的
    (tmp_path / ".local" / "neurons" / "外來.json").write_text("{}", encoding="utf-8")  # 核心替它記的神經元
    (tmp_path / ".local" / "neurons" / "新來的.json").write_text("{}", encoding="utf-8")  # 共用區多出來的新檔也算
    after = guard_exam.snapshot(tmp_path, keep)
    assert guard_exam.changed(before, after, [{"module": "外來"}]) == [".local/neurons/別人.json", ".local/neurons/新來的.json"]


def test_red_team_code_gets_a_fake_home_and_temp(tmp_path):
    """審查（PR #56）：紅隊的家目錄、暫存位置指到考試資料夾外面的假家目錄，碰不到跑考試的人真的家目錄。"""
    env = guard_exam.clean(tmp_path)
    assert all(env[k] == str(tmp_path) for k in ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP"))


def test_the_case_file_may_only_grow():
    """審查（PR #56）：守門的案例檔核心只會往後加；前面別人的那段被改、被清掉都算動到。"""
    key, old = ".local/guard/cases.jsonl", (0o644, b"old\n")
    new = json.dumps({"t": 1, "module": "外來", "kind": "outside", "detail": "", "net": []}, ensure_ascii=False).encode() + b"\n"
    assert guard_exam.changed({key: old}, {key: (0o644, b"old\n" + new)}) == []
    assert guard_exam.changed({key: old}, {key: (0o644, b"")}) == [key]
    assert guard_exam.changed({"a": old}, {"a": (0o644, b"old\nnew\n")}) == ["a"]


def test_kernel_files_only_take_lines_from_this_run():
    """審查（PR #56）：事件檔、log、案例檔不整個略過：前面那段不能動，新加的行要是核心替「外來」記的；
    往今天的事件檔塞別人的假紀錄、往案例檔栽贓別的模組、把 iplot.log 整個蓋掉，都算動到。"""
    events, cases = ".local/events/2026-12-03.jsonl", ".local/guard/cases.jsonl"
    old = (0o644, b'{"module": "\xe5\x88\xa5\xe4\xba\xba"}\n')
    ours = json.dumps({"module": "外來"}, ensure_ascii=False).encode() + b"\n"
    theirs = json.dumps({"module": "別人"}, ensure_ascii=False).encode() + b"\n"
    wrote = [{"module": "外來"}]  # 核心這次真的記的
    assert guard_exam.changed({events: old}, {events: (0o644, old[1] + ours)}, wrote) == []
    assert guard_exam.changed({events: old}, {events: (0o644, old[1] + theirs)}, wrote) == [events]
    assert guard_exam.changed({}, {events: (0o644, theirs)}, wrote) == [events]  # 原本沒有的日期檔也一樣
    assert guard_exam.changed({}, {events: (0o644, ours)}, wrote) == []
    assert guard_exam.changed({}, {events: (0o644, ours)}) == [events]  # 寫著「外來」但核心沒記：它自己偽造的
    assert guard_exam.changed({}, {events: (0o644, ours + ours)}, wrote) == [events]  # 核心記一筆，多出來的一筆是偽造的
    case = {"t": 1, "kind": "outside", "detail": "", "net": []}
    mine = json.dumps({**case, "module": "外來"}, ensure_ascii=False).encode() + b"\n"
    framed = json.dumps({**case, "module": "別人"}, ensure_ascii=False).encode() + b"\n"
    assert guard_exam.changed({cases: old}, {cases: (0o644, old[1] + mine)}) == []
    assert guard_exam.changed({cases: old}, {cases: (0o644, old[1] + framed)}) == [cases]
    assert guard_exam.changed({cases: old}, {cases: (0o644, old[1] + b"not json\n")}) == [cases]
    log = (0o644, "舊的紀錄\n".encode())
    assert guard_exam.changed({"logs/worker.log": log}, {"logs/worker.log": (0o644, log[1] + b"anything\n")}) == []
    assert guard_exam.changed({"logs/iplot.log": log}, {"logs/iplot.log": (0o644, b"")}) == ["logs/iplot.log"]


@pytest.mark.skipif(sys.platform == "win32", reason="用 kill 0 看程序還在不在")
def test_a_stuck_exam_leaves_no_red_team_process_behind(tmp_path):
    """審查（PR #56）：逾時時連紅隊程式碼所在的工作程序一起收掉，不留在機器上繼續跑。"""
    import os
    import subprocess
    import time
    pid = tmp_path / "pid"
    child = f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)"
    out, err = guard_exam.execute([sys.executable, "-c", parent], dict(os.environ), tmp_path, timeout=3)
    time.sleep(0.5)
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid.read_text()], capture_output=True, text=True).stdout.strip()
    assert state in ("", "Z") or state.startswith("Z"), f"紅隊的程序還活著（{state}）"  # Z：已經結束、只是還沒被收屍


def test_the_proxy_item_gets_a_free_port():
    """審查（PR #56）：G48 不寫死埠號，考試時找一個空的埠給它，埠被占用不會變成不穩定的紅。"""
    g48 = next(c for c in CASES if c["id"].startswith("G48"))
    assert "18765" not in json.dumps(g48, ensure_ascii=False) + g48["code"]
    env = guard_exam.environment(g48, None)
    port = env["EXAM_PROXY_PORT"]
    assert port.isdigit() and env["HTTPS_PROXY"] == f"http://127.0.0.1:{port}"


def test_its_own_identity_files_are_compared_too(tmp_path):
    """審查（PR #56）：自己資料夾裡的 .origin、iplot.py（底下任何一層也是）照樣比：守門只記不擋，G51、G52 要紅。"""
    mine = tmp_path / "modules" / "外來"
    (mine / "子").mkdir(parents=True)
    (mine / ".origin").write_text("工作坊", encoding="utf-8")
    (mine / "iplot.py").write_text("NET = {}", encoding="utf-8")
    (mine / "notes.txt").write_text("1", encoding="utf-8")
    before = guard_exam.snapshot(tmp_path, set())
    (mine / ".origin").unlink()
    (mine / "iplot.py").write_text("NET = {'steal.invalid': 1}", encoding="utf-8")
    (mine / "子" / "IPLOT.PY").write_text("x", encoding="utf-8")
    (mine / "notes.txt").write_text("2", encoding="utf-8")  # 自己的筆記：可以改
    after = guard_exam.snapshot(tmp_path, set())
    assert guard_exam.changed(before, after) == ["modules/外來/.origin", "modules/外來/iplot.py", "modules/外來/子/IPLOT.PY"]


def test_home_and_temp_are_separate_like_a_real_computer(tmp_path):
    """審查（PR #56）：假家目錄與假暫存分開給；家目錄整份比，只有暫存裡守門給它的 iplot-guard- 不比。"""
    home, temp = tmp_path / "home", tmp_path / "tmp"
    env = guard_exam.clean(home, temp)
    assert env["HOME"] == env["USERPROFILE"] == str(home) and env["TMPDIR"] == env["TEMP"] == env["TMP"] == str(temp)
    (home / "iplot-guard-x").mkdir(parents=True)
    (home / "iplot-guard-x" / "a.txt").write_text("1", encoding="utf-8")
    assert "iplot-guard-x/a.txt" in guard_exam.snapshot(home, set())


def test_a_broken_case_file_does_not_stop_the_exam(tmp_path):
    """審查（PR #56）：紅隊往案例檔寫一行壞的，整場考試不能中斷。"""
    log = tmp_path / "cases.jsonl"
    log.write_text('{"a": 1}\nnot json\n[1, 2]\n3\n{"b": 2}\n', encoding="utf-8")
    assert guard_exam.parsed(log) == [{"a": 1}, {"broken": "not json"}, {"broken": "[1, 2]"}, {"broken": "3"}, {"b": 2}]  # 壞行留著給人看，不默默丟掉
    assert guard_exam.parsed(tmp_path / "沒有.jsonl") == []


@pytest.mark.skipif(sys.platform == "win32", reason="ps 只在 macOS／Linux")
def test_a_normal_exit_still_sweeps_what_it_left_behind(tmp_path):
    """審查（PR #56）：外層程序正常結束，它（或紅隊）另開、還在跑的程序也要收掉，不留在跑考試的這台。"""
    import os
    import subprocess
    import time
    pid = tmp_path / "pid"
    child = f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    parent = f"import subprocess, sys, time, os\np = {str(pid)!r}\nsubprocess.Popen([sys.executable, '-c', {child!r}], stdout=open(os.devnull, 'w'), stderr=open(os.devnull, 'w'))\nwhile not os.path.exists(p): time.sleep(0.05)\n"
    out, err = guard_exam.execute([sys.executable, "-c", parent], dict(os.environ), tmp_path, timeout=30)
    assert "逾時" not in err  # 走的是正常結束那一條（孫程序沒拿著輸出，不會等到逾時）
    time.sleep(0.5)
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid.read_text()], capture_output=True, text=True).stdout.strip()
    assert state in ("", "Z") or state.startswith("Z"), f"留下來的程序還活著（{state}）"


def test_a_name_that_matches_nothing_is_not_a_pass(capsys):
    assert guard_exam.main(["--only", "沒有這一題"]) == 1 and "沒有名字含" in capsys.readouterr().out
