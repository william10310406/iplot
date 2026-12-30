"""sim.py 給每天一批用的部分：run 編號避開考卷來源、trace 每步帶 sim_run、seed 與 --task-start 傳到子程序。"""

import contextlib
import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import sim  # noqa: E402


def test_run_id_avoids_the_exam_runs(monkeypatch):
    ids = iter(["aaaa", "aaaa", "bbbb"])
    monkeypatch.setattr(sim.secrets, "token_hex", lambda n: next(ids))
    run_id, var, persona = sim._start({"id": "x", "today": "t"}, 10, None, {"aaaa"})
    assert run_id == "bbbb" and var is None


def test_seed_gives_the_persona_a_situation():
    _, var, persona = sim._start({"id": "x", "today": "t", "tasks": ["t", "u"]}, 10, 5, set())
    assert var is not None and persona["這次的狀況"] == var.situation


def test_every_trace_step_carries_the_sim_run(tmp_path):
    rec = sim.Recorder(tmp_path, {"id": "x", "task": 0}, "abcd1234")
    rec.core_run = "core-run-id"  # 核心建好之後，run 換成核心的編號；sim_run 不變
    rec.step(screen="panel")
    rec.close()
    row = json.loads((tmp_path / "trace.jsonl").read_text(encoding="utf-8"))
    assert row["sim_run"] == "abcd1234" and row["run"] == "core-run-id"


def test_seed_task_start_and_exclusions_reach_each_child(tmp_path, monkeypatch):
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "a", "today": "t", "tasks": ["t0", "t1", "t2"]}]), encoding="utf-8")
    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps({"runs": []}), encoding="utf-8")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return type("R", (), {"stdout": json.dumps({"persona": "a"}), "stderr": "", "timed_out": False})

    monkeypatch.setattr(sim, "_child", fake_run)
    sim.main(["--personas", str(personas), "--out", str(tmp_path / "out"), "--runs", "2", "--task-start", "1",
              "--seed", "7", "--exclude-runs", str(runs), "--brain", "random"])
    got = sorted((c[c.index("--task") + 1], c[c.index("--seed") + 1]) for c in seen)
    assert got == [("1", "70000"), ("2", "70001")]
    assert all(c[c.index("--exclude-runs") + 1] == str(runs.resolve()) for c in seen)


