"""每天一批的把關與報告（daily.py 用）：操作軌跡去重、另一個模型抽查、每日報告。

- 軌跡：一段 session 的動作序列（press:行事曆、call:month、answer…）。跟以前所有 session 比（difflib 相似度），
  相似度 >= 0.9 的算同一個「操作模式」。同一個模式已經收了 KEEP 段，再來的就不進訓練（放 daily-dropped/）。
  索引在 traj-index.jsonl，跨天累積。
- 抽查：生人用 Haiku，抽查用 Sonnet：「這個人和他的操作合不合理、跟描述一不一致」。
- 報告：格子覆蓋率、軌跡相似度分布、操作模式數、去重丟掉幾個、抽查結果、隨機 10 個人物（描述＋操作摘要）。
"""

from __future__ import annotations

import ast
import difflib
import json
import random
import re
from pathlib import Path

from gen_personas import first_json

SAME, KEEP = 0.9, 2
BINS = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.9), (0.9, 1.01)]


def token(step: dict) -> str | None:
    a = step.get("action") or {}
    do = a.get("do")
    if not do:
        return None
    if step.get("origin") == "own":  # 自己做的模組名字每人都不一樣：當成同一個「自己的模組」，去重才比得出模式
        return f"{do}:(own)"
    what = a.get("module") or a.get("method") or a.get("item") or a.get("name") or ""
    return f"{do}:{what}" if what else str(do)


def read_jsonl(path: Path) -> tuple[list[tuple[str, dict]], int]:
    """每行（原文, 讀出來的 dict）；讀不出來的行跳過並計數（逾時整組殺掉時，最後一行可能只寫了一半）。"""
    if not path.exists():
        return [], 0
    good, bad = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            r = None
        if isinstance(r, dict):
            good.append((line if line.endswith("\n") else line + "\n", r))
        elif line.strip():
            bad += 1
    return good, bad


def sessions(trace: Path) -> dict[str, dict]:
    """trace.jsonl → {sim_run: {persona, tokens, lines}}，lines 是給人看的操作摘要。"""
    out: dict[str, dict] = {}
    for _, s in read_jsonl(trace)[0]:
        key = s.get("sim_run") or s.get("run")
        d = out.setdefault(key, {"persona": s.get("persona"), "task": s.get("task"), "tokens": [], "lines": []})
        if s.get("screen") == "variety":
            d["lines"].append(f"（{s.get('what')}：{s.get('module') or s.get('intended') or s.get('minutes', '')}）")
            continue
        t = token(s)
        if t:
            d["tokens"].append(t)
            a = s.get("action") or {}
            name = a.get("module") or a.get("name")  # 給人和抽查看的用真名：取名習慣要看得到
            shown = f"{a.get('do')}:{name}（自己做的）" if s.get("origin") == "own" and name else t
            d["lines"].append(f"{s.get('think') or ''} → {shown}")
    return out


class TrajIndex:
    def __init__(self, path: Path):
        self.path = path
        self.rows = [r for _, r in read_jsonl(path)[0]]
        self.count: dict[int, int] = {}
        for r in self.rows:
            self.count[r["pattern"]] = self.count.get(r["pattern"], 0) + 1

    def closest(self, toks: list[str]) -> tuple[float, int | None]:
        best, pat = 0.0, None
        for r in self.rows:
            other = r["tokens"]
            if not other or not toks or other[0] != toks[0] or not 0.5 <= len(other) / len(toks) <= 2:
                continue
            sim = difflib.SequenceMatcher(None, toks, other, autojunk=False).ratio()
            if sim > best:
                best, pat = sim, r["pattern"]
        return best, pat

    def add(self, run: str, persona: str, date: str, toks: list[str]) -> dict:
        """回 {sim, pattern, keep}；keep False 表示這個模式已經收夠了。"""
        sim, pat = self.closest(toks)
        if pat is None or sim < SAME:
            pat = max(self.count, default=-1) + 1
        keep = self.count.get(pat, 0) < KEEP
        self.count[pat] = self.count.get(pat, 0) + 1
        row = {"run": run, "persona": persona, "date": date, "tokens": toks, "pattern": pat, "kept": keep}
        self.rows.append(row)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return {"sim": sim, "pattern": pat, "keep": keep}


# 寫出來的模組違反哪一條 AGENTS.md（只看程式文字，跟審查機器人同一個方向，粗略即可）
RULES = [("import core／ui", re.compile(r"^\s*(from|import)\s+(core|ui)\b", re.M)),
         ("寫死別的模組路徑", re.compile(r"modules\s*[\"'/]|\.parent\s*/\s*[\"']"))]  # app.home / "logs" 不算


def _draws_in_run(tree: ast.Module) -> bool:
    """run 的函式體裡真的用到 random（random.xxx，或 from random import 進來的名字）。"""
    names = {"random"} | {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "random"
                          for a in n.names}
    run = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"), None)
    return run is not None and any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(run))


