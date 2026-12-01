"""tools/simulate/to_train.py：合成比例上限、評測集隔離、冷啟動要明著同意。"""

import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("to_train", Path(__file__).parents[1] / "tools/simulate/to_train.py")
tt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tt)


def _trace(tmp_path, runs):
    rows = []
    for persona, n, source in runs:
        for i in range(n):
            r = {"v": 1, "t": f"2026-12-01T00:00:{i:02d}", "id": f"{persona}{i}", "run": "r", "persona": persona,
                 "screen": "panel", "view": {"kind": "panel", "who": persona, "i": i}, "think": "想打開", "action": {"do": "press"}}
            if source:
                r["source"] = source
            rows.append(r)
    d = tmp_path / "sim"
    d.mkdir()
    (d / "trace.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


def _manifest(out):
    return json.loads((out / "manifest.json").read_text(encoding="utf-8"))


def test_only_synthetic_needs_bootstrap(tmp_path):
    d = _trace(tmp_path, [("a", 5, None), ("b", 5, None)])
    with pytest.raises(SystemExit):
        tt.main([str(d), "--out", str(tmp_path / "o")])
    tt.main([str(d), "--out", str(tmp_path / "o"), "--bootstrap"])
    m = _manifest(tmp_path / "o")
    assert m["bootstrap_only_synthetic"] and m["counts"]["test"] == 0


def test_synthetic_capped_and_never_in_test(tmp_path):
    d = _trace(tmp_path, [("a", 4, "real"), ("b", 4, "real"), ("c", 30, None), ("d", 30, None), ("e", 30, None)])
    out = tmp_path / "o"
    tt.main([str(d), "--out", str(out), "--max-synthetic", "0.5", "--real-weight", "1"])
    m = _manifest(out)
    assert m["synthetic_ratio"] <= 0.5
    assert m["test_from"]["reviewed_synthetic"] == 0
    assert all(not i.startswith(("c", "d", "e")) for i in m["ids"]["test"])
    assert not set(m["ids"]["valid"]) & set(m["ids"]["train"])


def test_reviewed_synthetic_goes_to_test_only(tmp_path):
    d = _trace(tmp_path, [("a", 4, "real"), ("c", 10, None), ("d", 10, None)])
    rev = tmp_path / "rev.txt"
    rev.write_text("c3\n", encoding="utf-8")
    out = tmp_path / "o"
    tt.main([str(d), "--out", str(out), "--reviewed", str(rev)])
    m = _manifest(out)
    assert "c3" in m["ids"]["test"] and "c3" not in m["ids"]["train"] + m["ids"]["valid"]


def test_fallback_and_random_steps_are_dropped(tmp_path):
    d = _trace(tmp_path, [("a", 3, None)])
    rows = [json.loads(x) for x in (d / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    rows[0]["think"] = "random"
    rows[1]["action"]["fallback"] = True
    (d / "trace.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    examples, dropped = tt.build(tt.load_steps([d]))
    assert [e["id"] for e in examples] == ["a2"] and sum(dropped.values()) == 2


def test_review_verdicts(tmp_path):
    d = _trace(tmp_path, [("a", 4, "real"), ("c", 10, None), ("d", 10, None)])
    rev = tmp_path / "rev.jsonl"
    rev.write_text("\n".join(json.dumps(r) for r in [
        {"id": "c1", "verdict": "ok"},
        {"id": "c2", "verdict": "wrong"},
        {"id": "c3", "verdict": "fix", "fix": {"do": "enter", "module": "行事曆"}}]), encoding="utf-8")
    out = tmp_path / "o"
    tt.main([str(d), "--out", str(out), "--reviewed", str(rev)])
    m = _manifest(out)
    every = m["ids"]["train"] + m["ids"]["valid"] + m["ids"]["test"]
    assert {"c1", "c3"} <= set(m["ids"]["test"]) and "c2" not in every
    tests = [json.loads(x) for x in (out / "test.jsonl").read_text(encoding="utf-8").splitlines()]
    fixed = [json.loads(t["messages"][2]["content"]) for t in tests]
    assert {"think": "想打開", "do": "enter", "module": "行事曆"} in fixed
