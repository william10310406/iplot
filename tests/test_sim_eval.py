"""tools/simulate/eval.py：存下來的答案要能重算；考卷資料夾沒有 train.jsonl 也不能在最後一步才失敗。"""

import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
spec = importlib.util.spec_from_file_location("sim_eval", Path(__file__).parents[1] / "tools/simulate/eval.py")
sim_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sim_eval)

ANS = [{"do": "press", "module": "行事曆"}, {"do": "press", "module": "車車"}]


def _exam(folder: Path, train: bool) -> Path:
    folder.mkdir()
    rows = [{"messages": [{"role": "user", "content": "?"}, {"role": "assistant", "content": json.dumps(a, ensure_ascii=False)}]}
            for a in ANS]
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    (folder / "test.jsonl").write_text(text, encoding="utf-8")
    if train:
        (folder / "train.jsonl").write_text(text, encoding="utf-8")
    return folder


def _saved(path: Path) -> Path:
    """跟 --save-pred 存的格式一樣：一行一個 JSON 字串。"""
    raw = [json.dumps(a, ensure_ascii=False) for a in ANS]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in raw), encoding="utf-8")
    return path


def _run(capsys, argv):
    sim_eval.main(argv)
    return json.loads(capsys.readouterr().out)


def test_saved_pred_can_be_scored_again(tmp_path, capsys):
    exam = _exam(tmp_path / "exam", train=True)
    rep = _run(capsys, [str(exam), "--pred", str(_saved(tmp_path / "pred.jsonl"))])
    assert rep["next"]["model"]["do_and_target_acc"] == 1.0


def test_plain_json_pred_lines_still_work(tmp_path, capsys):
    exam = _exam(tmp_path / "exam", train=True)
    p = tmp_path / "pred.jsonl"
    p.write_text("".join(json.dumps(a, ensure_ascii=False) + "\n" for a in ANS), encoding="utf-8")
    rep = _run(capsys, [str(exam), "--pred", str(p)])
    assert rep["next"]["model"]["do_and_target_acc"] == 1.0


def test_exam_without_train_jsonl_still_scores_the_model(tmp_path, capsys):
    exam = _exam(tmp_path / "exam", train=False)
    rep = _run(capsys, [str(exam), "--pred", str(_saved(tmp_path / "pred.jsonl"))])
    assert rep["next"]["model"]["do_and_target_acc"] == 1.0
    assert "baseline" not in rep["next"]