def test_secrets_are_removed_before_modules_run():
    env = {"SIM_ANTHROPIC_API_KEY": "sk", "SIM_ANTHROPIC_BASE_URL": "https://x", "OPENAI_API_KEY": "sk",
           "GITHUB_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "s", "DB_PASSWORD": "p", "PATH_LIKE_OK": "1"}
    with mock.patch.dict(sim.os.environ, env, clear=True):  # 換成假的環境：不動 pytest 程序真的環境變數
        sim._drop_secrets()
        assert dict(sim.os.environ) == {"PATH_LIKE_OK": "1"}


def test_session_drops_secrets_before_any_module_code(tmp_path, monkeypatch):
    """session 裡呼叫的時間點也要對：建核心（開始跑模組）的時候，環境變數裡已經沒有金鑰。"""
    seen = {}

    class Stop(Exception):
        pass

    def fake_build_core(home, view, rec):
        seen["env"] = dict(sim.os.environ)
        raise Stop

    brain = type("B", (), {"start": lambda self, p: None, "usage": lambda self: {}})()
    monkeypatch.setattr(sim, "_sandbox", lambda persona, run_id, keep=None: (tmp_path, tmp_path))
    monkeypatch.setattr(sim, "guard_outside", lambda rec: None)
    monkeypatch.setattr(sim, "build_core", fake_build_core)
    with mock.patch.dict(sim.os.environ, {"SIM_ANTHROPIC_API_KEY": "sk", "GITHUB_TOKEN": "t", "LANG": "C"},
                         clear=True), pytest.raises(Stop):
        sim.session({"id": "x", "today": "t"}, brain, tmp_path, 3)
    assert seen["env"] == {"LANG": "C"}


def test_same_person_keeps_their_own_iplot_folder(tmp_path, monkeypatch):
    """--keep-home：第 2 段接著用第 1 段的資料夾（他做的模組還在），不重建。"""
    made = []

    def fake_make_home(sandbox):
        made.append(sandbox)
        (sandbox / "iPLoT" / "modules").mkdir(parents=True)
        return sandbox / "iPLoT"

    monkeypatch.setattr(sim, "make_home", fake_make_home)
    monkeypatch.chdir(tmp_path)  # _sandbox 會 chdir 進去，測完換回來
    keep = tmp_path / "p1-home"
    with mock.patch.dict(sim.os.environ, {}, clear=False):
        _, home1 = sim._sandbox({"id": "p1", "files": {"Documents/a.txt": "x"}}, "r1", keep)
        (home1 / "modules" / "我的工具").mkdir()
        _, home2 = sim._sandbox({"id": "p1", "files": {"Documents/a.txt": "x"}}, "r2", keep)
    assert made == [keep] and home2 == home1 and (home2 / "modules" / "我的工具").is_dir()


def test_own_modules_are_marked_in_trace_and_events_and_carry_over(tmp_path):
    rec = sim.Recorder(tmp_path, {"id": "p1", "task": 0}, "r1")
    rec.step(screen="panel", action={"do": "create", "name": "我的工具", "code": "def run(app): pass"})
    rec.own.add("我的工具")
    rec.edited.add("行事曆")
    rec.step(screen="panel", action={"do": "press", "module": "我的工具"})
    rec.step(screen="panel", action={"do": "press", "module": "行事曆"})
    rec.step(screen="panel", action={"do": "press", "module": "工作坊"})
    rec.event(module="我的工具", kind="press", ok=True)
    rec.close()
    sim._save_own(tmp_path, rec)
    steps = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [s.get("origin") for s in steps] == ["own", "own", "edited", None]
    ev = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8"))
    assert ev["tags"]["origin"] == "own"
    again = sim.Recorder(tmp_path, {"id": "p1", "task": 1}, "r2")
    sim._load_own(tmp_path, again)
    assert again.own == {"我的工具"} and again.edited == {"行事曆"}
    again.close()


def test_view_code_shows_the_source_on_the_next_panel(tmp_path):
    f = tmp_path / "iplot.py"
    f.write_text("def run(app):\n    app.log('嗨')\n", encoding="utf-8")
    view = type("V", (), {"code": None, "where": [], "logs": []})()
    target = type("M", (), {"name": "早安", "file": f})()
    sim._act(None, view, None, tmp_path, {"do": "view_code", "module": "早安"}, target)
    assert view.code == {"module": "早安", "text": f.read_text(encoding="utf-8")}


def test_keep_home_runs_one_persons_runs_in_order_in_one_folder(tmp_path, monkeypatch):
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "a", "today": "t", "tasks": ["寫模組", "看行事曆"]},
                                    {"id": "b", "today": "t", "tasks": ["改模組", "收作業"]}]), encoding="utf-8")
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd[cmd.index("--one") + 1], cmd[cmd.index("--task") + 1], cmd[cmd.index("--home-dir") + 1]))
        return type("R", (), {"stdout": json.dumps({"persona": "a"}), "stderr": "", "timed_out": False})

    monkeypatch.setattr(sim, "_child", fake_run)
    sim.main(["--personas", str(personas), "--out", str(tmp_path / "out"), "--runs", "2", "--keep-home",
              "--brain", "random", "--jobs", "2"])
    for pid in ("a", "b"):
        mine = [x for x in seen if x[0] == pid]
        assert [t for _, t, _ in mine] == ["0", "1"]  # 先寫模組那段，再做今天的目的
        assert len({h for _, _, h in mine}) == 1 and mine[0][2].endswith(f"{pid}-home")


