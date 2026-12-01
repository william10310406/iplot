"""看一次模擬的成本與資料品質：python3 tools/simulate/analyze.py OUT [--price-in 0.10 --price-out 0.50]

成本用 summary.json 裡每個人物的 token 數算（價格是每百萬 token 的美元，預設 claude-haiku-5-5）。
品質看幾件「像不像人」的事：每次 session 多長、用到幾種模組、出錯比例、連續重複同一個動作的比例、
多少人物自己決定結束（而不是步數用完）、think 有沒有重複的套話。
"""

import argparse
import collections
import json
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--price-in", type=float, default=0.10)
    ap.add_argument("--price-out", type=float, default=0.50)
    a = ap.parse_args()
    summary = json.loads((a.out / "summary.json").read_text(encoding="utf-8"))
    events = [json.loads(x) for x in (a.out / "events.jsonl").open(encoding="utf-8")]
    trace = [json.loads(x) for x in (a.out / "trace.jsonl").open(encoding="utf-8")]

    tok = collections.Counter()
    for s in summary:
        for k, v in (s.get("usage") or {}).items():
            if isinstance(v, int):
                tok[k] += v
    cost = ((tok["input"] + tok["cache_write"] * 1.25 + tok["cache_read"] * 0.1) * a.price_in
            + tok["output"] * a.price_out) / 1e6
    steps = [t for t in trace if "action" in t]
    by_persona = collections.defaultdict(list)
    for t in steps:
        by_persona[t["persona"]].append(t)
    repeats = sum(1 for xs in by_persona.values() for x, y in zip(xs, xs[1:], strict=False)
                  if x["action"] == y["action"])
    quits = sum(1 for xs in by_persona.values() if xs and xs[-1]["action"].get("do") == "quit")
    thinks = collections.Counter(t.get("think") for t in steps)
    mods = collections.Counter(e["module"] for e in events if e["kind"] in ("press", "page"))
    report = {
        "人物數": len(summary),
        "壞掉的 session": [s.get("persona", "?") for s in summary if s.get("status") != "done"],
        "決定步數": len(steps), "事件數": len(events),
        "token": dict(tok), "估計花費_美元": round(cost, 4),
        "每步花費_美元": round(cost / max(len(steps), 1), 6),
        "事件出錯比例": round(sum(not e["ok"] and e.get("error") != "SessionOver" for e in events) / max(len(events), 1), 3),  # SessionOver＝人物在頁面裡離開，不算錯
        "連續重複同一動作比例": round(repeats / max(len(steps), 1), 3),
        "自己決定結束的人物比例": round(quits / max(len(by_persona), 1), 3),
        "think 重複最多的五句": thinks.most_common(5),
        "按最多的模組": mods.most_common(12),
        "動作種類": collections.Counter(str(t["action"].get("do")) for t in steps).most_common(),
        "被擋下的對外動作": sum(1 for t in trace if t.get("screen") in ("blocked", "browser")),
    }
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
