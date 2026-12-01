"""tools/simulate/to_train.py：合成比例上限、評測集隔離、冷啟動要明著同意。"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))  # to_train 會 import 同資料夾的 suggest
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


def test_suggest_from_create_and_wish(tmp_path):
    rows = [
        {"t": "2026-12-01T00:00:01", "id": "w0", "run": "r", "persona": "p", "screen": "panel",
         "view": {"kind": "panel", "modules": [{"name": "整理"}]}, "think": "看看整理", "action": {"do": "press", "module": "整理"}},
        {"t": "2026-12-01T00:00:02", "id": "w1", "run": "r", "persona": "p", "screen": "panel",
         "view": {"kind": "panel", "modules": [{"name": "整理"}]}, "think": "找不到", "wish": "想幫模組改名",
         "action": {"do": "quit"}},
        {"t": "2026-12-01T00:00:03", "id": "w2", "run": "r", "persona": "p", "screen": "panel",
         "view": {"kind": "panel", "modules": [{"name": "整理"}]}, "think": "自己做一個記帳",
         "action": {"do": "create", "name": "記帳", "code": 'NEEDS = ("page.top",)\ndef run(app):\n    app.call("os.open")\n'}},
    ]
    d = tmp_path / "sim"
    d.mkdir()
    (d / "trace.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    labels = {"w1": {"name": "改名", "purpose": "幫模組改名字", "needs": [], "provides": {}}}
    ex, _ = tt.build(tt.load_steps([d]), labels, "suggest")
    got = {e["id"]: json.loads(e["messages"][2]["content"]) for e in ex}
    assert got["s:w1"] == {"need": "想幫模組改名", "module": labels["w1"]}
    assert got["s:w2"]["module"]["needs"] == ["page.top", "os.open"]
    assert all("找不到" not in e["messages"][1]["content"] for e in ex)  # 學生看不到心裡話
    ex2, dropped = tt.build(tt.load_steps([d]), {}, "suggest")
    assert [e["id"] for e in ex2] == ["s:w2"] and dropped["有 wish 但還沒標建議"] == 1


def test_unguessable_reviewed_goes_to_train_not_test(tmp_path):
    d = _trace(tmp_path, [("a", 4, "real"), ("c", 10, None), ("d", 10, None)])
    rev = tmp_path / "rev.jsonl"
    rev.write_text("\n".join(json.dumps(r) for r in [
        {"id": "c1", "verdict": "ok", "guessable": "yes"},
        {"id": "c2", "verdict": "ok", "guessable": "no"}]), encoding="utf-8")
    out = tmp_path / "o"
    tt.main([str(d), "--out", str(out), "--reviewed", str(rev)])
    m = _manifest(out)
    assert "c1" in m["ids"]["test"] and "c2" not in m["ids"]["test"]
    assert "c2" in m["ids"]["train"] + m["ids"]["valid"]
