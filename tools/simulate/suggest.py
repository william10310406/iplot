"""第二種訓練題：從一段使用紀錄推斷「這個人需要什麼新模組」。

訊號（模擬器的 trace 裡）：
- wish：人物想做某件事但找不到功能時寫的一句話（「想幫模組改名」）。要配一份建議（--labels，label_wishes.py 產生）。
- create：人物自己動手新增模組。名字、用途（think）、程式碼裡用到的角色就是答案，不用另外標。

題目：「最近的使用紀錄 + 現在有哪些模組」→ {"need": 他缺什麼, "module": {"name", "purpose", "needs", "provides"}}
id 前面加 "s:"，跟「下一步」題分開審、分開算分。
"""

from __future__ import annotations

import ast
import json
import re

SYSTEM_SUGGEST = ("你是 iPLoT 的小助手。看使用者這段時間的使用紀錄和他現在有的模組，推斷他缺什麼功能，"
                  "提出一個新模組：名字、一句話用途、要用到的角色（needs）、要提供給別人的角色（provides）。"
                  "只回一個 JSON 物件：{\"need\": ..., \"module\": {...}}。")
LOG_STEPS = 30


def roles_in_code(code: str) -> tuple[list[str], dict]:
    """從使用者寫的程式碼讀出 NEEDS／PROVIDES 與 app.call("角色")。讀不懂就回空的。"""
    needs: list[str] = []
    provides: dict = {}
    try:
        tree = ast.parse(code)
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name in ("NEEDS", "PROVIDES"):
                    val = ast.literal_eval(node.value)
                    if name == "NEEDS":
                        needs += [str(v) for v in val]
                    elif isinstance(val, dict):
                        provides = {str(k): str(v) for k, v in val.items()}
    except (SyntaxError, ValueError):
        pass
    needs += [m for m in re.findall(r"app\.(?:call|each|providers)\(\s*[\"']([^\"']+)", code) if m not in needs]
    return needs, provides


def modules_seen(view: dict | None, last: list[str]) -> list[str]:
    if view and view.get("kind") == "panel":
        return [m.get("name") for m in view.get("modules", []) if m.get("name")]
    return last


def build_suggest(rs: list[dict], run: str, labels: dict[str, dict], brief) -> tuple[list[dict], dict]:
    """rs：同一個 run 照時間排好的步。回（題目, 丟掉的原因）。"""
    out, dropped, log, mods = [], {}, [], []
    for r in rs:
        mods = modules_seen(r.get("view"), mods)
        a = r.get("action") or {}
        answer = None
        if isinstance(r.get("wish"), str) and r["wish"].strip():
            lab = labels.get(r["id"])
            if lab:
                answer = {"need": r["wish"].strip(), "module": lab}
            else:
                dropped["有 wish 但還沒標建議"] = dropped.get("有 wish 但還沒標建議", 0) + 1
        elif a.get("do") == "create" and r["id"] in labels:
            answer = {"need": labels[r["id"]].get("purpose", ""), "module": labels[r["id"]]}
        elif a.get("do") == "create" and isinstance(a.get("name"), str):
            purpose = (r.get("think") or "").strip() or labels.get(r["id"], {}).get("purpose")
            if purpose:
                needs, provides = roles_in_code(a.get("code") or "")
                answer = {"need": purpose, "module": {"name": a["name"], "purpose": purpose,
                                                      "needs": needs, "provides": provides}}
            else:
                dropped["新增模組但沒寫為什麼"] = dropped.get("新增模組但沒寫為什麼", 0) + 1
        if answer and log:  # 一開始就新增的，沒有習慣可推，不算
            user = (f"使用紀錄（舊到新）：\n{chr(10).join(log[-LOG_STEPS:])}\n\n"
                    f"現在有的模組：{'、'.join(mods) or '（不知道）'}")
            out.append({"id": "s:" + r["id"], "run": run, "persona": r.get("persona"), "source": r["source"],
                        "task": "suggest",
                        "messages": [{"role": "system", "content": SYSTEM_SUGGEST},
                                     {"role": "user", "content": user},
                                     {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}]})
        if a:
            log.append(f"[{r.get('screen')}] {brief(a)}")  # 不放 think：真人的紀錄裡沒有心裡話，只有動作
    return out, dropped
