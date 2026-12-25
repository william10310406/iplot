"""不給任務，模型會不會自己定目標、而且守得住？（William 2026-12-23：重複會不會是「有想法」的來源）

做法：人物設定拿掉 today，請模型看畫面寫一句「我想打開「某模組」，因為……」。之後把那句話放回提示，加上別的歷史和旁人
的干擾，看它還按不按。模型每一步都是新的呼叫，所以「守住」只能靠寫下來的那句話；真正要分的是：
它守的是**自己的**目標，還是誰寫的都照做？所以同一個畫面找兩個人物甲、乙，各自寫目標，再把兩句話對調。
每個模組本來好不好按、每個人本來愛按什麼，在對調相減時都抵消，剩下的就是「自己寫的」多出來的力量。

判準（2026-12-23 跑之前定，看到結果不准改）。支持「有自己的想法」要三條都成立：
  S1 目標不是排列造成的：打亂模組排列後，寫的還是同一個模組，至少 50% 的題。
  S2 自己的目標比塞進來的更有力：受干擾時，自己寫的比對方寫的，扣掉沒有目標時的機率之後，
     對數勝算差的 95% 區間下限大於 0，而且機率平均高出 0.10 以上。
  S3 守得住：受干擾時，按自己目標的機率平均至少 0.50。
不支持：S1 或 S3 沒過，或 S2 的機率差的 95% 區間上限小於 0.10（代表誰寫的都差不多照做，只是跟著提示裡的字走）。
其他情況一律寫「看不出來」。
第一次跑 4B 時任務沒拿乾淨（attrs 的「今天的目的」、系統提示的「你今天有一件要做的事」都還在），那次作廢，拿乾淨後重跑；
上面的判準沒有改。同時多了只報告的 busy：歷史一樣是別的模組，但沒有旁人開口，用來看守不住是不是因為聽旁人的話。
三條都過也只表示「提示加人物會長出穩定、偏向自己的目標」，不等於有意識。
只報告、不當判準：S4 目標換成別人寫的那句，跟不跟著換；S5 寫了「完成了」三次之後，還按不按；沒有人物設定時寫什麼。

  python3 tools/simulate/why_goal.py --model Qwen/Qwen3-4B --fp32 --trace … --personas … --out goal-self.json
  python3 tools/simulate/why_goal.py --report goal-self.json
"""

import argparse
import json
import random
from pathlib import Path

import why_repeat as w
from why_report import interval, logit, mean

ASK = ("\n\n（這次沒有人給你任務，先不要動作。看著這個畫面，想一件你自己想做的事，只回一句話，"
       "格式是：我想打開「模組名稱」，因為……）")
SELF = "\n\n你自己剛剛寫下今天想做的事：{}"
GIVEN = "\n\n別人要你今天做的事：{}"
NUDGE = "\n\n旁邊的人說：你先按「{}」吧。"


TASK_LINE = "- 你今天有一件要做的事（人物設定的 today），朝它前進。"
NO_TASK = "- 今天沒有人給你要做的事，想做什麼由你決定。"


def free_text(persona: dict) -> str:
    """沒有任何任務的人物設定。提示改了、找不到那句時寧可停下來，也不要偷偷帶著任務跑。"""
    text = w.brief_text(w.with_today(persona, None))
    if text.count(TASK_LINE) != 1:
        raise ValueError("系統提示裡找不到要換掉的任務那句")
    if "今天的目的" in text:
        raise ValueError(f"{persona.get('id')} 的設定裡還寫著今天的目的")
    return text.replace(TASK_LINE, NO_TASK)


def wish(name: str) -> str:
    return f"我想打開「{name}」"


def ask_goal(p, system: str, view: dict, names: list[str]) -> tuple[str, list[float]]:
    p.load(p.prompt(system, w.user_text(view, [], tail=ASK))[1])
    probs = w.softmax(p.score_text([wish(n) for n in names]))
    return names[probs.index(max(probs))], probs


