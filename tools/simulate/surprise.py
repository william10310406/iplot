"""意外：讓每個模組（神經元）偶爾提出一個沒人料到的下一步（設計稿「讓模組神經元變得不可預測」第 1 階段）。

只在模擬器裡用，不動核心、不動面板。真人那邊的面板在第 2 階段才接。

一個神經元＝一個「現在在哪個模組」。它記得從自己出去之後大家都按了什麼（一階轉移次數），
給建議時照這份次數排前 k 名；有 eps 的機率把最後一格換成「意外位」：一個照分數不會進前 k 名的模組。

三種模式（同一份程式，好做對照）：
- off：有建議那一排，但只給前 k 名、沒有意外。（真正跟以前一樣、連建議都沒有的是 sim.py 不給 --surprise，也就是 none。）
- on：意外位依這個神經元自己的分數抽（神經元的「想法」），溫度 T 讓分數變平或變尖。
- random：意外位在前 k 名以外隨便抽。用來對照：好的意外比亂抽多，才算神經元真的有想法。

每一次給建議都記下種子、溫度、eps、每一格的機率和名次，所以可以重播，也可以拿去做逆傾向加權。
意外被忽略，這個神經元的 eps 就往下調；被採用就調回去。每個 session 有意外的預算，用完就不再給。
"""

from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

HOME = None  # 剛打開、還沒按任何模組時的那個神經元
MODES = ("off", "on", "random")


class Surprise:
    floor, cool = 0.02, 0.8  # eps 最低降到多少；每忽略一次乘上多少

    def __init__(self, mode="on", k=3, eps=0.1, temperature=1.0, budget=10, seed=0, alpha=0.5):
        if mode not in MODES:
            raise ValueError(f"mode 要是 {MODES} 其中一個")
        if temperature <= 0 or alpha <= 0:
            raise ValueError("temperature 和 alpha 要是正數（溫度越小越接近只挑最常走的；alpha 是沒走過的也有一點機會）")
        self.mode, self.k, self.eps0, self.T, self.budget = mode, k, eps, temperature, budget
        self.seed, self.alpha = seed, alpha
        self.counts: dict[str | None, Counter] = defaultdict(Counter)
        self.eps: dict[str | None, float] = {}
        self.calls = 0

    # ── 神經元記得的東西 ──
    def observe(self, prev, nxt, weight=1.0) -> None:
        """從 prev 走到 nxt 一次。"""
        self.counts[prev][nxt] += weight

    def probs(self, cur, candidates) -> dict:
        """cur 這個神經元對每個候選的機率（加 alpha 平滑，沒走過的也有一點機會）。"""
        c = self.counts.get(cur, Counter())
        raw = {m: c.get(m, 0) + self.alpha for m in candidates}
        z = sum(raw.values()) or 1.0
        return {m: v / z for m, v in raw.items()}

    def _tempered(self, p: dict) -> dict:
        w = {m: v ** (1 / self.T) for m, v in p.items()}
        z = sum(w.values()) or 1.0
        return {m: v / z for m, v in w.items()}

    # ── 給建議 ──
    def suggest(self, cur, candidates) -> dict:
        """回一筆紀錄：slots 是要顯示的建議（每格 module、p、rank、surprise），其餘是重播要用的設定。"""
        candidates = list(dict.fromkeys(candidates))
        seed = self.seed * 1_000_003 + self.calls
        self.calls += 1
        rng = random.Random(seed)
        p = self.probs(cur, candidates)
        order = sorted(candidates, key=lambda m: (-p[m], m))  # 同分照名字，重播才一樣
        rank = {m: i + 1 for i, m in enumerate(order)}
        top = order[:self.k]
        eps = self.eps.setdefault(cur, self.eps0)
        rest = order[self.k:]
        pick = None
        if self.mode != "off" and rest and self.budget > 0 and rng.random() < eps:
            if self.mode == "on":
                q = self._tempered({m: p[m] for m in rest})
                pick = rng.choices(rest, weights=[q[m] for m in rest])[0]
            else:
                pick = rng.choice(rest)
            self.budget -= 1
        shown = top[:-1] + [pick] if pick else top  # 有 pick 表示候選多於 k 個，top 一定滿 k 格
        slots = [{"module": m, "p": round(p[m], 6), "rank": rank[m], "surprise": m == pick} for m in shown]
        return {"cur": cur, "mode": self.mode, "seed": seed, "eps": round(eps, 6), "T": self.T, "k": self.k,
                "n_candidates": len(candidates), "slots": slots}

    def feedback(self, record: dict, chosen) -> dict:
        """使用者下一步按了 chosen（沒按建議裡的就給 None）。回寫 chosen、accepted，並調整這個神經元的 eps。"""
        surprise = next((s for s in record["slots"] if s["surprise"]), None)
        accepted = surprise is not None and chosen == surprise["module"]
        if surprise is not None:
            cur = record["cur"]
            e = self.eps.get(cur, self.eps0)
            self.eps[cur] = min(self.eps0, e / self.cool) if accepted else max(self.floor, e * self.cool)
        return record | {"chosen": chosen, "accepted": accepted}


