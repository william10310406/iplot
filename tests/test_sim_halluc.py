"""幻覺量化：三種幻覺各算一次、後果分走回來／放棄／卡住、嚴重度按後果加權。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import halluc  # noqa: E402


def _step(i, do, view=None, **kw):
    return {"t": f"2026-12-23T00:00:{i:02d}", "id": f"s{i}", "persona": "p", "run": "r",
            "view": view or {"kind": "panel", "logs": []}, "action": {"do": do, **kw}}


def test_kinds_consequences_and_severity(tmp_path):
    bad = {"kind": "panel", "logs": ["（沒有這個動作：fly）"]}
    rows = [_step(0, "press", module="A"), _step(1, "fly", view={"kind": "panel", "logs": [], "x": 1}),
            _step(2, "press", module="B", view=bad),  # fly 之後走回來了
            _step(3, "press", module="B", view=bad),  # 鬼打牆
            _step(4, "quit", view=bad),  # 鬼打牆之後放棄
            ]
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    m = halluc.measure([tmp_path])
    assert m["steps"] == 5 and m["halluc_steps"] == 2 and m["rate"] == 0.4
    assert m["by_kind"]["invalid"]["recovered"] == 1 and m["by_kind"]["repeat"]["gave_up"] == 1
    assert m["severity"] == round((1 + 2) / 5, 4)
    assert m["runs_with_any"] == 1 and m["per_run_rate"]["max"] == 0.4