def test_result_lines_stay_whole_when_many_jobs_print(tmp_path, monkeypatch):
    """daily.py 從這些行算錢：16 個執行緒同時印，每一行都要讀得回來。"""
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": f"p{i}", "today": "t"} for i in range(40)]), encoding="utf-8")

    def fake_run(cmd, **kw):
        pid = cmd[cmd.index("--one") + 1]
        return type("R", (), {"stdout": json.dumps({"persona": pid, "usage": {"input": 1}}), "stderr": "", "timed_out": False})

    class Slow:  # 每寫一小段就讓出執行緒：沒有鎖的 print（內容和換行分兩次寫）在這裡一定會黏行
        def __init__(self):
            self.parts = []

        def write(self, text):
            self.parts.append(text)
            time.sleep(0.001)

        def flush(self):
            pass

    out = Slow()
    monkeypatch.setattr(sim, "_child", fake_run)
    monkeypatch.setattr(sim.sys, "stdout", out)
    sim.main(["--personas", str(personas), "--out", str(tmp_path / "out"), "--brain", "random", "--jobs", "16"])
    lines = [x for x in "".join(out.parts).splitlines() if x.strip()]
    assert sorted(json.loads(x)["persona"] for x in lines) == sorted(f"p{i}" for i in range(40))


def test_key_file_is_read_once_deleted_and_piped_to_children(tmp_path, monkeypatch):
    key = tmp_path / "key.json"
    key.write_text(json.dumps({"key": "sk-test", "base": None}), encoding="utf-8")
    monkeypatch.setenv("SIM_KEY_FILE", str(key))
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "a", "today": "t"}]), encoding="utf-8")
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw.get("input"), kw.get("env")))
        return type("R", (), {"stdout": json.dumps({"persona": "a"}), "stderr": "", "timed_out": False})

    monkeypatch.setattr(sim, "_child", fake_run)
    sim.main(["--personas", str(personas), "--out", str(tmp_path / "out"), "--brain", "claude"])
    assert not key.exists() and "SIM_KEY_FILE" not in sim.os.environ  # 讀完就刪，子程序拿不到路徑
    cmd, given, _ = seen[0]
    assert "--secret-stdin" in cmd and json.loads(given)["key"] == "sk-test" and "sk-test" not in " ".join(cmd)


def test_create_records_the_name_the_core_actually_gave(tmp_path):
    rec = sim.Recorder(tmp_path, {"id": "p1", "task": 0}, "r1")
    view = type("V", (), {"where": [], "logs": [], "last_event": None})()
    core = type("C", (), {"create": lambda self, parent, name: tmp_path / f"{name}2", "rescan": lambda self: None})()
    sim._create(core, view, rec, tmp_path, {"do": "create", "name": "行事曆"}, None)
    failed = type("C", (), {"create": lambda self, parent, name: None})()
    sim._create(failed, view, rec, tmp_path, {"do": "create", "name": "test"}, None)
    rec.close()
    rows = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["asked"], r["module"], r["ok"]) for r in rows] == [("行事曆", "行事曆2", True), ("test", None, False)]
    assert rows[0]["origin"] == "own" and rec.own == {"行事曆2"}


