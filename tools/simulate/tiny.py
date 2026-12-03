"""最小的「神經元」：不用語言模型，只靠次數表猜下一步，看能做到幾分。

    python3 tools/simulate/tiny.py <訓練資料夾> <sim 資料夾>... [--beta 5]

每一步記成（畫面種類, 上一步動作）→ 這一步動作，動作 = (do, 目標)。三層由細到粗退回：
1. 這個人自己的表（同一個人物在訓練 run 裡的次數）——像每個神經元自己長出來的習慣
2. 大家共用的表（所有人物）——共同模型當起點
3. 只看畫面種類
個人的表用 beta 當「先相信共同表幾步」：p = (個人次數 + beta × 共同機率) / (個人總數 + beta)。
猜的時候只考慮畫面上真的按得到的東西（面板上的模組、頁面上的功能），不在畫面上的不猜。
評分用同一份 test.jsonl 和 eval.py 的 score，分數可以直接跟語言模型比。表的大小也印出來。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from eval import answers, baseline, score, target
from to_train import load_steps, usable


def key(a: dict) -> tuple:
    return (a.get("do"), target(a))


def on_screen(view: dict) -> set | None:
    """畫面上按得到的目標；None 表示不限制。"""
    if view.get("kind") == "panel":
        return {m.get("name") for m in view.get("modules") or []}
    if view.get("kind") == "page":
        return {str(x).split("(")[0] for x in view.get("methods") or []}
    return None


def sequences(steps: list[dict]) -> dict[str, dict]:
    """每一步的（人物, 畫面種類, 上一步動作, 這一步動作, 畫面）。"""
    by_run: dict[str, list[dict]] = defaultdict(list)
    for r in steps:
        by_run[f"{r.get('persona')}/{r.get('run')}"].append(r)
    out = {}
    for run, rs in by_run.items():
        rs.sort(key=lambda r: r["t"])  # t 是 ISO 時間字串，字串順序就是時間順序
        prev = ("start", None)
        for r in rs:
            if usable(r):  # usable 回傳的是「不能用的原因」，有原因就跳過
                continue
            view = r["view"] if isinstance(r["view"], dict) else {}
            out[r["id"]] = {"persona": r.get("persona"), "run": run, "kind": view.get("kind"), "prev": prev,
                            "act": key(r["action"]), "view": view}
            prev = key(r["action"])
    return out


def as_answer(act: tuple) -> dict:
    """(do, 目標) 轉成答案的形狀；目標一律放 module，eval.target 都認得。"""
    do, tgt = act
    return {"do": do, "module": tgt} if tgt is not None else {"do": do}


class Tables:
    def __init__(self, rows: list[dict], beta: float):
        if beta <= 0:
            raise ValueError("beta 要大於 0（是「先相信共同表幾步」，0 會讓沒見過的情況除以零）。")
        self.beta = beta
        self.g2: dict[tuple, Counter] = defaultdict(Counter)
        self.g1: dict[str, Counter] = defaultdict(Counter)
        self.p2: dict[tuple, Counter] = defaultdict(Counter)
        for x in rows:
            self.g2[(x["kind"], x["prev"])][x["act"]] += 1
            self.g1[x["kind"]][x["act"]] += 1
            self.p2[(x["persona"], x["kind"], x["prev"])][x["act"]] += 1

    def size(self) -> int:
        return sum(len(c) for t in (self.g2, self.g1, self.p2) for c in t.values())

    def shared(self, kind, prev) -> dict:
        c2, c1 = self.g2.get((kind, prev), Counter()), self.g1.get(kind, Counter())
        n2, n1 = sum(c2.values()), sum(c1.values()) or 1
        return {a: (c2[a] + self.beta * c1[a] / n1) / (n2 + self.beta) for a in set(c2) | set(c1)}

    def guess(self, x: dict, personal: bool) -> dict | None:
        p = self.shared(x["kind"], x["prev"])
        if personal:
            c = self.p2.get((x["persona"], x["kind"], x["prev"]), Counter())
            n = sum(c.values())
            p = {a: (c[a] + self.beta * p.get(a, 0)) / (n + self.beta) for a in set(p) | set(c)}
        allowed = on_screen(x["view"])
        cands = [(v, a) for a, v in p.items() if allowed is None or a[1] is None or a[1] in allowed]
        if not cands:
            return None
        # 同分時照文字排序挑，None 當空字串，免得 None 和字串比較出錯
        (_, act) = max(cands, key=lambda c: (c[0], str(c[1][0] or ""), str(c[1][1] or "")))
        return as_answer(act)


def split_runs(runs: list[str], frac: float, seed: int) -> tuple[set, set]:
    """把 run 隨機分成（建表用, 留下來考的）兩組，不重疊。"""
    import random  # noqa: PLC0415

    pick = set(random.Random(seed).sample(runs, round(len(runs) * frac)))
    return pick, set(runs) - pick


def repeat(train: list[dict], test: list[tuple[dict, dict]], times: int, frac: float, beta: float) -> dict:
    """重複 times 次：每次用不同的亂數把訓練的 run 切成 frac／1-frac，用前一份建表，
    考留下來的那份（同一個 run 不會兩邊都有）和固定的考卷，回報平均與標準差。"""
    import statistics  # noqa: PLC0415

    runs = sorted({x["run"] for x in train})
    res: dict[str, list[float]] = defaultdict(list)
    for seed in range(times):
        pick, _ = split_runs(runs, frac, seed)
        fit = [x for x in train if x["run"] in pick]
        held = [x for x in train if x["run"] not in pick]
        tab = Tables(fit, beta)
        for name, rows in (("held", [(x, as_answer(x["act"])) for x in held]), ("test", test)):
            gold = [g for _, g in rows]
            for mode, personal in (("shared", False), ("personal", True)):
                sc = score(gold, [tab.guess(x, personal) for x, _ in rows])
                res[f"{name}_{mode}"].append(sc["do_and_target_acc"])
    return {"times": times, "frac": frac, "runs": len(runs),
            **{k: {"mean": round(statistics.mean(v), 4), "sd": round(statistics.pstdev(v), 4),
                   "min": min(v), "max": max(v)} for k, v in res.items()}}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path, help="to_train.py 的輸出資料夾（要有 manifest.json 的 ids）")
    ap.add_argument("dirs", nargs="+", type=Path, help="產生這份資料用的 sim 資料夾")
    ap.add_argument("--beta", type=float, default=5.0)
    ap.add_argument("--repeat", type=int, default=0, help="重複幾次隨機的 80/20 切分（照 run 切）；0 表示不做")
    ap.add_argument("--frac", type=float, default=0.8)
    a = ap.parse_args(argv)
    if a.beta <= 0:
        ap.error("--beta 要大於 0（是「先相信共同表幾步」，0 會讓沒見過的情況除以零）。")
    if not 0 < a.frac < 1:
        ap.error("--frac 要在 0 和 1 之間（例如 0.8）。")
    ids = json.loads((a.data / "manifest.json").read_text(encoding="utf-8"))["ids"]
    seq = sequences(load_steps(a.dirs))
    train = [seq[i] for i in ids["train"] if i in seq]
    tab = Tables(train, a.beta)
    gold_all = answers(a.data / "test.jsonl")
    rows = [(i, g) for i, g in zip(ids["test"], gold_all, strict=True) if not i.startswith("s:") and i in seq]
    gold = [g for _, g in rows]
    if a.repeat:
        test = [(seq[i], g) for i, g in rows]
        print(json.dumps(repeat(train, test, a.repeat, a.frac, a.beta), ensure_ascii=False, indent=1))
        return
    train_next = [x for x in answers(a.data / "train.jsonl") if "need" not in x]
    report = {"n": len(gold), "missing": sum(not i.startswith("s:") and i not in seq for i in ids["test"]),
              "table_entries": tab.size(), "beta": a.beta,
              "baseline": score(gold, baseline(train_next, len(gold))),
              "shared": score(gold, [tab.guess(seq[i], False) for i, _ in rows]),
              "personal": score(gold, [tab.guess(seq[i], True) for i, _ in rows])}
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
