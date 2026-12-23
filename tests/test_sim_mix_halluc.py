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