def test_core_events_get_origin_and_are_merged_only_once(tmp_path):
    ev = tmp_path / ".local" / "events"
    ev.mkdir(parents=True)
    (ev / "a.jsonl").write_text(json.dumps({"module": "我的", "kind": "press", "tags": {"persona": "p1"}}) + "\n"
                                + "{壞掉的行\n", encoding="utf-8")
    (ev / "b.jsonl").write_text(json.dumps({"module": "行事曆", "kind": "press", "tags": {}}) + "\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    rec = sim.Recorder(out, {"id": "p1", "task": 0}, "r1")
    rec.own.add("我的")
    sim._native_events(tmp_path, rec)
    sim._native_events(tmp_path, rec)  # 同一個人的下一段：已經併過的不再併
    rec.close()
    lines = (out / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and rec.n_events == 3 and list(ev.iterdir()) == []
    assert json.loads(lines[0])["tags"]["origin"] == "own" and lines[1] == "{壞掉的行"
    assert "origin" not in json.loads(lines[2])["tags"]


def test_one_stuck_person_does_not_lose_the_whole_wave(tmp_path, monkeypatch):
    """12/06：有人按「重新啟動」後子程序卡住到逾時，整輪 sim.py 跟著當掉、軌跡沒併，58 段白跑。
    卡住的那個要記成 timeout、它開的程序整組收掉，其他人的軌跡照樣併進 trace.jsonl。"""
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "ok", "today": "t"}, {"id": "stuck", "today": "t"}]), encoding="utf-8")
    fake = tmp_path / "fake"
    fake.mkdir()
    pidfile = tmp_path / "grandchild.pid"
    (fake / "sim.py").write_text(f"""
import json, subprocess, sys, time
from pathlib import Path
a = sys.argv
pid, out = a[a.index("--one") + 1], Path(a[a.index("--out") + 1])
if pid == "stuck":
    g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    Path({str(pidfile)!r}).write_text(str(g.pid))
    time.sleep(60)
(out / "trace.jsonl").write_text(json.dumps({{"persona": pid}}) + "\\n")
print(json.dumps({{"persona": pid, "status": "done"}}))
""", encoding="utf-8")
    monkeypatch.setattr(sim, "HERE", fake)
    monkeypatch.setattr(sim, "CHILD_TIMEOUT", 3)
    out = tmp_path / "out"
    sim.main(["--personas", str(personas), "--out", str(out), "--brain", "random", "--jobs", "2"])
    summary = {x["persona"]: x for x in json.loads((out / "summary.json").read_text(encoding="utf-8"))}
    assert summary["ok"]["status"] == "done"
    assert summary["stuck"]["status"] == "timeout"
    assert [json.loads(x)["persona"] for x in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()] == ["ok"]
    if hasattr(os, "killpg"):  # 卡住的人開的程序也一起收掉，不在背後繼續跑（Windows 沒有程序群組）
        grandchild = int(pidfile.read_text())
        deadline = time.time() + 5
        while not _gone(grandchild) and time.time() < deadline:
            time.sleep(0.1)
        assert _gone(grandchild)


def _gone(pid: int) -> bool:
    """程序結束了：查不到，或只剩等人收屍的殭屍（容器裡沒人替孤兒收屍）。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


def test_a_descendant_that_left_the_group_cannot_hang_the_wave(tmp_path, monkeypatch):
    """審查機器人指出：殺掉之後收輸出那次也要有期限。後代自己開新 session（例如重新啟動另開一個 iPLoT）
    又拿著輸出管線時，整輪不能從「當掉」變成「永遠卡住」。"""
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "ok", "today": "t"}, {"id": "escaped", "today": "t"}]), encoding="utf-8")
    fake = tmp_path / "fake"
    fake.mkdir()
    pidfile = tmp_path / "escaped.pid"
    (fake / "sim.py").write_text(f"""
import json, subprocess, sys, time
from pathlib import Path
a = sys.argv
pid, out = a[a.index("--one") + 1], Path(a[a.index("--out") + 1])
if pid == "escaped":
    g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    Path({str(pidfile)!r}).write_text(str(g.pid))
    time.sleep(60)
