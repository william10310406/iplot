"""修 H200（qwen3）產的軌跡裡「能修」的毛病，修過的標出來，跟原樣過關的分開算。

William 2026-12-23：不合規的資料能修就修，不要只是丟掉；「假的行為也可以，這樣可以增加不可預測性」。
- 鬼打牆：同一個畫面上連著做一模一樣的動作，只留第一次（後面幾次不帶新資訊）。
- 做了畫面上沒有的動作：iPLoT 什麼都沒做、畫面沒變，所以拿掉那一步，後面畫面裡那句「沒有這個動作」也擦掉，
  這段接著用（預設，標 edited）。--strict 改成從那一步截斷、只留前面（不編任何東西，標 truncated）。
- 改程式卻送空的程式碼：從那一步截斷（空檔案已經存下去，後面的畫面都接在它之後）。
不改任何一步的動作或想法。剩不到 MIN_STEPS 步的段整段不收。
修過的段（repair 不是 none）只拿來訓練，不當評測題：分數只量原樣的行為（to_train.py 照這個欄位排除）。

  python3 tools/simulate/repair.py 來源資料夾 輸出資料夾 [--strict]
來源要有 trace.jsonl（可以有 summary.json、events.jsonl，原樣複製）。輸出的每一步多一個 "repair" 欄位：
none（原樣）或用 + 連起來的修法（collapsed、edited、truncated）。統計寫在 repair.json。
"""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

MIN_STEPS = 3
INVALID = "（沒有這個動作："
EDITS = ("edit_code",)


def _move(a: dict) -> str:
    return json.dumps({k: v for k, v in a.items() if k not in ("think", "wish")}, ensure_ascii=False, sort_keys=True)


def _screen(r: dict) -> str:
    v = r.get("view")
    return hashlib.sha1(json.dumps(v, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest() if v else ""


def _new_logs(before: dict | None, after: dict | None) -> list[str]:
    old = list((before or {}).get("logs") or [])
    return [str(x) for x in ((after or {}).get("logs") or []) if x not in old]


def _scrub(r: dict) -> dict:
    """畫面裡拿掉「沒有這個動作」那幾句（那一步被拿掉了，iPLoT 本來也什麼都沒做）。"""
    v = r.get("view")
    if not isinstance(v, dict) or not any(str(x).startswith(INVALID) for x in v.get("logs") or []):
        return r
    return {**r, "view": {**v, "logs": [x for x in v["logs"] if not str(x).startswith(INVALID)]}}


def fix_run(rows: list[dict], strict: bool = False) -> tuple[list[dict], str, dict]:
    """一段（同一個人物同一個 run，照時間排好）。回（留下的步、修法、細節）。"""
    acts = [i for i, r in enumerate(rows) if isinstance(r.get("action"), dict)]
    cut, invalid = None, set()
    for n, i in enumerate(acts):
        a = rows[i]["action"]
        nxt = rows[acts[n + 1]] if n + 1 < len(acts) else None
        if nxt and any(x.startswith(INVALID) for x in _new_logs(rows[i].get("view"), nxt.get("view"))):
            if strict:
                cut = i
                break
            invalid.add(i)
            continue
        if a.get("do") in EDITS and not str(a.get("code") or "").strip():
            cut = i
            break
    kept_rows = [r if not invalid else _scrub(r) for k, r in enumerate(rows[:cut]) if k not in invalid]
    out, last, dropped = [], None, 0
    for r in kept_rows:
        a = r.get("action")
        if isinstance(a, dict):
            key = (_screen(r), _move(a))
            if key == last:
                dropped += 1
                continue
            last = key
        out.append(r)
    how = "+".join(k for k, on in (("collapsed", dropped > 0), ("edited", bool(invalid)), ("truncated", cut is not None))
                   if on) or "none"
    tail = sum(isinstance(r.get("action"), dict) for r in rows[cut:]) if cut is not None else 0
    return out, how, {"collapsed_steps": dropped, "edited_steps": len(invalid), "truncated_steps": tail}


def repair(src: Path, dst: Path, strict: bool = False) -> dict:
    rows = [json.loads(x) for x in (src / "trace.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    runs: dict[str, list[dict]] = {}
    for r in rows:
        runs.setdefault(f'{r.get("persona")}/{r.get("run")}', []).append(r)
    stats = {"runs": len(runs), "kinds": {}, "too_short": 0, "collapsed_steps": 0, "edited_steps": 0,
             "truncated_steps": 0, "steps_in": 0, "steps_out": 0}
    dst.mkdir(parents=True, exist_ok=True)
    with (dst / "trace.jsonl").open("w", encoding="utf-8") as f:
        for rs in runs.values():
            rs.sort(key=lambda r: r.get("t", ""))
            out, how, d = fix_run(rs, strict)
            n_in = sum(isinstance(r.get("action"), dict) for r in rs)
            n_out = sum(isinstance(r.get("action"), dict) for r in out)
            stats["steps_in"] += n_in
            for k, v in d.items():
                stats[k] += v
            if n_out < MIN_STEPS:
                stats["too_short"] += 1
                continue
            stats["kinds"][how] = stats["kinds"].get(how, 0) + 1
            stats["steps_out"] += n_out
            for r in out:
                f.write(json.dumps({**r, "repair": how}, ensure_ascii=False, default=str) + "\n")
    for name in ("summary.json", "events.jsonl"):
        if (src / name).exists():
            shutil.copy(src / name, dst / name)
    (dst / "repair.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--strict", action="store_true", help="做了沒有的動作就截斷，不編")
    a = ap.parse_args(argv)
    print(json.dumps(repair(a.src, a.dst, a.strict), ensure_ascii=False))


if __name__ == "__main__":
    main()
