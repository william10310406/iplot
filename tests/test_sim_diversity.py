"""tools/simulate/diversity.py：多樣和猜對的量法。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import diversity  # noqa: E402

GOLD = [{"do": "press", "module": "車車"}, {"do": "quit"}]


def test_first_any_and_distinct():
    outs = [['{"do": "press", "module": "整理"}', '{"do": "press", "module": "車車"}', "亂回"],
            ['{"do": "quit"}', '{"do": "quit"}', '{"do": "back"}']]
    r = diversity.measure(GOLD, outs)
    assert r == {"n": 2, "first_acc": 0.5, "any_acc": 1.0, "distinct": 2.0, "json_valid": round(5 / 6, 3)}
