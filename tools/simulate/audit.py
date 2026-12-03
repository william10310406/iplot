"""每天一批的把關與報告（daily.py 用）：操作軌跡去重、另一個模型抽查、每日報告。

- 軌跡：一段 session 的動作序列（press:行事曆、call:month、answer…）。跟以前所有 session 比（difflib 相似度），
  相似度 >= 0.9 的算同一個「操作模式」。同一個模式已經收了 KEEP 段，再來的就不進訓練（放 daily-dropped/）。
  索引在 traj-index.jsonl，跨天累積。
- 抽查：生人用 Haiku，抽查用 Sonnet：「這個人和他的操作合不合理、跟描述一不一致」。
- 報告：格子覆蓋率、軌跡相似度分布、操作模式數、去重丟掉幾個、抽查結果、隨機 10 個人物（描述＋操作摘要）。
"""

from __future__ import annotations

import difflib
import json
import random
from pathlib import Path

from gen_personas import first_json

SAME, KEEP = 0.9, 2
BINS = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.9), (0.9, 1.01)]


def token(step: dict) -> str | None:
    a = step.get("action") or {}
    do = a.get("do")
    if not do:
        return None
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
            d["lines"].append(f"{s.get('think') or ''} → {t}")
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


AUDIT = """你在幫忙檢查模擬使用者的資料品質。下面是一個模擬出來的人（屬性由程式抽、描述由另一個模型寫），以及他在 iPLoT
（macOS 上的小程式，面板上的按鈕是模組）裡的操作。請判斷：
1. reasonable：這個人和他的操作像不像真實的人會做的（yes／no）
2. consistent：操作跟他的描述和屬性一不一致（例如電腦 1/5 的人卻熟練地寫程式就是不一致）（yes／no）。
   每段最多 20 步，事情沒做完不算不一致；看的是做的方式像不像這個人。
只回一個 JSON：{{"reasonable": "yes|no", "consistent": "yes|no", "note": "一句理由"}}

人物：{persona}
操作（心裡想的 → 動作；括號是模擬器插入的意外）：
{ops}"""


def check(client, persona: dict, sess: dict, model: str = "claude-sonnet-5-5") -> dict:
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
           rng: random.Random) -> str:
    sims = [t["sim"] for t in traj]
    hist = " ｜ ".join(f"{lo:.1f}–{min(hi, 1):.1f}：{sum(lo <= s < hi for s in sims)}" for lo, hi in BINS)
    out = [f"# 模擬資料日報 {day['date']}", "",
           f"花費 {day['usd']} 美元（生人物 {day['persona_gen_usd']}、抽查 {day.get('audit_usd', 0)}），停下原因：{day['stop']}。",
           f"新人物 {len(personas)} 人（描述太像丟掉 {day['dedup']['personas_dropped']} 人），"
           f"跑了 {len(traj)} 段；軌跡跟已收的太像、不進訓練 {day['dedup']['runs_dropped']} 段；"
           f"Sonnet 抽查判不合理、不進訓練 {day['dedup'].get('audit_dropped', 0)} 段；"
           f"壞掉或逾時、不進訓練 {day['dedup'].get('broken_dropped', 0)} 段。",
           f"收進訓練：{day['train']['personas']} 人、{day['train']['runs']} 段、{day['train']['steps']} 步，在 `{day['train']['folder']}`。",
           f"「沒見過的人」考卷：今天 {day['heldout']['personas']} 人、{day['heldout']['runs']} 段，在 `{day['heldout']['folder']}`"
           f"（累計 {day['heldout_total']} 人，名單 holdout-personas.json）。", "",
           "## 格子覆蓋（今天的新人物）", "", "| 屬性 | 出現的值 | 每個值幾人 |", "|---|---|---|",
           *coverage(personas, attrs), "",
           pair_coverage(personas, attrs, "身分", "今天的目的") + "；" + pair_coverage(personas, attrs, "電腦熟練度", "出錯後"), "",
           "## 操作軌跡", "",
           f"每段跟以前所有段最像的那一個的相似度：{hist}",
           f"今天出現 {len({t['pattern'] for t in traj})} 種操作模式，其中 {day['new_patterns']} 種以前沒出現過"
           f"（相似度 {SAME} 以上算同一種；同一種最多收 {KEEP} 段）。", "",
           "## Sonnet 抽查", ""]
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
