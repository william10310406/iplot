"""tools/simulate/loop.py：比冠軍好才換、連續沒進步就停、看到 STOP 檔就停、爛批次不進訓練。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import loop  # noqa: E402


def _cfg(tmp_path, **kw):
    cfg = {"root": str(tmp_path), "repo": ".", "python": "python3", "frozen_test": "t.jsonl", "data_dirs": [],
           "base_model": "m", "max_train": 10, "min_gain": 0.01, "patience": 2, "max_cycles": 5, **kw}
    p = tmp_path / "loop.json"
    p.write_text(json.dumps(cfg))
    return p


def _fake(monkeypatch, accs):
    it = iter(accs)
    monkeypatch.setattr(loop, "build", lambda cfg, root, cyc: {"train": 1})
    monkeypatch.setattr(loop, "train_and_score",
                        lambda cfg, root, cyc: {"next": {"model": {"do_and_target_acc": next(it)}}})
    n = iter(range(100))
    monkeypatch.setattr(loop, "datetime", type("D", (), {"now": staticmethod(
        lambda: __import__("datetime").datetime(2026, 12, 1, 0, next(n) % 60))}))


def _status(tmp_path):
    return [json.loads(x) for x in (tmp_path / "status.jsonl").read_text().splitlines()]


def test_promotes_only_on_real_gain_and_stops_after_patience(tmp_path, monkeypatch):
    _fake(monkeypatch, [0.14, 0.145, 0.20, 0.205, 0.19])
    with pytest.raises(SystemExit):
        loop.main([str(_cfg(tmp_path))])
    s = _status(tmp_path)
    assert [r["promoted"] for r in s] == [True, False, True, False, False]
    assert json.loads((tmp_path / "champion.json").read_text())["acc"] == 0.20
    assert (tmp_path / "STOPPED.txt").exists()


def test_stop_file_stops_before_a_cycle(tmp_path, monkeypatch):
    _fake(monkeypatch, [0.5])
    (tmp_path / "STOP").write_text("")
    loop.main([str(_cfg(tmp_path))])
    assert not (tmp_path / "status.jsonl").exists()


def test_a_batch_of_mostly_fallback_actions_is_rejected(tmp_path):
    out = tmp_path / "sim"
    out.mkdir()
    rows = [{"action": {"do": "quit", "fallback": True}}] * 3 + [{"action": {"do": "press"}}]
    (out / "trace.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    assert loop.usable_share(out) == 0.25