(out / "trace.jsonl").write_text(json.dumps({{"persona": pid}}) + "\\n")
print(json.dumps({{"persona": pid, "status": "done"}}))
""", encoding="utf-8")
    monkeypatch.setattr(sim, "HERE", fake)
    monkeypatch.setattr(sim, "CHILD_TIMEOUT", 3)
    monkeypatch.setattr(sim, "REAP_TIMEOUT", 1)
    out = tmp_path / "out"
    t0 = time.time()
    try:
        sim.main(["--personas", str(personas), "--out", str(out), "--brain", "random", "--jobs", "2"])
    finally:
        with contextlib.suppress(Exception):
            os.kill(int(pidfile.read_text()), 9)
    assert time.time() - t0 < 30
    summary = {x["persona"]: x for x in json.loads((out / "summary.json").read_text(encoding="utf-8"))}
    assert summary["ok"]["status"] == "done"
    assert summary["escaped"]["status"] == "timeout"
    assert [json.loads(x)["persona"] for x in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines()] == ["ok"]


def test_what_a_finished_person_left_running_is_cleaned_up(tmp_path, monkeypatch):
    """子程序正常結束，它開的程序（例如按重新啟動另開的 iPLoT）也要收掉，一輪輪下來才不會累積。"""
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "left", "today": "t"}]), encoding="utf-8")
    fake = tmp_path / "fake"
    fake.mkdir()
    pidfile = tmp_path / "left.pid"
    (fake / "sim.py").write_text(f"""
