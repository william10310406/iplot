"""幫「建議新模組」題標答案：每個 wish（找不到功能）和每次 create（自己新增模組），請 Claude 整理成一份乾淨的建議。

    SIM_ANTHROPIC_API_KEY=... python3 tools/simulate/label_wishes.py <sim 資料夾>... --out labels.jsonl
    python3 tools/simulate/label_wishes.py <sim 資料夾>... --out labels.jsonl --dry-run   # 只看會問什麼，不花錢

輸出一行一筆：{"id": trace id, "module": {"name", "purpose", "needs", "provides"}}，交給 to_train.py --labels。
這是老師標的答案，所以只能進訓練；要當評測題，一樣要人審（review_pick 的建議題模式）。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from brain import _parse
from to_train import _brief_action, load_steps

ROLES_HINT = ("iPLoT 的模組用角色互相合作：app.call(\"角色\")、PROVIDES = {\"角色\": \"函式\"}。常見角色："
              "page.top（頁面最上面那排）、menu.module（右鍵選單多幾項）、os.open／os.edit／os.trash（作業系統的事）。"
              "不確定就留空，不要編。")


def jobs(steps: list[dict]) -> list[dict]:
    by_run: dict[str, list[dict]] = {}
    for r in steps:
        by_run.setdefault(f'{r.get("persona")}/{r.get("run")}', []).append(r)
    out = []
    for rs in by_run.values():
        rs.sort(key=lambda r: r["t"])
        log: list[str] = []
        for r in rs:
            a = r.get("action") or {}
            wish = r.get("wish") if isinstance(r.get("wish"), str) and r["wish"].strip() else None
            if wish or (a.get("do") == "create" and isinstance(a.get("name"), str)):
                out.append({"id": r["id"], "log": log[-30:], "wish": wish, "think": r.get("think"),
                            "create": {k: a.get(k) for k in ("name", "code")} if a.get("do") == "create" else None})
            if a:
                log.append(f"[{r.get('screen')}] {_brief_action(a)}（想：{r.get('think') or ''}）")
    return out


def prompt(j: dict) -> str:
    what = (f"他說：「{j['wish']}」（想做但找不到功能）" if j["wish"]
            else f"他自己新增了模組「{j['create']['name']}」，當時想：「{j['think'] or ''}」，程式碼：\n{(j['create']['code'] or '')[:1500]}")
    return (f"以下是一位 iPLoT 使用者的使用紀錄：\n{chr(10).join(j['log']) or '（剛打開）'}\n\n{what}\n\n"
            f"{ROLES_HINT}\n請替他整理成一個新模組的建議，只回 JSON："
            '{"do": "suggest", "name": "簡短的中文名字", "purpose": "一句話：這個模組幫他做什麼", '
            '"needs": ["用到的角色"], "provides": {"提供的角色": "函式名"}}')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", default=os.environ.get("SIM_MODEL", "claude-haiku-5-5"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--jobs", type=int, default=8, help="同時問幾筆")
    a = ap.parse_args(argv)
    todo = jobs(load_steps(a.dirs))
    done = set()
    if a.out.exists():
        done = {json.loads(x)["id"] for x in a.out.read_text(encoding="utf-8").splitlines() if x.strip()}
    todo = [j for j in todo if j["id"] not in done]
    print(f"要標 {len(todo)} 筆（已經標過 {len(done)} 筆）")
    if a.dry_run:
        for j in todo[:3]:
            print("────\n" + prompt(j))
        return
    import anthropic  # noqa: PLC0415

    key = os.environ.get("SIM_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("找不到 SIM_ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=key, base_url=os.environ.get("SIM_ANTHROPIC_BASE_URL", "https://api.anthropic.com"))
    def ask(j):  # effort low：這是整理一句話的小事，不需要長考（預設 medium 一筆要等半分鐘）
        r = client.messages.create(model=a.model, max_tokens=2000, output_config={"effort": "low"},
                                   messages=[{"role": "user", "content": prompt(j)}])
        return j, _parse("".join(b.text for b in r.content if b.type == "text"))

    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    with a.out.open("a", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=a.jobs) as pool:
        for i, (j, v) in enumerate(pool.map(ask, todo), 1):
            if v and v.get("name") and v.get("purpose"):
                mod = {"name": v["name"], "purpose": v["purpose"], "needs": list(v.get("needs") or []),
                       "provides": dict(v.get("provides") or {})}
                f.write(json.dumps({"id": j["id"], "module": mod}, ensure_ascii=False) + "\n")
                f.flush()
            print(f"\r{i}/{len(todo)}", end="", flush=True)
    print()


if __name__ == "__main__":
    main()
