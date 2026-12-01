"""從模擬 trace 挑評測候選題，給人審（對／錯／修改）。審完的結果交給 to_train.py --reviewed。

    python3 tools/simulate/review_pick.py <sim 輸出資料夾>... --n 200 --out items.json

挑法：只挑 to_train 會用的步；避開模擬器造成的假問題（頁面沒真的開視窗、看不到東西）；
每個人物輪流拿，同一種動作不超過四分之一，讓題目分散。
"""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

from to_train import _brief_action, load_steps, usable

SIM_ARTIFACT = re.compile(r"看不到|沒看到|沒有視窗|沒反應|沒有反應|沒出現|什麼都沒|打不開")


def candidates(steps: list[dict]) -> list[dict]:
    by_run: dict[str, list[dict]] = {}
    for r in steps:
        by_run.setdefault(f'{r.get("persona")}/{r.get("run")}', []).append(r)
    out = []
    for rs in by_run.values():
        rs.sort(key=lambda r: r["t"])
        history: list[str] = []
        for r in rs:
            if usable(r) is None and not SIM_ARTIFACT.search(r.get("think") or ""):
                out.append({"id": r["id"], "persona": r.get("persona"), "history": history[-8:],
                            "view": r["view"], "think": r["think"], "action": r["action"]})
            if "action" in r:
                history.append(f"[{r.get('screen')}] {_brief_action(r['action'])}")
    return out


def pick(cands: list[dict], n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    rng.shuffle(cands)
    if len(cands) <= n:  # 不夠挑：全部都給
        return cands
    by_p: dict[str, list[dict]] = {}
    for c in cands:
        by_p.setdefault(c["persona"], []).append(c)
    cap, per_do, chosen = max(1, n // 4), {}, []
    while len(chosen) < n and any(by_p.values()):
        for p in list(by_p):
            while by_p[p]:
                c = by_p[p].pop()
                do = c["action"].get("do")
                if per_do.get(do, 0) < cap:
                    per_do[do] = per_do.get(do, 0) + 1
                    chosen.append(c)
                    break
            if len(chosen) >= n:
                break
    return chosen


def suggest_items(dirs: list[Path], labels_path: Path | None) -> list[dict]:
    """建議題的候選：to_train 的 suggest 題（id 前面有 s:），拆成審題頁好畫的欄位。"""
    from to_train import build  # noqa: PLC0415

    labels = {}
    if labels_path:
        labels = {r["id"]: r["module"] for r in map(json.loads, filter(str.strip, labels_path.read_text(encoding="utf-8").splitlines()))}
    ex, _ = build([s for s in load_steps(dirs) if s["source"] == "synthetic"], labels, "suggest")
    out = []
    for e in ex:
        user, ans = e["messages"][1]["content"], json.loads(e["messages"][2]["content"])
        log_part, _, mods = user.partition("\n\n現在有的模組：")
        out.append({"id": e["id"], "task": "suggest", "persona": e["persona"],
                    "log": log_part.split("\n")[1:], "modules": mods.split("、"), **ans})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--task", choices=["next", "suggest"], default="next")
    ap.add_argument("--labels", type=Path, help="建議題：label_wishes.py 的輸出")
    a = ap.parse_args(argv)
    if a.task == "suggest":
        items = suggest_items(a.dirs, a.labels)
        random.Random(a.seed).shuffle(items)
        items = items[: a.n]
        for c in items:
            c["action"] = {"do": "suggest"}
    else:
        items = pick(candidates([s for s in load_steps(a.dirs) if s["source"] == "synthetic"]), a.n, a.seed)
    for i, it in enumerate(items, 1):
        it["n"] = i
    a.out.write_text("[\n" + ",\n".join(json.dumps(it, ensure_ascii=False, default=str) for it in items) + "\n]\n",
                     encoding="utf-8")
    counts: dict[str, int] = {}
    for it in items:
        counts[it["action"].get("do")] = counts.get(it["action"].get("do"), 0) + 1
    print(json.dumps({"items": len(items), "personas": len({i["persona"] for i in items}), "by_do": counts},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