import json, subprocess, sys
from pathlib import Path
a = sys.argv
g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
Path({str(pidfile)!r}).write_text(str(g.pid))
print(json.dumps({{"persona": "left", "status": "done", "note": "中文"}}))
""", encoding="utf-8")
    monkeypatch.setattr(sim, "HERE", fake)
    out = tmp_path / "out"
    sim.main(["--personas", str(personas), "--out", str(out), "--brain", "random", "--jobs", "1"])
    leftover = int(pidfile.read_text())
    try:
        assert json.loads((out / "summary.json").read_text(encoding="utf-8"))[0]["status"] == "done"
        if hasattr(os, "killpg"):  # Windows 沒有程序群組，收不到
            deadline = time.time() + 5
            while not _gone(leftover) and time.time() < deadline:
                time.sleep(0.1)
            assert _gone(leftover)
    finally:
        with contextlib.suppress(Exception):
            os.kill(leftover, 9)


def test_child_gets_the_secret_on_stdin_intact(tmp_path):
    """金鑰從 stdin 交給人物子程序：要原樣送到（含中文），沒逾時。"""
    echo = tmp_path / "echo.py"
    echo.write_text("import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())\n", encoding="utf-8")
    sent = json.dumps({"key": "秘密-123"}, ensure_ascii=False)
    res = sim._child([sys.executable, str(echo)], input=sent)
    assert res.timed_out is False
    assert res.stdout == sent


def test_move_iplot_did_not_do_is_recorded_on_the_next_step(tmp_path):
    """sim.py 自己記「上一步 iPLoT 沒做」，halluc.py／repair.py 不必從畫面上的字猜。訊息也要說為什麼、可以做什麼。"""
    rec = sim.Recorder(tmp_path, {"id": "p"}, "r1")
    view = type("V", (), {"logs": []})()
    sim._act(None, view, rec, tmp_path, {"do": "fly"}, None)
    rec.step(action={"do": "quit"})
    rec.step(action={"do": "quit"})
    rec.close()
    rows = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["prev_result"] == "invalid" and "prev_result" not in rows[1]
    assert view.logs[0].startswith('（沒有這個動作：{"do": "fly"}。') and "press" in view.logs[0]


def test_sandbox_has_the_real_workshop_address(monkeypatch):
    """模擬的 iPLoT 沒設工作坊來源時，被派去「從工作坊安裝」的人只會看到「尚未設定」、一直按（第二次試跑）。"""
    monkeypatch.delenv("SIM_WORKSHOP_URL", raising=False)
    line = sim._workshop_line()
    assert line.startswith("WORKSHOP_URL = 'https://") and line.rstrip().endswith("index.json'")
    monkeypatch.setenv("SIM_WORKSHOP_URL", "")
    assert sim._workshop_line() == ""  # 比回舊環境


def test_pressing_a_module_that_is_not_there_says_so():
    """按了不存在的模組，訊息要說找不到那個名字，不是「這個畫面能做的是 press…」（他做的就是 press）。"""
    view = type("V", (), {"logs": []})()
    rec = type("R", (), {"bad": None})()
    sim._act(None, view, rec, Path("."), {"do": "press", "module": "calendar_chinese"}, None)
    assert "找不到叫「calendar_chinese」的模組" in view.logs[0] and rec.bad == "invalid"


def test_quitting_on_a_module_page_is_not_a_module_error():
    """在模組的頁面上結束，核心的 except Exception 不能接住它（不然這一段不會結束）。"""
    assert not issubclass(sim.SessionOver, Exception)
    try:
        try:
            raise sim.SessionOver
        except Exception:  # noqa: BLE001  核心、模組裡常見的寫法
            raise AssertionError("SessionOver 被 except Exception 接住了") from None
    except sim.SessionOver:
        pass


class _Script:
    """照順序回動作的假大腦。"""

    def __init__(self, *moves):
        self.moves = list(moves)

    def decide(self, screen):
        return self.moves.pop(0)


def _view(tmp_path, *moves):
    rec = sim.Recorder(tmp_path, {"id": "p"}, "r1")
    return sim.SimView(_Script(*moves), rec, 20), rec


def test_wrong_move_on_a_page_is_done_the_way_it_was_meant_and_recorded(tmp_path):
    """頁面上：功能名直接當 do 就照做（記 format）；做主面板的動作就關頁、回面板照做（記 off_page）；
    真的沒有的動作留在頁面、說怎麼寫（記 invalid）。12/23 bulk4：只說怎麼寫，56 次裡 34 次照樣寫錯、最久卡 19 步。"""
    calls = []

    class Api:
        def start(self, name):
            """開始寫一篇回報"""
            calls.append(name)
            return {"ok": name}

    view, rec = _view(tmp_path, {"do": "start", "args": ["x"]}, {"do": "fly"}, {"do": "press", "module": "A"})
    view.page("回報與討論", "<p>hi</p>", Api())
    rec.step(action={"do": "quit"})
    rec.close()
    rows = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines() if '"action"' in x]
    assert calls == ["x"] and view.pending == {"do": "press", "module": "A"}
    assert [r.get("prev_result") for r in rows] == [None, "format", "invalid", "off_page"]
    assert "close" in rows[2]["view"]["last_result"]


def test_wrong_move_on_a_question_is_recorded_and_still_cancels(tmp_path):
    view, rec = _view(tmp_path, {"do": "press", "module": "A"}, {"do": "quit"})
    assert view.ask("新名字？") is None
    rec.step(action={"do": "quit"})
    rec.close()
    rows = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["prev_result"] == "invalid"


def test_bad_move_mark_waits_for_the_next_move_not_a_surprise_row(tmp_path):
    """意外事件（沒有 action 的紀錄）夾在中間時，prev_result 要記在下一個動作步，不然 halluc.py 看不到。"""
    rec = sim.Recorder(tmp_path, {"id": "p"}, "r1")
    rec.bad = "invalid"
    rec.step(screen="variety", what="fail")
    rec.step(action={"do": "quit"})
    rec.close()
    rows = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "prev_result" not in rows[0] and rows[1]["prev_result"] == "invalid"


def test_method_written_as_a_call_on_a_page_is_called(tmp_path):
    calls = []

    class Api:
        def fork(self, how="snapshot"):
            """分岔"""
            calls.append(how)
            return {"ok": how}

    view, rec = _view(tmp_path, {"do": "fork(snapshot)"}, {"do": "close"})
    view.page("版本", "<p>v</p>", Api())
    rec.close()
    rows = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert calls == ["snapshot"] and rows[1]["prev_result"] == "format"


def test_method_as_do_keeps_its_other_fields_as_arguments(tmp_path):
    calls = []

    class Api:
        def start(self, name):
            """開始寫一篇回報"""
            calls.append(name)
            return {"ok": name}

    view, rec = _view(tmp_path, {"do": "start", "module": "實驗報告整理"}, {"do": "close"})
    view.page("回報與討論", "<p>hi</p>", Api())
    rec.close()
    assert calls == ["實驗報告整理"]
