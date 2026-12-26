"""把軌跡裡的「幻覺」量化：多常發生、哪一種、發生之後走不走得回來。

William 2026-12-23：網路上只說模型幻覺嚴重，沒說為什麼、多嚴重，他想把嚴重程度量化。
這裡量資料端（模擬人物，也就是產資料的模型）；模型端（練出來的模型在評測上猜出畫面沒有的動作）另外算。

三種幻覺（判斷跟 repair.py 同一套）：
  invalid  做了畫面上沒有的動作（下一步記著 prev_result，舊資料比對「沒有這個動作」後面的動作原文）
  repeat   上一步做完畫面沒變（訊息以外都一樣、也沒有新訊息），又做一模一樣的動作（鬼打牆）
  empty    改程式或新增模組卻送空的程式碼
一段＝一個 sim_run（按「重新啟動」不會切成兩段）。
誰造成的（by_cause）：env＝iPLoT 每次都回同一句話、人照著一直按（環境沒設好）；model＝模型自己的。
幻覺比例實驗只把 model 的算幻覺，不然量到的是模擬器的毛病。
每次幻覺之後看接下來 WINDOW 步：
  recovered  做了一個不是幻覺、也不是離開的動作（走回來了）
  gave_up    離開（quit）
  stuck      接下來還是幻覺，或段落就這樣結束（撞到步數上限）
嚴重度 = 幻覺步數／總步數，再按後果加權：recovered 1、gave_up 2、stuck 3（數字越大越糟）。

  python3 tools/simulate/halluc.py 資料夾… [--out halluc.json]
"""

import argparse
import json
from pathlib import Path

import repair

WINDOW = 3
WEIGHT = {"recovered": 1, "gave_up": 2, "stuck": 3}
KINDS = ("invalid", "repeat", "empty")


def label_steps(rows: list[dict]) -> list[str | None]:
    """一段（照時間排好）裡每個動作步是哪一種幻覺；不是幻覺回 None。只回動作步。判斷在 repair.classify。"""
    return repair.classify(rows)


def consequence(labels: list[str | None], dos: list[str], i: int) -> str:
    for j in range(i + 1, min(len(labels), i + 1 + WINDOW)):
        if labels[j] is None:
            return "gave_up" if dos[j] == "quit" else "recovered"
    return "stuck"


def repeat_context(runs: dict[str, list[dict]]) -> dict:
    """鬼打牆在哪裡發生：上一步做完畫面沒變的比例、畫面沒變時再做一次一模一樣的比例，按畫面種類與動作分。"""
    pairs = nochange = rep = 0
    by_kind: dict[str, list[int]] = {}
    by_do: dict[str, list[int]] = {}
    for rs in runs.values():
        acts = [r for r in sorted(rs, key=lambda r: r.get("t", "")) if isinstance(r.get("action"), dict)]
        for prev, cur in zip(acts, acts[1:], strict=False):
            pairs += 1
            if not repair._unchanged(prev, cur):
                continue
            nochange += 1
            same = repair._move(prev["action"]) == repair._move(cur["action"])
            rep += same
            for table, key in ((by_kind, str((prev.get("view") or {}).get("kind"))), (by_do, str(prev["action"].get("do")))):
                c = table.setdefault(key, [0, 0])
                c[0] += 1
                c[1] += same

    def top(t):
        return {k: {"no_change": v[0], "repeated": v[1], "p": round(v[1] / v[0], 3)}
                for k, v in sorted(t.items(), key=lambda kv: -kv[1][1])[:8]}

    return {"pairs": pairs, "no_change": nochange, "p_no_change": round(nochange / pairs, 3) if pairs else 0.0,
            "p_repeat_given_no_change": round(rep / nochange, 3) if nochange else 0.0,
            "by_screen": top(by_kind), "by_action": top(by_do)}


def soft_counts(runs: dict[str, list[dict]]) -> dict[str, int]:
    out = dict.fromkeys(repair.NOT_HALLUC, 0)
    for rs in runs.values():
        acts = [r for r in rs if isinstance(r.get("action"), dict)]
        for n, r in enumerate(acts):
            if k := repair.soft_kind(r, acts[n + 1] if n + 1 < len(acts) else None):
                out[k] += 1
    return out


def measure(dirs: list[Path]) -> dict:
    runs: dict[str, list[dict]] = {}
    for d in dirs:
        for line in (d / "trace.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                runs.setdefault(repair.run_key(r), []).append(r)
    steps, events = 0, {k: {c: 0 for c in WEIGHT} for k in KINDS}
    per_run, weighted, adjacent = [], 0, 0
    cause = {"env": {"steps": 0, "weighted": 0}, "model": {"steps": 0, "weighted": 0}}
    for rs in runs.values():
        rs.sort(key=lambda r: r.get("t", ""))
        pairs = repair.label(rs)
        labels = [k for k, _ in pairs]
        moves = [repair._move(r["action"]) for r in rs if isinstance(r.get("action"), dict)]
        adjacent += sum(x == y for x, y in zip(moves, moves[1:], strict=False))
        dos = [r["action"].get("do") for r in rs if isinstance(r.get("action"), dict)]
        steps += len(labels)
        bad = 0
        for i, (k, who) in enumerate(pairs):
            if k is None:
                continue
            c = consequence(labels, dos, i)
            events[k][c] += 1
            weighted += WEIGHT[c]
            cause[who]["steps"] += 1
            cause[who]["weighted"] += WEIGHT[c]
            bad += 1
        if labels:
            per_run.append(bad / len(labels))
    n_bad = sum(sum(v.values()) for v in events.values())
    per_run.sort()

    def pct(q):
        return round(per_run[min(len(per_run) - 1, int(q * len(per_run)))], 3) if per_run else 0.0

    return {"runs": len(runs), "steps": steps, "halluc_steps": n_bad, "repeat_context": repeat_context(runs),
            "rate": round(n_bad / steps, 4) if steps else 0.0,
            "severity": round(weighted / steps, 4) if steps else 0.0,
            "by_kind": {k: {"rate": round(sum(v.values()) / steps, 4) if steps else 0.0, **v} for k, v in events.items()},
            "by_cause": {w: {"rate": round(v["steps"] / steps, 4) if steps else 0.0,
                             "severity": round(v["weighted"] / steps, 4) if steps else 0.0} for w, v in cause.items()},
            "format_or_off_page": soft_counts(runs),  # 不算幻覺：想做的對、寫法或位置錯（新資料 sim.py 照做了）
            "adjacent_same_move": round(adjacent / steps, 4) if steps else 0.0,  # 不管畫面變沒變，跟上一步動作一樣（試跑報的 13%）
            "runs_with_any": sum(x > 0 for x in per_run),
            "per_run_rate": {"median": pct(0.5), "p90": pct(0.9), "max": per_run[-1] if per_run else 0.0}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    m = measure(a.dirs)
    text = json.dumps(m, ensure_ascii=False, indent=1)
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