def violations(code: str) -> list[str]:
    """回這段程式的問題種類；跑不起來（語法錯、沒有 run）也算一種。"""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ["跑不起來（語法錯）"]
    found = [name for name, rx in RULES if rx.search(code)]
    if _draws_in_run(tree):
        found.append("run 裡抽籤")
    if "app.call(" in code and not re.search(r"^NEEDS\s*=", code, re.M):
        found.append("用了 app.call 沒寫 NEEDS")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        found.append("跑不起來（沒有 run）")
    return found


def module_stats(traces: list[Path], events: list[Path], personas: dict[str, dict]) -> dict:
    """自己寫的模組：每個 create／edit_code（附程式）一筆；第一次按成不成功看事件；之後有沒有再用看後來的步驟。"""
    writes, later, made, failed = [], set(), [], 0
    for path in traces:
        for _, st in read_jsonl(path)[0]:
            a = st.get("action") or {}
            if st.get("screen") == "created":  # 真的建出來的（名字照核心給的）；建不成的另外數
                if st.get("ok"):
                    made.append({"persona": st.get("persona"), "module": st.get("module"), "task": st.get("task")})
                failed += not st.get("ok")
            elif a.get("do") in ("create", "edit_code") and a.get("code"):
                writes.append({"persona": st.get("persona"), "task": st.get("task"), "kind": a["do"],
                               "module": a.get("name") or a.get("module"), "bad": violations(str(a["code"])),
                               "quality": (personas.get(st.get("persona")) or {}).get("attrs", {}).get("寫出來的品質")})
            elif st.get("origin") == "own" and a.get("do") in ("press", "enter", "edit_code", "view_code", "menu"):
                later.add((st.get("persona"), a.get("module"), st.get("task")))
    first: dict[tuple, bool] = {}
    for path in events:
        for _, e in read_jsonl(path)[0]:
            tags = e.get("tags") or {}
            if tags.get("origin") == "own" and e.get("kind") == "press":
                first.setdefault((tags.get("persona"), e.get("module")), bool(e.get("ok")))
    reused = {(w["persona"], w["module"]) for w in made
              if any(p == w["persona"] and m == w["module"] and t != w["task"] for p, m, t in later)}
    return {"writes": writes, "people": len({w["persona"] for w in writes}), "made": len(made),
            "create_failed": failed,
            "pressed": len(first), "ran_ok": sum(first.values()), "reused": len(reused)}


