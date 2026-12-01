"""請 Claude 當審題的人：照兩個標準審 explain_items.py 補過說明的題目，寫下理由。

    SIM_ANTHROPIC_API_KEY=... python3 tools/simulate/judge_items.py items.explained.json --out judged.json
    python3 tools/simulate/judge_items.py judged.json --export reviewed.jsonl   # 轉成 to_train.py --reviewed 吃的格式

兩個標準：
1. 動作合理（下一步題）／建議對上他要的（建議題）：ok、wrong、fix（fix 時給改好的答案）。
2. 只看動作和畫面（看不到心裡話）猜得出來嗎：yes、no。

審查者用比產生資料更強的模型（預設 claude-sonnet-5-5；資料多半是 Haiku 產生的）。
每筆都記 reviewer，之後看得出哪些是 Claude 審、哪些是人審；William 抽查一致率夠高才採用（2026-12-01 決定）。
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
from pathlib import Path


def screen(v: dict) -> str:
    """畫面給審查者看：訊息和上一次的結果獨立列在最前面，不要被模組清單擠掉（第一次審時就因此誤判）。"""
    head = []
    if v.get("logs"):
        head.append("畫面下方的訊息（模組印出來的東西都在這裡）：\n" + "\n".join(str(x) for x in v["logs"]))
    if v.get("last_result") not in (None, "None", ""):
        head.append(f"上一次在頁面上按的結果：{str(v['last_result'])[:600]}")
    if v.get("kind") == "panel":
        mods = "、".join(f"{m.get('name')}{'›' if m.get('has_children') else ''}" for m in v.get("modules", []))
        body = f"面板（在：{' › '.join(v.get('where') or []) or '最上層'}），模組：{mods}"
    else:
        rest = {k: x for k, x in v.items() if k not in ("logs", "last_result")}
        body = json.dumps(rest, ensure_ascii=False)[:2000]
    return "\n".join(head + [body])


def prompt(it: dict) -> str:
    hist = it.get("history") or it.get("log") or []
    lines = []
    for i, h in enumerate(hist):
        o = (it.get("outcomes") or [""] * len(hist))[i] if i < len(it.get("outcomes") or []) else ""
        t = (it.get("thinks") or [""] * len(hist))[i] if i < len(it.get("thinks") or []) else ""
        lines.append(f"{i + 1}. {h}" + (f" → 結果：{o}" if o else "") + (f"（心裡想：{t}）" if t else ""))
    e = it.get("explain") or {}
    common = f"""人物：{it.get('who')}
今天要做的事：{it.get('today')}
最近的動作（心裡想的部分模型看不到）：
{chr(10).join(lines) or '（剛打開 iPLoT）'}
另一位助手寫的說明（可能有錯，自己判斷）：{json.dumps(e, ensure_ascii=False)}
"""
    if it.get("task") == "suggest":
        q = f"""{common}
現在有的模組：{'、'.join(it.get('modules') or [])}
他說：「{it.get('said')}」
要審的答案：他缺「{it.get('need')}」，建議新模組 {json.dumps(it.get('module'), ensure_ascii=False)}

標準一：這個建議有沒有對上他想要的、是不是一個合理的 iPLoT 模組？ok／wrong／fix（fix 時在 fix 欄給 {{"need": ..., "module": {{"name", "purpose", "needs", "provides"}}}}）
標準二：只看動作和結果（不看心裡想、不看他說的話），一個細心的人猜得出他缺這個嗎？yes／no"""
    else:
        q = f"""{common}
他現在看到的畫面：{screen(it.get('view') or {})}
他心裡想：{it.get('think')}
他實際做的下一步：{json.dumps(it.get('action'), ensure_ascii=False)[:600]}

標準一：以這個人和他今天要做的事來說，這一步合不合理？ok／wrong／fix（fix 時在 fix 欄給更合理的動作，格式同上，例如 {{"do": "press", "module": "..."}}）
標準二：只看動作、結果和畫面（不看心裡想），一個細心的人猜得出他下一步大概會這樣做嗎？（動作種類和對象大致對就算）yes／no"""
    return q + """

只回一個 JSON：{"verdict": "ok|wrong|fix", "fix": null 或答案, "guessable": "yes|no", "reason": "2 到 3 句繁體中文白話理由，說明兩個判斷各自的根據"}"""


def export(items: list[dict], out: Path, reviewer: str) -> None:
    with out.open("w", encoding="utf-8") as f:
        for it in items:
            j = it.get("judge")
            if not j:
                continue
            rec = {"id": it["id"], "verdict": j["verdict"], "guessable": j["guessable"], "reviewer": reviewer}
            if j["verdict"] == "fix" and isinstance(j.get("fix"), dict):
                rec["fix"] = j["fix"]
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("items", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--export", type=Path, help="只轉格式：把 judge 結果寫成 to_train --reviewed 的 JSONL")
    ap.add_argument("--model", default=os.environ.get("JUDGE_MODEL", "claude-sonnet-5-5"))
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    items = json.loads(a.items.read_text(encoding="utf-8"))
    if a.export:
        export(items, a.export, next((it["judge"].get("model") for it in items if it.get("judge")), a.model))
        return
    if a.dry_run:
        print(prompt(items[0]))
        return
    import anthropic  # noqa: PLC0415

    key = os.environ.get("SIM_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("找不到 SIM_ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=key,
                                 base_url=os.environ.get("SIM_ANTHROPIC_BASE_URL", "https://api.anthropic.com"))

    def one(it):
        if it.get("judge"):
            return
        r = client.messages.create(model=a.model, max_tokens=1200, output_config={"effort": "medium"},
                                   messages=[{"role": "user", "content": prompt(it)}])
        text = "".join(b.text for b in r.content if b.type == "text")
        dec = json.JSONDecoder(strict=False)
        for i, ch in enumerate(text):
            if ch == "{":
                try:
                    v, _ = dec.raw_decode(text, i)
                except json.JSONDecodeError:
                    continue
                if isinstance(v, dict) and v.get("verdict") in ("ok", "wrong", "fix") and v.get("guessable") in ("yes", "no"):
                    it["judge"] = {**v, "model": a.model}
                    return

    with cf.ThreadPoolExecutor(a.jobs) as ex:
        for n, _ in enumerate(ex.map(one, items), 1):
            print(f"\r{n}/{len(items)}", end="", flush=True)
    print()
    print(f"審好的：{sum('judge' in it for it in items)}／{len(items)}")
    (a.out or a.items).write_text("[\n" + ",\n".join(json.dumps(it, ensure_ascii=False, default=str) for it in items)
                                  + "\n]\n", encoding="utf-8")


if __name__ == "__main__":
    main()
