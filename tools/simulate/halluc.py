"""把軌跡裡的「幻覺」量化：多常發生、哪一種、發生之後走不走得回來。

William 2026-12-23：網路上只說模型幻覺嚴重，沒說為什麼、多嚴重，他想把嚴重程度量化。
這裡量資料端（模擬人物，也就是產資料的模型）；模型端（練出來的模型在評測上猜出畫面沒有的動作）另外算。

三種幻覺（判斷跟 repair.py 同一套）：
  invalid  做了畫面上沒有的動作（下一個畫面出現「沒有這個動作」）
  repeat   同一個畫面上，跟上一步一模一樣的動作（鬼打牆）
  empty    改程式卻送空的程式碼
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
    """一段（照時間排好）裡每個動作步是哪一種幻覺；不是幻覺回 None。只回動作步。"""
    acts = [r for r in rows if isinstance(r.get("action"), dict)]
    out, last = [], None
    for n, r in enumerate(acts):
        a, nxt = r["action"], acts[n + 1] if n + 1 < len(acts) else None
        key = (repair._screen(r), repair._move(a))
        kind = None
        if nxt and any(x.startswith(repair.INVALID) for x in repair._new_logs(r.get("view"), nxt.get("view"))):
            kind = "invalid"
        elif a.get("do") in repair.EDITS and not str(a.get("code") or "").strip():
            kind = "empty"
        elif key == last:
            kind = "repeat"
        last = key
        out.append(kind)
    return out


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
            if repair._screen(prev) != repair._screen(cur):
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


def measure(dirs: list[Path]) -> dict:
    runs: dict[str, list[dict]] = {}
    for d in dirs:
        for line in (d / "trace.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                runs.setdefault(f'{r.get("persona")}/{r.get("run")}', []).append(r)
    steps, events = 0, {k: {c: 0 for c in WEIGHT} for k in KINDS}
    per_run, weighted = [], 0
    for rs in runs.values():
        rs.sort(key=lambda r: r.get("t", ""))
        labels = label_steps(rs)
        dos = [r["action"].get("do") for r in rs if isinstance(r.get("action"), dict)]
        steps += len(labels)
        bad = 0
        for i, k in enumerate(labels):
            if k is None:
                continue
            c = consequence(labels, dos, i)
            events[k][c] += 1
            weighted += WEIGHT[c]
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