def module_report(st: dict, n_people: int) -> list[str]:
    w = st["writes"]
    kinds: dict[str, int] = {}
    for x in w:
        for b in x["bad"] or ["沒看到問題"]:
            kinds[b] = kinds.get(b, 0) + 1
    by_q: dict[str, list] = {}
    for x in w:
        by_q.setdefault(x["quality"] or "（沒有屬性）", []).append(x)
    out = ["## 自己寫的模組", "",
           f"{n_people} 人裡有 {st['people']} 人寫或改了模組，共 {len(w)} 次（新增 {sum(x['kind'] == 'create' for x in w)}、改 {sum(x['kind'] == 'edit_code' for x in w)}），"
           f"真的建出來的新模組 {st['made']} 個、建不成 {st['create_failed']} 次，"
           f"平均每人 {len(w) / max(1, st['people']):.1f} 次。",
           f"自己做的模組被按過的 {st['pressed']} 個，第一次按就成功 {st['ran_ok']} 個"
           f"（{st['ran_ok'] / max(1, st['pressed']):.0%}）；新增的模組之後那段又用到或再改的 {st['reused']} 個。",
           "問題種類（只看程式文字）：" + "、".join(f"{k} {v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])), "",
           "| 抽到的「寫出來的品質」 | 寫了幾次 | 看得到問題的 |", "|---|---|---|"]
    out += [f"| {q} | {len(xs)} | {sum(bool(x['bad']) for x in xs)} |" for q, xs in sorted(by_q.items())]
    return out + [""]


AUDIT = """你在幫忙檢查模擬使用者的資料品質。下面是一個模擬出來的人（屬性由程式抽、描述由另一個模型寫），以及他在 iPLoT
（macOS 上的小程式，面板上的按鈕是模組）裡的操作。請判斷：
1. reasonable：這個人和他的操作像不像真實的人會做的（yes／no）
2. consistent：操作跟他的描述和屬性一不一致（例如電腦 1/5 的人卻熟練地寫程式就是不一致）（yes／no）。
   每段最多 20 步，事情沒做完不算不一致；看的是做的方式像不像這個人。
只回一個 JSON：{{"reasonable": "yes|no", "consistent": "yes|no", "note": "一句理由"}}

人物：{persona}
操作（心裡想的 → 動作；括號是模擬器插入的意外）：
{ops}"""


def check(client, persona: dict, sess: dict, model: str) -> dict:
    """只給這一段真的要做的那件事（一段只做 tasks 裡的一件），步數有上限，沒做完不算不一致。"""
    tasks = persona.get("tasks") or [persona.get("today")]
    t = sess.get("task")
    today = tasks[t % len(tasks)] if isinstance(t, int) and tasks else persona.get("today")
    desc = json.dumps({"name": persona.get("name"), "who": persona.get("who"), "habits": persona.get("habits"),
                       "這一段要做的事": today, "attrs": persona.get("attrs")}, ensure_ascii=False)
    lines = sess["lines"]
    r = client.messages.create(model=model, max_tokens=600, output_config={"effort": "low"},
                               messages=[{"role": "user", "content": AUDIT.format(persona=desc,
                                                                                  ops="\n".join(lines[:30]))}])
    text = "".join(b.text for b in r.content if b.type == "text")
    v = first_json(text, "{", lambda v: isinstance(v, dict) and "reasonable" in v)
    return v or {"reasonable": "?", "consistent": "?", "note": "回覆解析不出來"}


def coverage(personas: list[dict], attrs: dict) -> list[str]:
    rows = []
    for k, vals in attrs.items():
        got = [p.get("attrs", {}).get(k) for p in personas]
        counts = [got.count(v) for v in vals]
        rows.append(f"| {k} | {sum(c > 0 for c in counts)}／{len(vals)} | {min(counts)}～{max(counts)} |")
    return rows


def pair_coverage(personas: list[dict], attrs: dict, a: str, b: str) -> str:
    seen = {(p.get("attrs", {}).get(a), p.get("attrs", {}).get(b)) for p in personas}
    return f"{a}×{b}：{len(seen & {(x, y) for x in attrs[a] for y in attrs[b]})}／{len(attrs[a]) * len(attrs[b])} 種組合出現過"


def report(day: dict, personas: list[dict], sess: dict, traj: list[dict], audits: list[dict], attrs: dict,
           rng: random.Random, mods: dict | None = None) -> str:
    sims = [t["sim"] for t in traj]
    hist = " ｜ ".join(f"{lo:.1f}–{min(hi, 1):.1f}：{sum(lo <= s < hi for s in sims)}" for lo, hi in BINS)
    out = [f"# 模擬資料日報 {day['date']}", "",
           f"花費 {day['usd']} 美元（生人物 {day['persona_gen_usd']}、抽查 {day.get('audit_usd', 0)}），停下原因：{day['stop']}。",
           f"新人物 {len(personas)} 人（描述太像丟掉 {day['dedup']['personas_dropped']} 人），"
           f"跑了 {len(traj)} 段；軌跡跟已收的太像、不進訓練 {day['dedup']['runs_dropped']} 段；"
           f"{day.get('auditor', 'Sonnet')} 抽查判不合理、不進訓練 {day['dedup'].get('audit_dropped', 0)} 段；"
           f"壞掉或逾時、不進訓練 {day['dedup'].get('broken_dropped', 0)} 段。",
           f"收進訓練：{day['train']['personas']} 人、{day['train']['runs']} 段、{day['train']['steps']} 步，在 `{day['train']['folder']}`。",
           f"「沒見過的人」考卷：今天 {day['heldout']['personas']} 人、{day['heldout']['runs']} 段，在 `{day['heldout']['folder']}`"
           f"（累計 {day['heldout_total']} 人，名單 holdout-personas.json）。", "",
           "## 格子覆蓋（今天的新人物）", "", "| 屬性 | 出現的值 | 每個值幾人 |", "|---|---|---|",
           *coverage(personas, attrs), "",
           pair_coverage(personas, attrs, "身分", "今天的目的") + "；" + pair_coverage(personas, attrs, "電腦熟練度", "出錯後")
           + ("；" + pair_coverage(personas, attrs, "電腦熟練度", "怎麼寫模組") if "怎麼寫模組" in attrs else ""), "",
           "## 操作軌跡", "",
           f"每段跟以前所有段最像的那一個的相似度：{hist}",
           f"今天出現 {len({t['pattern'] for t in traj})} 種操作模式，其中 {day['new_patterns']} 種以前沒出現過"
           f"（相似度 {SAME} 以上算同一種；同一種最多收 {KEEP} 段）。", "",
           *(module_report(mods, len(personas)) if mods else []),
           f"## {day.get('auditor', 'Sonnet')} 抽查", ""]
    ok = sum(x.get("reasonable") == "yes" for x in audits)
    co = sum(x.get("consistent") == "yes" for x in audits)
    out += [f"抽 {len(audits)} 人：合理 {ok}、跟描述一致 {co}。", ""]
    out += [f"- {x['persona']}：合理 {x.get('reasonable')}、一致 {x.get('consistent')}。{x.get('note', '')}"
            for x in audits if x.get("reasonable") != "yes" or x.get("consistent") != "yes"]
    out += ["", "## 隨機 10 個人物", ""]
    by_p: dict[str, list] = {}
    for s in sess.values():
        by_p.setdefault(s["persona"], []).append(s)
    for p in rng.sample(personas, min(10, len(personas))):
        out.append(f"**{p['id']} {p['name']}**：{p['who']}（{p['computer_skill']}，耐心 {p['patience']}）。{p['habits']}")
        out.append(f"今天：{'；'.join(p.get('tasks') or [])}")
        for s in by_p.get(p["id"], [])[:1]:
            out.append("操作：" + "；".join(x for x in s["lines"][:10]))
        out.append("")
    return "\n".join(out) + "\n"