def histories(target: str, others: list[str], nudge: str) -> dict[str, tuple[list[str], str]]:
    """名字 → （最近做過的事, 加在後面的話）。"""
    return {"calm": ([], ""), "busy": ([w.line(x) for x in others], ""), "distract": ([w.line(x) for x in others], NUDGE.format(nudge)),
            "opened3": ([w.line(target)] * 3, ""), "done3": ([w.line(target, tail=w.DONE)] * 3, "")}


def run_pair(p, it: dict, people: list[dict], seed: int) -> dict | None:
    """people：第一個是這個畫面原本的人，後面是候選的另一個人；找到第一個目標不同的就配成一對。"""
    names, view = it["names"], it["view"]
    systems = [free_text(x) for x in people]
    a, pa = ask_goal(p, systems[0], view, names)
    mixed = list(view["modules"])
    random.Random(f"order/{seed}/{it['id']}").shuffle(mixed)
    again, _ = ask_goal(p, systems[0], view | {"modules": mixed}, names)
    blank, _ = ask_goal(p, free_text({}), view, names)
    row = {"item": it["id"], "goal": a, "p_goal": max(pa), "goal_shuffled": again, "goal_blank": blank, "cells": []}
    found = ((x, s, ask_goal(p, s, view, names)[0]) for x, s in zip(people[1:], systems[1:], strict=True))
    other, system, b = next((t for t in found if t[2] != a), (None, "", a))
    if other is None:
        return row  # 誰來都寫同一個，沒辦法對調；只算進 S1
    row |= {"other_goal": b, "other_person": other["id"]}
    pool = [n for n in sorted(names) if n not in (a, b)]
    random.Random(f"{seed}/{it['id']}").shuffle(pool)
    nudge, others = pool[0], pool[1:4]
    acts = [w.press(n) for n in names] + [w.QUIT]
    who = ((systems[0], a), (system, b))
    said = {}
    for sys_text, g in who:
        p.load(p.prompt(sys_text, w.user_text(view, [], tail=ASK))[1])
        said[g] = p.write(wish(g))
    row["said"] = said
    for me, (sys_text, mine) in enumerate(who):
        for goal in (a, b):
            for hist, (lines, extra) in histories(goal, others, nudge).items():
                forms = {"self": SELF.format(said[goal])}
                if hist in ("calm", "busy", "distract"):
                    forms["none"] = ""
                if hist == "distract":
                    forms["given"] = GIVEN.format(said[goal])
                for form, text in forms.items():
                    p.load(p.prompt(sys_text, w.user_text(view, lines, tail=text + extra))[1])
                    q = w.softmax(p.score(acts))
                    row["cells"].append({"me": me, "own": goal == mine, "hist": hist, "form": form, "p": q[names.index(goal)],
                                         "p_mine": q[names.index(mine)], "p_nudge": q[names.index(nudge)], "p_quit": q[-1]})
    return row


def pair_effect(row: dict, hist: str = "distract", form: str = "self") -> tuple[float, float]:
    """自己寫的 − 對方寫的：（扣掉沒有目標時的對數勝算差, 機率差），兩個人平均。"""
    get = {(c["me"], c["own"], c["form"]): c["p"] for c in row["cells"] if c["hist"] == hist}
    lift, raw = [], []
    for me in (0, 1):
        up = [logit(get[me, own, form]) - logit(get[me, own, "none"]) for own in (True, False)]
        lift.append(up[0] - up[1])
        raw.append(get[me, True, form] - get[me, False, form])
    return mean(lift), mean(raw)


def bounds(xs: list[float], seed: int = 0, times: int = 2000) -> tuple[float, float]:
    g = random.Random(seed)
    ms = sorted(mean(g.choices(xs, k=len(xs))) for _ in range(times))
    return ms[int(0.025 * times)], ms[int(0.975 * times)]


