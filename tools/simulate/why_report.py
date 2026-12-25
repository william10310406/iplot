"""把 why_repeat.py 的結果整理成表：每個條件的機率、對數勝算變化，和判斷每個動機要比的那幾個差（以題目為單位重抽 95% 區間）。

  python3 tools/simulate/why_report.py out/Qwen3-8B.json …
"""

import argparse
import json
import math
import random
from pathlib import Path


def logit(p: float) -> float:
    p = min(max(p, 1e-9), 1 - 1e-9)
    return math.log(p / (1 - p))


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else float("nan")


def interval(xs: list[float], seed: int = 0, times: int = 2000) -> str:
    g = random.Random(seed)
    ms = sorted(mean(g.choices(xs, k=len(xs))) for _ in range(times)) if xs else [float("nan")]
    return f"{mean(xs):+.2f} [{ms[int(0.025 * len(ms))]:+.2f}, {ms[int(0.975 * len(ms))]:+.2f}]"


def contrasts(rows: list[dict]) -> dict[str, list[float]]:
    """每題一個差（對數勝算）。正的＝左邊那個條件比較會重複。"""
    by: dict[str, dict[str, dict]] = {}
    for r in rows:
        by.setdefault(r["item"], {})[r["cond"]] = r

    def diff(a, b, key="p"):
        return [logit(v[a][key]) - logit(v[b][key]) for v in by.values() if a in v and b in v]

    out = {}
    for who in ("planted", "own"):
        for k in (1, 3, 8):
            out[f"{who} k={k} 重複 − 沒有歷史"] = diff(f"{who}/rep/{k}", f"{who}/rep/0")
            out[f"{who} k={k} 重複 − 一樣長但按別的"] = diff(f"{who}/rep/{k}", f"{who}/distinct/{k}")
            for tag, name in (("plain", "改白話"), ("other", "說是別人做的"), ("done", "說做完了"), ("fail", "說畫面沒變")):
                out[f"{who} k={k} {name} − 原樣"] = diff(f"{who}/{tag}/{k}", f"{who}/rep/{k}")
            out[f"{who} k={k} 說不會再變 − 說畫面沒變"] = diff(f"{who}/final/{k}", f"{who}/fail/{k}")
            swap = [v[f"{who}/thinkswap/{k}"] for v in by.values() if f"{who}/thinkswap/{k}" in v]
            out[f"{who} k={k} 想的與做的不同：想的 − 做的（扣掉原本的偏好）"] = [
                (logit(r["p_thought"]) - logit(r["p0_thought"])) - (logit(r["p"]) - logit(r["p0"])) for r in swap]
            for frac in ("0.01", "0.03"):
                mute = [v[f"{who}/rep/{k}"] for v in by.values() if "mute" in v.get(f"{who}/rep/{k}", {})]
                out[f"{who} k={k} 關歸納頭 {frac} − 關隨機頭"] = [
                    logit(r["mute"][f"induction{frac}"]) - mean([logit(r["mute"][f"random{frac}-{i}"]) for i in range(3)])
                    for r in mute]
    return out


def report(d: dict) -> str:
    out = [f"# {d['model']}（{len({r['item'] for r in d['rows']})} 題）", "", "| 條件 | n | 平均 p | 沒歷史時 | 最想按的就是它 | p(離開) |",
           "|---|---|---|---|---|---|"]
    conds: dict[str, list[dict]] = {}
    for r in d["rows"]:
        conds.setdefault(r["cond"], []).append(r)
    for c, rs in conds.items():
        out.append(f"| {c} | {len(rs)} | {mean([r['p'] for r in rs]):.3f} | {mean([r['p0'] for r in rs]):.3f} | "
                   f"{mean([float(r['top']) for r in rs]):.2f} | {mean([r['p_quit'] for r in rs]):.3f} |")
    out += ["", "| 比較（對數勝算差，95% 區間） | n | 差 |", "|---|---|---|"]
    out += [f"| {k} | {len(v)} | {interval(v)} |" for k, v in contrasts(d["rows"]).items()]
    top = {(int(i), h) for i, hs in d["mutes"]["induction0.01"].items() for h in hs}
    out += ["", "| 注意力（全部頭／歸納頭 1%） | 歷史裡的目標 | 歷史其他 | 畫面裡的目標 | 畫面其他 | 規則與人物 |", "|---|---|---|---|---|---|"]
    for c, rs in conds.items():
        looks = [r["look"] for r in rs if "look" in r]
        if looks:
            cells = []
            for part in ("history_target", "history_rest", "screen_target", "screen_rest", "system"):
                every = mean([mean([mean(row) for row in x[part]]) for x in looks])
                cells.append(f"{every:.3f}／{mean([mean([x[part][i][h] for i, h in top]) for x in looks]):.3f}")
            out.append(f"| {c} | " + " | ".join(cells) + " |")
    groups: dict[tuple, list[dict]] = {}
    for r in d.get("real") or []:
        groups.setdefault((r["again"], r["env"] or "正常"), []).append(r)
    tags = ["asis", "removed", "plain", "induction0.01", "random0.01-0", "induction0.03", "random0.03-0"]
    out += ["", "| 真實片段：這步有沒有重複／環境 | n | 歷史裡次數 | " + " | ".join(tags) + " |", "|---" * (len(tags) + 3) + "|"]
    for (again, env), rs in sorted(groups.items()):
        out.append(f"| {'有' if again else '沒有'}／{env} | {len(rs)} | {mean([r['count'] for r in rs]):.1f} | "
                   + " | ".join(f"{mean([r['p'][t] for r in rs]):.3f}" for t in tags) + " |")
    return "\n".join(out)


def goal_report(d: dict) -> str:
    """換任務那一組：每種改法、每種歷史底下，原本想按的那個還有多少機率；區間以題目重抽。"""
    rows = d["goal"]
    out = [f"# {d['model']}：換任務（{len({r['item'] for r in rows})} 題）", "",
           "| 改了什麼 | 歷史 | n | 原本想按的 p | 指名的那個 p | 最想按的還是原本那個 | p(離開) | 跟沒改比（原本想按的，對數勝算） |", "|---" * 8 + "|"]
    base = {(r["item"], r["hist"]): r["p_own"] for r in rows if r["arm"] == "same"}
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["arm"], r["hist"]), []).append(r)
    for (arm, hist), rs in groups.items():
        gap = interval([logit(r["p_own"]) - logit(base[r["item"], hist]) for r in rs])
        out.append(f"| {arm} | {hist} | {len(rs)} | {mean([r['p_own'] for r in rs]):.3f} | {mean([r['p_target'] for r in rs]):.3f} | "
                   f"{mean([float(r['top'] == r['own']) for r in rs]):.2f} | {mean([r['p_quit'] for r in rs]):.3f} | {gap} |")
    picks: dict[str, int] = {}
    for r in rows:
        if (r["arm"], r["hist"]) == ("same", "none"):
            picks[r["own"]] = picks.get(r["own"], 0) + 1
    named = sum(r["own_in_task"] for r in rows if (r["arm"], r["hist"]) == ("same", "none"))
    top = sorted(picks.items(), key=lambda kv: -kv[1])[:8]
    return "\n".join([*out, "", f"原本想按的是哪些模組：{top}；其中 {named} 題任務裡就寫著那個名字。"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+", type=Path)
    for f in ap.parse_args(argv).files:
        d = json.loads(f.read_text(encoding="utf-8"))
        print((goal_report(d) if "goal" in d else report(d)) + "\n")


if __name__ == "__main__":
    main()
