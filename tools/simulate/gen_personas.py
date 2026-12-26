"""請 Claude 照現有人物的風格再生新人物，加進 personas.json（模擬資料要多樣，不能只靠那 30 個人）。

    SIM_ANTHROPIC_API_KEY=... python3 tools/simulate/gen_personas.py --count 30 --prefix n
    python3 tools/simulate/gen_personas.py --count 30 --dry-run      # 只看 prompt

新人物的 id 是「前綴＋流水號」（n1、n2…），based_on 一律寫「Claude 生成（風格參考現有人物）」，
看得出不是照真人回報寫的。每批 10 人一次呼叫；名字或 id 重複的丟掉。
"""

from __future__ import annotations

import argparse
import json
import os
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULES = ("隨附模組：行事曆（月曆、日記、整年、發佈）、課程作業（新增一門課、新增作業、加入範例課程、檢查與打包）、"
           "科學計算（匯入作業包、收作業、範例作業）、回報與討論（回報問題、看論壇）、工作坊（裝別人做的模組）、整理、"
           "導覽列、開工、開Terminal、互通、更新、重新啟動、版本、核心、作業系統、Lean、頁面、主控面板。"
           "使用者也可以自己新增模組、改原始碼（常請 ChatGPT／Claude 幫忙寫）。")


def make_client(secret: dict | None = None):
    """模擬用的 Claude：明確用 SIM_ANTHROPIC_API_KEY 和官方網址（雲端的 ANTHROPIC_* 可能指向 Claude Code 自己的代理）。
    secret：父程序從管線交過來的 {"key", "base"}（daily.py 不把金鑰放進子程序的環境變數，見 sim.py 的 _take_secret）。"""
    from llm_compat import ChatClient, settings  # noqa: PLC0415

    cfg = settings(secret)
    if cfg:  # 有設 SIM_LLM_URL：改問 OpenAI 相容的伺服器（H200），不用 Claude API
        return ChatClient(cfg)
    import anthropic  # noqa: PLC0415

    secret = secret or {}
    key = secret.get("key") or os.environ.get("SIM_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("找不到 SIM_ANTHROPIC_API_KEY")
    base = secret.get("base") or os.environ.get("SIM_ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    return anthropic.Anthropic(api_key=key, base_url=base)


def first_json(text: str, start: str, ok=lambda v: True):
    """回覆裡第一個以 start（"{" 或 "["）開頭、而且 ok(v) 的 JSON；回覆前後常夾著字。找不到回 None。"""
    for i, ch in enumerate(text):
        v = _decode(text, i) if ch == start else None
        if v is not None and ok(v):
            return v
    return None


def _decode(text: str, i: int):
    try:
        return json.JSONDecoder(strict=False).raw_decode(text, i)[0]
    except json.JSONDecodeError:
        return None


def prompt(existing: list[dict], n: int, avoid: list[str], focus: str = "") -> str:
    sample = [{k: p[k] for k in ("name", "who", "computer_skill", "patience", "habits", "tasks")} for p in random.sample(existing, min(12, len(existing)))]
    return f"""iPLoT 是 macOS 上的小程式：面板上每個按鈕是一個「模組」，按一下就執行，每個人都能新增模組、改原始碼。
使用者主要是台灣一個大學研究室和周邊的人。{MODULES}

現有人物（風格參考，不要重複這些人）：
{json.dumps(sample, ensure_ascii=False, indent=1)}

已經用過的名字（不要再用）：{'、'.join(avoid)}

請再設計 {n} 個新的、彼此不同的人物：不同科系或職位（例如物理、生科、中文、設計、會計、系辦、工讀、校外合作）、
電腦能力 1/5 到 5/5 分散、耐心 低／中／高 分散、各自有具體的小習慣（會怎麼犯錯、怎麼放棄、怎麼求助）。
每人 4 到 6 件「今天要做的事」：要用得到上面的模組或自己新增模組；有短的（一兩步）也有長的（要好幾步）；
有的會碰到困難；不要假設前一次留下的模組還在（每次都是全新的 iPLoT）。
{focus}

只回一個 JSON 陣列，不要其他文字，每個元素：
{{"name": "暱稱", "who": "一句身分", "computer_skill": "1/5 到 5/5", "patience": "低|中|高",
  "habits": "一兩句習慣", "tasks": ["今天要做的事", ...]}}"""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--prefix", default="n")
    ap.add_argument("--batch", type=int, default=10, help="一次呼叫生幾個")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--personas", type=Path, default=HERE / "personas.json")
    ap.add_argument("--focus", default="", help="這一批特別要的方向（例如：會好奇亂點的人、常被打斷的人）")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    personas = json.loads(a.personas.read_text(encoding="utf-8"))
    if a.dry_run:
        print(prompt(personas, 10, [p["name"] for p in personas][-300:], a.focus))
        return
    client = make_client()
    ids = {p["id"] for p in personas}
    added = tries = 0
    while added < a.count and tries < 3 * (a.count // a.batch + 1):  # 一直回壞的就停，不要無限花錢
        tries += 1
        n = min(a.batch, a.count - added)
        r = client.messages.create(model=a.model, max_tokens=16000, output_config={"effort": "low"},
                                   messages=[{"role": "user", "content": prompt(personas, n, [p["name"] for p in personas][-300:], a.focus)}])
        text = "".join(b.text for b in r.content if b.type == "text")
        batch = first_json(text, "[", lambda v: isinstance(v, list))
        if batch is None:
            print("這一批不是 JSON，再試一次")
            continue
        names = {p["name"] for p in personas}
        for p in batch:
            if not isinstance(p, dict) or p.get("name") in names or not p.get("tasks"):
                continue
            i = len([x for x in ids if x.startswith(a.prefix)]) + 1
            while f"{a.prefix}{i}" in ids:
                i += 1
            pid = f"{a.prefix}{i}"
            ids.add(pid)
            tasks = [str(t) for t in p["tasks"]][:6]
            personas.append({"id": pid, "name": p["name"], "who": p.get("who", ""), "today": tasks[0],
                             "computer_skill": p.get("computer_skill", "3/5"), "patience": p.get("patience", "中"),
                             "habits": p.get("habits", ""), "based_on": "Claude 生成（風格參考現有人物）", "tasks": tasks})
            names.add(p["name"])
            added += 1
            if added >= a.count:
                break
        print(f"已加 {added} 人")
    a.personas.write_text(json.dumps(personas, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
