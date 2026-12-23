"""幻覺比例實驗：六組總題數一樣、比例照設定、同一段不拆開、valid/test 不動。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import mix_halluc  # noqa: E402
import to_train  # noqa: E402


def _runs(tmp_path):
    rows = []
    for k in range(10):
        bad = k % 2 == 0  # 一半的段有鬼打牆
        for i in range(5):
            mod = "A" if bad else f"M{i}"
            rows.append({"t": f"2026-12-23T00:{k:02d}:{i:02d}", "id": f"r{k}s{i}", "persona": f"p{k}", "run": f"r{k}",
                         "view": {"kind": "panel", "logs": []}, "think": f"想{k}-{i}", "action": {"do": "press", "module": mod}})
    d = tmp_path / "trace"
    d.mkdir()
    (d / "trace.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return d


def test_six_groups_same_size_with_the_asked_ratio(tmp_path):
    d = _runs(tmp_path)
    to_train.main([str(d), "--out", str(tmp_path / "src"), "--bootstrap", "--valid-frac", "0.0", "--task", "next"])
    mix_halluc.main([str(tmp_path / "src"), str(d), "--out", str(tmp_path / "out"), "--n", "6"])
    for ratio in mix_halluc.RATIOS:
        m = json.loads((tmp_path / f"out/h{ratio:03d}/mix.json").read_text(encoding="utf-8"))
        rows = (tmp_path / f"out/h{ratio:03d}/train.jsonl").read_text(encoding="utf-8").splitlines()
        assert m["n"] == len(rows) == 6 and m["halluc"] == round(6 * ratio / 100)
        assert set(m["runs_halluc"]) <= {f"p{k}/r{k}" for k in range(0, 10, 2)}
        assert set(m["runs_clean"]) <= {f"p{k}/r{k}" for k in range(1, 10, 2)}


def test_runs_only_the_environment_broke_go_to_neither_group():
    """工作坊沒設來源、人照著那句話一直按：不算模型的幻覺，也不算乾淨，兩組都不放。"""
    say = "尚未設定工作坊的來源"
    env = [{"t": f"t{i}", "id": f"e{i}", "view": {"kind": "panel", "logs": [say] * i},
            "action": {"do": "press", "module": "工作坊"}} for i in range(3)]
    model = [{"t": f"t{i}", "id": f"m{i}", "view": {"kind": "panel", "logs": []},
              "action": {"do": "press", "module": "A"}} for i in range(3)]
    clean = [{"t": f"t{i}", "id": f"c{i}", "view": {"kind": "panel", "logs": []},
              "action": {"do": "press", "module": f"M{i}"}} for i in range(3)]
    assert mix_halluc.run_kinds({"env": env, "model": model, "clean": clean}) == {
        "env": "env", "model": "halluc", "clean": "clean"}


def test_default_n_ignores_the_environment_pool(tmp_path, capsys):
    """不給 --n 時取兩組都夠的最大值；只有環境造成的那一池兩組都不放，不能拿來取最小值。"""
    d = _runs(tmp_path)
    to_train.main([str(d), "--out", str(tmp_path / "src"), "--bootstrap", "--valid-frac", "0.0", "--task", "next"])
    capsys.readouterr()
    mix_halluc.main([str(tmp_path / "src"), str(d), "--out", str(tmp_path / "out")])
    head = json.loads(capsys.readouterr().out.splitlines()[0])
    assert head["n"] == min(head["clean_items"], head["halluc_items"]) > 0
