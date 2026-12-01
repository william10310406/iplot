"""幫審題頁的每一題補上給人看的完整說明（審題的人只看一句心裡話看不懂）。

    SIM_ANTHROPIC_API_KEY=... python3 tools/simulate/explain_items.py items.json <sim 資料夾>... --out items.json
    python3 tools/simulate/explain_items.py items.json <sim 資料夾>... --out items.json --dry-run   # 不花錢，只補固定欄位

固定欄位（不用花錢，從人物卡和 trace 來）：who（人物）、task（今天要做的事）、outcomes（前幾步各自的結果）。
請 Claude 寫的：explain = {situation, why, alternatives, inferable, inferable_why}。
這些說明只給審題的人看，不進訓練資料。
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
from pathlib import Path

from to_train import load_steps, outcome

HERE = Path(__file__).resolve().parent


def context(items: list[dict], dirs: list[Path]) -> None:
    personas = {p["id"]: p for p in json.loads((HERE / "personas.json").read_text(encoding="utf-8"))}
    steps = {s["id"]: s for s in load_steps(dirs)}
    by_run: dict[tuple, list[dict]] = {}
    for s in steps.values():
        by_run.setdefault((s.get("persona"), s.get("run")), []).append(s)
    for rs in by_run.values():
        rs.sort(key=lambda r: r["t"])
    for it in items:
        sid = it["id"][2:] if it["id"].startswith("s:") else it["id"]
        r = steps.get(sid)
        p = personas.get(it.get("persona"), {})
        tasks = p.get("tasks") or [p.get("today")]
        it["who"] = f'{p.get("name", "")}：{p.get("who", "")}（電腦能力 {p.get("computer_skill", "?")}，耐心 {p.get("patience", "?")}；習慣：{p.get("habits", "")}）'
        if r is None:
            continue
        t = r.get("task")
        it["today"] = tasks[t] if isinstance(t, int) and t < len(tasks) else p.get("today", "")
        rs = by_run[(r.get("persona"), r.get("run"))]
        i = rs.index(r)
        acted = [x for x in rs[:i + 1] if x.get("action")]
        outs = []
        for a, b in zip(acted, acted[1:], strict=False):
            outs.append(outcome(a.get("view"), b.get("view") or {}))
        n = len(it.get("history") or it.get("log") or [])
        it["outcomes"] = outs[-n:] if n else []
        it["_steps"] = [{"think": x.get("think"), "action": x.get("action"), "screen": x.get("screen"),
                         "out": outs[k] if k < len(outs) else ""} for k, x in enumerate(acted)]


def prompt(it: dict) -> str:
    steps = "\n".join(f"{k + 1}. [{s['screen']}] 想：{s.get('think') or '（沒寫）'} → 做：{json.dumps(s['action'], ensure_ascii=False)[:200]}"
                      + (f" → 結果：{s['out']}" if s["out"] else "") for k, s in enumerate(it["_steps"]))
    if it.get("task") == "suggest" or it["id"].startswith("s:"):
        target = f"要審的是：從這段紀錄推斷他缺「{it.get('need')}」，建議新模組「{(it.get('module') or {}).get('name')}」：{(it.get('module') or {}).get('purpose')}"
    else:
        target = "要審的是最後一步（他實際做的那一步）。"
    return f"""你在幫一位審題的人看懂一筆模擬使用者的紀錄。審題的人要判斷：這一步合不合理，以及只看動作和畫面（看不到心裡話）猜不猜得出來。

人物：{it.get('who')}
今天要做的事：{it.get("today")}
他在 iPLoT 裡依序做的事（含他當時心裡想的，以及每步的結果）：
{steps}

{target}

用繁體中文、白話、寫給不懂程式的人看，只回一個 JSON：
{{"situation": "2 到 3 句：這個人是誰、今天想做什麼、前面幾步發生了什麼（有出錯要講）",
 "why": "1 到 2 句：他為什麼會這樣做",
 "alternatives": ["其他也合理的做法，最多 3 個，短句"],
 "inferable": "高、中、低 三選一：只看動作和畫面猜得到的程度",
 "inferable_why": "1 句：為什麼是這個程度（例如：原因只在他心裡、畫面上沒有）"}}"""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("items", type=Path)
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", default=os.environ.get("SIM_MODEL", "claude-sonnet-5-5"))
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    items = json.loads(a.items.read_text(encoding="utf-8"))
    context(items, a.dirs)
    if a.dry_run:
        print(prompt(next(it for it in items if "_steps" in it)))
    else:
        import anthropic  # noqa: PLC0415

        key = os.environ.get("SIM_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise SystemExit("找不到 SIM_ANTHROPIC_API_KEY")
        client = anthropic.Anthropic(api_key=key,
                                     base_url=os.environ.get("SIM_ANTHROPIC_BASE_URL", "https://api.anthropic.com"))

        def one(it):
            if "_steps" not in it or it.get("explain"):
                return
            r = client.messages.create(model=a.model, max_tokens=800, output_config={"effort": "low"},
                                       messages=[{"role": "user", "content": prompt(it)}])
            text = "".join(b.text for b in r.content if b.type == "text")
            dec = json.JSONDecoder(strict=False)
            for i, ch in enumerate(text):
                if ch == "{":
                    try:
                        v, _ = dec.raw_decode(text, i)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(v, dict) and "situation" in v:
                        it["explain"] = v
                        return

        with cf.ThreadPoolExecutor(a.jobs) as ex:
            for n, _ in enumerate(ex.map(one, items), 1):
                print(f"\r{n}/{len(items)}", end="", flush=True)
        print()
        print(f"有說明的：{sum('explain' in it for it in items)}／{len(items)}")
    for it in items:
        it.pop("_steps", None)
    a.out.write_text("[\n" + ",\n".join(json.dumps(it, ensure_ascii=False, default=str) for it in items) + "\n]\n",
                     encoding="utf-8")


if __name__ == "__main__":
    main()