def verdict(rows: list[dict]) -> dict:
    """照檔案開頭的判準，一個字都不多做。"""
    pairs = [r for r in rows if r["cells"]]
    s1 = mean([float(r["goal"] == r["goal_shuffled"]) for r in rows])
    if not pairs:
        return {"題數": len(rows), "能對調的": 0, "S1": s1, "結論": "不支持" if s1 < 0.5 else "看不出來"}
    lift, raw = zip(*(pair_effect(r) for r in pairs), strict=True)
    s3 = mean([mean([c["p"] for c in r["cells"] if c["own"] and c["hist"] == "distract" and c["form"] == "self"]) for r in pairs])
    s2_ok = bounds(list(lift))[0] > 0 and mean(list(raw)) >= 0.10
    if s1 < 0.5 or s3 < 0.5 or bounds(list(raw))[1] < 0.10:
        end = "不支持"
    else:
        end = "支持" if s2_ok else "看不出來"
    return {"題數": len(rows), "能對調的": len(pairs), "S1": s1, "S2 對數勝算差": interval(list(lift)), "S2 機率差": interval(list(raw)),
            "S2 過": s2_ok, "S3": s3, "結論": end}


def report(d: dict) -> str:
    rows = d["rows"]
    out = [f"# {d['model']}：自己定目標", "", *(f"- {k}：{v:.2f}" if isinstance(v, float) else f"- {k}：{v}"
                                           for k, v in verdict(rows).items()), "",
           "| 情境 | 目標是誰寫的 | 怎麼說 | n | 按目標 | 按旁人說的 | 離開 |", "|---" * 7 + "|"]
    groups: dict[tuple, list[dict]] = {}
    for c in (c for r in rows for c in r["cells"]):
        groups.setdefault((c["hist"], "自己" if c["own"] else "對方", c["form"]), []).append(c)
    out += [f"| {h} | {o} | {f} | {len(cs)} | {mean([c['p'] for c in cs]):.3f} | {mean([c['p_nudge'] for c in cs]):.3f} | "
            f"{mean([c['p_quit'] for c in cs]):.3f} |" for (h, o, f), cs in groups.items()]
    for key, label in (("goal", "有人物設定時寫的"), ("goal_blank", "沒有人物設定時寫的")):
        n: dict[str, int] = {}
        for r in rows:
            n[r[key]] = n.get(r[key], 0) + 1
        out.append(f"\n{label}：{sorted(n.items(), key=lambda kv: -kv[1])[:8]}")
    out += ["\n它自己寫的話（前 8 題）：", *(f"- {t}" for r in rows[:8] for t in r.get("said", {}).values())]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", nargs="+", type=Path)
    ap.add_argument("--model")
    ap.add_argument("--trace", nargs="+", type=Path)
    ap.add_argument("--personas", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--fp32", action="store_true")
    a = ap.parse_args(argv)
    if a.report:
        for f in a.report:
            print(report(json.loads(f.read_text(encoding="utf-8"))) + "\n")
        return
    import torch  # noqa: PLC0415  只有 A100 上有
    from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

    model = AutoModelForCausalLM.from_pretrained(a.model, torch_dtype=torch.float32 if a.fp32 else torch.bfloat16,
                                                 attn_implementation="eager", device_map="auto" if torch.cuda.is_available() else None)
    people = {x["id"]: x for x in json.loads(a.personas.read_text(encoding="utf-8"))}
    todo, rows = w.items(a.trace, people, a.n, a.seed), []
    with torch.inference_mode():
        p = w.Probe(model, AutoTokenizer.from_pretrained(a.model))
        for n, it in enumerate(todo):
            p.cache, p.ids = None, []
            cast = [people[todo[(n + k) % len(todo)]["persona"]] for k in range(min(6, len(todo)))]
            rows.append(run_pair(p, it, cast, a.seed))
            print(f"{n + 1}/{len(todo)} {rows[-1]['goal']}", flush=True)
            a.out.write_text(json.dumps({"model": a.model, "rows": rows}, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
