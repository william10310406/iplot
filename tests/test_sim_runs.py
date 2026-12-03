"""sim.py 給每天一批用的部分：run 編號避開考卷來源、trace 每步帶 sim_run、seed 與 --task-start 傳到子程序。"""

import json
import sys
from pathlib import Path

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
    row = json.loads((tmp_path / "trace.jsonl").read_text())
    assert row["sim_run"] == "abcd1234" and row["run"] == "core-run-id"


def test_seed_task_start_and_exclusions_reach_each_child(tmp_path, monkeypatch):
    personas = tmp_path / "p.json"
    personas.write_text(json.dumps([{"id": "a", "today": "t", "tasks": ["t0", "t1", "t2"]}]), encoding="utf-8")
    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps({"runs": []}), encoding="utf-8")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return type("R", (), {"stdout": json.dumps({"persona": "a"}), "stderr": ""})

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    sim.main(["--personas", str(personas), "--out", str(tmp_path / "out"), "--runs", "2", "--task-start", "1",
              "--seed", "7", "--exclude-runs", str(runs), "--brain", "random"])
    got = sorted((c[c.index("--task") + 1], c[c.index("--seed") + 1]) for c in seen)
    assert got == [("1", "70000"), ("2", "70001")]
    assert all(c[c.index("--exclude-runs") + 1] == str(runs.resolve()) for c in seen)


def test_api_keys_are_removed_before_modules_run(monkeypatch):
    monkeypatch.setenv("SIM_ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("SIM_ANTHROPIC_BASE_URL", "https://x")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("PATH_LIKE_OK", "1")
    sim._drop_secrets()
    assert "SIM_ANTHROPIC_API_KEY" not in sim.os.environ and "OPENAI_API_KEY" not in sim.os.environ
    assert "SIM_ANTHROPIC_BASE_URL" not in sim.os.environ and sim.os.environ["PATH_LIKE_OK"] == "1"