def read_jsonl(path: Path) -> tuple[list[dict], int]:
    """讀 JSON Lines：檔案不存在回空的；解析失敗的行（子程序被砍斷時的半行）略過。回 (資料, 略過幾行)。"""
    if not path.exists():
        return [], 0
    rows, bad = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            bad += 1
    return rows, bad


def load_prior(engine: Surprise, events: Path, weight=1.0) -> tuple[int, int]:
    """用別的批次的 events.jsonl（按下的順序）先教神經元大家通常怎麼走。回 (讀進來幾步, 略過幾行壞的)。

    照檔案裡的順序讀：events.jsonl 本來就是依寫入順序存的，同一個 run 的按下不會亂。"""
    rows, bad = read_jsonl(events)
    runs: dict[str, list] = defaultdict(list)
    for e in rows:
        if e.get("kind") == "press" and e.get("module"):
            runs[str(e.get("run"))].append(e["module"])
    n = 0
    for steps in runs.values():
        prev = HOME
        for m in steps:
            engine.observe(prev, m, weight)
            prev, n = m, n + 1
    return n, bad


def score(records: list[dict], presses: dict, again=1, window=10) -> dict:
    """好的意外＝意外、被採用、之後 window 次按下內同一個人又按了它至少 again 次（設計稿「怎麼量好的意外」）。

    records：feedback 回的紀錄，多帶 run 與 n_before（這次之前按過幾次）；presses：run → 依序按下的模組。"""
    shown = [r for r in records if any(s["surprise"] for s in r["slots"])]
    taken = [r for r in shown if r.get("accepted")]
    good, bits = 0, []
    for r in taken:
        start = r["n_before"] + 1  # 按下意外那一次的下一次開始算
        if presses.get(r["run"], [])[start:start + window].count(r["chosen"]) >= again:
            good += 1
        p = next(s["p"] for s in r["slots"] if s["surprise"])
        bits.append(-math.log2(max(p, 1e-12)))
    n = len(shown)
    return {"suggestions": len(records), "surprises": n, "accepted": len(taken), "good": good,
            "accept_rate": round(len(taken) / n, 4) if n else None,
            "good_rate": round(good / n, 4) if n else None,
            "bits": round(sum(bits) / len(bits), 3) if bits else None,
            "top_accept_rate": _top_rate(records)}


def _top_rate(records):
    """不是意外的那幾格被按的比例：意外開了之後這個不能掉（護欄）。"""
    if not records:
        return None
    hit = sum(1 for r in records if r.get("chosen") in {s["module"] for s in r["slots"] if not s["surprise"]})
    return round(hit / len(records), 4)


def main(argv=None):
    """python3 surprise.py <模擬輸出資料夾>...：每個資料夾讀 surprise.jsonl，照模式分組算分。"""
    import argparse  # noqa: PLC0415

    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--again", type=int, default=1)
    ap.add_argument("--window", type=int, default=10)
    args = ap.parse_args(argv)
    by_mode: dict[str, list] = defaultdict(list)
    presses: dict[str, list] = defaultdict(list)
    skipped = 0
    for d in args.dirs:
        rows, bad = read_jsonl(d / "surprise.jsonl")
        skipped += bad
        for r in rows:
            by_mode[r["mode"]].append(r)
            if r.get("pressed"):
                presses[r["run"]].append(r["pressed"])
    if skipped:
        print(f"略過 {skipped} 行讀不懂的紀錄（多半是被砍斷的最後一行）", file=sys.stderr)
    out = {mode: score(recs, presses, args.again, args.window) for mode, recs in by_mode.items()}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return out


if __name__ == "__main__":
    main()
