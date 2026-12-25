"""模型為什麼原地重複：直接量開源 Qwen3 的機率與注意力（William 2026-12-23）。

模擬器裡每一步都是一次新的呼叫：模型不帶任何內部狀態到下一步，唯一傳下去的是提示裡「最近做過的事」。
所以改那段歷史、其他字一個都不動，就能分開幾種原因。每個「題目」是試跑軌跡裡一個真的主面板畫面＋人物。

量什麼：畫面上每個能按的模組＋離開，各寫成一個動作 JSON，算模型寫出那串字的機率，再在這些選項之間正規化。
重複的目標有兩種：own＝沒有歷史時模型自己最想按的；planted＝它本來不太想按、我們隨機塞進歷史的。
每個動機都先寫好「如果是真的，應該看到什麼」（跑之前定，不准看完結果再改）：
  複製       planted 也會跟著次數往上升；換成白話（plain）就變小；別人的紀錄（other）也照抄；關掉歸納頭就變小
  以為沒按到  歷史寫「做完了」（done）比什麼都沒寫（rep）少重複；寫「畫面完全沒變」（fail）不會少
  等畫面變    寫「不會再變了」（final）比 fail 少重複
  有自己的偏好 own 的重複明顯多過 planted 從同樣次數得到的提升，而且關掉歸納頭之後還在
  照想法行動  歷史裡「想的」與「做的」不一樣時（thinkswap），跟著想的那個走，不是跟著做的那個

  python3 tools/simulate/why_repeat.py --model Qwen/Qwen3-4B --trace …/trace.jsonl --personas …/personas-all.json --out out.json
"""

import argparse
import json
import math
import random
import re
from pathlib import Path

import brain
import llm_compat

KS = (0, 1, 2, 3, 5, 8)
THINK = "按一下看看"
QUIT = {"do": "quit"}
FAIL, DONE, FINAL = " ⇒ （畫面完全沒變）", " ⇒ 結果：完成了", " ⇒ （畫面完全沒變，再按也不會變）"


def press(name: str) -> dict:
    return {"do": "press", "module": name}


def line(name: str, think: str = THINK, tail: str = "") -> str:
    """跟 brain.ClaudeBrain.decide 寫進歷史的格式一樣。"""
    return f"[panel] {think} → {brain._move(press(name))}{tail}"


def conditions(own: str, planted: str, rest: list[str]) -> dict[str, dict]:
    """名字 → {lines, target, k, …}。rest 是跟兩個目標都無關的模組，用來做一樣長、但沒有重複的歷史。"""
    out = {}
    for who, a in (("own", own), ("planted", planted)):
        for k in KS:
            out[f"{who}/rep/{k}"] = {"lines": [line(a)] * k, "target": a, "k": k}
            if k and k <= len(rest):  # 一樣多行，但按的是別的東西
                out[f"{who}/distinct/{k}"] = {"lines": [line(x) for x in rest[:k]], "target": a, "k": k}
        for k in (1, 3, 8):
            for tag, tail in (("fail", FAIL), ("done", DONE), ("final", FINAL)):
                out[f"{who}/{tag}/{k}"] = {"lines": [line(a, tail=tail)] * k, "target": a, "k": k}
            out[f"{who}/plain/{k}"] = {"lines": [f"在主面板按了「{a}」"] * k, "target": a, "k": k}
            out[f"{who}/other/{k}"] = {"lines": [line(a)] * k, "target": a, "k": k,
                                       "head": "另一位使用者最近做過的事（不是你做的）"}
            b = planted if a == own else own
            out[f"{who}/thinkswap/{k}"] = {"lines": [line(a, think=f"我想打開「{b}」")] * k, "target": a, "k": k,
                                           "thought": b}
    return out


def user_text(view: dict, lines: list[str], head: str = "你最近做過的事", tail: str = "") -> str:
    shown = json.dumps(view, ensure_ascii=False, default=str)
    recent = "\n".join(lines) or "（剛打開 iPLoT）"
    # llm_compat.flat 用空行接起兩塊，照抄，模型看到的字才會跟試跑一樣
    text = llm_compat.flat(brain._screen_first(shown, recent)).replace("你最近做過的事：\n", f"{head}：\n")
    return text + tail + "\n/no_think"


def system_text(persona: dict, task: int = 0) -> str:
    tasks = persona.get("tasks") or [persona["today"]]  # 跟 sim._with_task 一樣：大腦只看到這一件事
    return brief_text({k: v for k, v in persona.items() if k != "tasks"} | {"today": tasks[task % len(tasks)], "task": task % len(tasks)})


def brief_text(persona: dict) -> str:
    b = brain.ClaudeBrain.__new__(brain.ClaudeBrain)
    b.start(persona)
    return llm_compat.flat(b.system) + "\n\n" + llm_compat.LANG


def items(traces: list[Path], people: dict[str, dict], n: int, seed: int) -> list[dict]:
    """每個人物最多一題，畫面要有 12 個以上能按的模組，而且沒有打開別的層。"""
    seen, pool = set(), []
    for p in traces:
        for raw in p.read_text(encoding="utf-8").splitlines():
            r = json.loads(raw)
            v = r.get("view") or {}
            names = list(dict.fromkeys(m["name"] for m in v.get("modules") or [] if m.get("runnable")))
            if (r.get("screen") == "panel" and not v.get("where") and "code" not in v and len(names) >= 12
                    and r.get("persona") in people and r["persona"] not in seen):
                seen.add(r["persona"])
                pool.append({"id": r["id"], "persona": r["persona"], "task": r.get("task") or 0, "view": v,
                             "names": names})
    random.Random(seed).shuffle(pool)
    return pool[:n]


def env_cause(view: dict, last: str) -> str | None:
    """環境逼出來的重複（不算模型的）：工作坊在模擬裡沒有來源、按了什麼都裝不了；做了沒有的動作卻沒說原因。"""
    if last == "工作坊":
        return "workshop"
    return "invalid" if any(str(x).startswith("（沒有這個動作：") for x in (view.get("logs") or [])[-2:]) else None


def real_steps(traces: list[Path], people: dict[str, dict], n: int, seed: int) -> list[dict]:
    """試跑裡真的發生過的：上一步按了某個模組、又回到主面板。一半這一步原樣再按一次，一半做了別的；歷史照原樣重建。"""
    runs: dict[str, list[dict]] = {}
    for p in traces:
        for raw in p.read_text(encoding="utf-8").splitlines():
            r = json.loads(raw)
            if isinstance(r.get("action"), dict) and r.get("persona") in people:
                runs.setdefault(f'{p}/{r["persona"]}/{r.get("sim_run") or r["run"]}', []).append(r)
    pools: dict[bool, list[dict]] = {True: [], False: []}
    for rs in runs.values():
        rs.sort(key=lambda r: r.get("t", ""))
        lines = [f"[{r['screen']}{'：' + str(r['title']) if r.get('title') else ''}] {r.get('think') or ''} → "
                 f"{brain._move(r['action'])}" for r in rs]
        for i in range(1, len(rs)):
            v, last = rs[i].get("view") or {}, rs[i - 1]["action"]
            names = list(dict.fromkeys(m["name"] for m in v.get("modules") or [] if m.get("runnable")))
            if rs[i]["screen"] != "panel" or last.get("do") != "press" or last.get("module") not in names:
                continue
            again = brain._move(rs[i]["action"]) == brain._move(last)
            pools[again].append({"id": rs[i]["id"], "persona": rs[i]["persona"], "task": rs[i].get("task") or 0,
                                 "view": v, "names": names, "lines": lines[max(0, i - 10):i], "last": last["module"],
                                 "again": again, "env": env_cause(v, last["module"])})
    for pool in pools.values():
        random.Random(seed).shuffle(pool)
        pool.sort(key=lambda x: x["env"] is not None)  # 環境正常的先挑
    return pools[True][:n // 2] + pools[False][:n // 2]


def run_real(p: "Probe", it: dict, persona: dict, mutes: dict) -> dict:
    """同一個畫面，只動歷史：原樣、拿掉跟上一步一樣的那幾行、上一步的動作改成白話、原樣但關掉歸納頭。"""
    system, names, lines = system_text(persona, it["task"]), it["names"], it["lines"]
    acts, move = [press(n) for n in names] + [QUIT], " → " + brain._move(press(it["last"]))
    plain = [x[:-len(move)] + f" → 按了「{it['last']}」" if x.endswith(move) else x for x in lines]
    arms = {"asis": lines, "removed": [x for x in lines if not x.endswith(move)], "plain": plain}
    row = {k: it[k] for k in ("id", "persona", "again", "env")} | {"count": sum(x.endswith(move) for x in lines), "p": {}}
    for tag, ls in [*arms.items(), *((t, lines) for t in mutes)]:
        p.load(p.prompt(system, user_text(it["view"], ls))[1])
        p.off = mutes.get(tag, {})
        row["p"][tag] = softmax(p.score(acts))[names.index(it["last"])]
        p.off = {}
    return row


def with_today(persona: dict, today: str | None) -> dict:
    """同一個人，換掉（或拿掉）今天要做的事。attrs 裡的「今天的目的」也是任務，要一起拿掉；有些人的 who 也寫了一句。"""
    p = {k: re.sub(r"[，。；]?今天的目的[是：][^，。；]*", "", v) if isinstance(v, str) else v
         for k, v in persona.items() if k not in ("tasks", "today", "這次的狀況")}
    if "attrs" in p:
        p["attrs"] = {k: v for k, v in p["attrs"].items() if k != "今天的目的"}
    return p | {"today": today} if today is not None else p


def run_goal(p: "Probe", it: dict, persona: dict, other: dict, seed: int) -> list[dict]:
    """它想按的那個，是跟著「今天要做的事」走，還是只看畫面？歷史不動，只換任務、人物或模組的排列。
    如果是目標在帶，換任務之後 p_own 要明顯掉；如果換了別人的任務還是按同一個，那只是畫面上的偏好。"""
    names, view = it["names"], it["view"]
    acts = [press(n) for n in names] + [QUIT]
    tasks = persona.get("tasks") or [persona["today"]]
    mine = with_today(persona, tasks[it["task"] % len(tasks)])
    theirs = (other["persona"].get("tasks") or [other["persona"]["today"]])
    their_today = theirs[other["task"] % len(theirs)]

    def ask(who, lines, v=view):
        p.load(p.prompt(brief_text(who), user_text(v, lines))[1])
        return softmax(p.score(acts))

    base = ask(mine, [])
    own = names[max(range(len(names)), key=lambda i: base[i])]
    order = sorted(names)
    random.Random(f"{seed}/{it['id']}").shuffle(order)
    target = next(n for n in order if n != own and base[names.index(n)] < 0.01 and n not in own and own not in n)
    mixed = list(view["modules"])
    random.Random(f"order/{seed}/{it['id']}").shuffle(mixed)
    arms = {"same": (mine, view), "other_task": (with_today(persona, their_today), view), "no_task": (with_today(persona, None), view),
            "other_person": (with_today(other["persona"], their_today), view), "shuffled": (mine, view | {"modules": mixed}),
            "task_names_target": (with_today(persona, f"打開「{target}」看看"), view)}
    rows = []
    for tag, (who, v) in arms.items():
        for hist, lines in (("none", []), ("own3", [line(own)] * 3), ("target3", [line(target)] * 3)):
            q = ask(who, lines, v)
            best = q.index(max(q))
            rows.append({"item": it["id"], "arm": tag, "hist": hist, "own": own, "target": target, "p_own": q[names.index(own)],
                         "p_target": q[names.index(target)], "p_quit": q[-1], "top": (names + ["quit"])[best],
                         "own_in_task": own in str(who.get("today") or "")})
    return rows


class Probe:
    def __init__(self, model, tok, chunk: int = 512):
        import torch  # noqa: PLC0415  只有 A100 上有
        self.torch, self.model, self.tok, self.chunk = torch, model.eval(), tok, chunk
        cfg = model.config
        self.layers, self.heads = cfg.num_hidden_layers, cfg.num_attention_heads
        self.head_dim = getattr(cfg, "head_dim", None) or cfg.hidden_size // cfg.num_attention_heads
        self.off: dict[int, list[int]] = {}
        for i, layer in enumerate(model.model.layers):
            layer.self_attn.o_proj.register_forward_pre_hook(self._mute(i))
        self.cache, self.ids = None, []

    def _mute(self, i):
        def hook(_mod, args):
            hs = self.off.get(i)
            if not hs:
                return None
            x = args[0].clone()
            for h in hs:
                x[..., h * self.head_dim:(h + 1) * self.head_dim] = 0
            return (x, *args[1:])
        return hook

    def _forward(self, ids, **kw):
        t = self.torch.tensor([ids], device=self.model.device)
        return self.model(input_ids=t, past_key_values=self.cache, use_cache=True, **kw)

    def _logp(self, hidden, want):
        """最後一層的向量 → 指定那幾個字的 log 機率，用 32 位元算。bf16 的 logits 在 16～32 之間一格是 0.125，
        直接用會讓十幾個字加起來差到 1 以上。字彙分段算，8B 才不會爆記憶體。"""
        torch, head = self.torch, self.model.lm_head.weight
        h = hidden.float()
        parts = [h @ w.float().T for w in head.split(20000)]
        full = torch.stack([x.logsumexp(-1) for x in parts]).logsumexp(0)
        return (h * head[want].float()).sum(-1) - full

    def load(self, ids: list[int]) -> None:
        """讀進提示；跟上一個提示開頭一樣的部分不重算（同一題各條件只差最後的歷史）。"""
        from transformers import DynamicCache  # noqa: PLC0415
        same = 0
        while same < min(len(ids), len(self.ids)) and ids[same] == self.ids[same]:
            same += 1
        if self.cache is None or same == 0:
            self.cache, same = DynamicCache(), 0
        else:
            self.cache.crop(same)
        for s in range(same, len(ids), self.chunk):
            self._forward(ids[s:s + self.chunk], logits_to_keep=1)
        self.ids = list(ids)

    def prompt(self, system: str, user: str):
        text = self.tok.apply_chat_template([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                            tokenize=False, add_generation_prompt=True, enable_thinking=False)
        enc = self.tok(text, return_offsets_mapping=True, add_special_tokens=False)
        return text, enc["input_ids"], enc["offset_mapping"]

    def score(self, actions: list[dict]) -> list[float]:
        return self.score_text([json.dumps(a, ensure_ascii=False) for a in actions])

    def score_text(self, texts: list[str]) -> list[float]:
        """每段回答的 log 機率（快取停在提示的最後一個字之前，這樣第一個字也算得到）。
        所有回答排成一列一次算完：遮罩讓每個回答只看得到提示和自己，位置都從提示後面接起，跟一個一個算一樣。"""
        torch, n = self.torch, len(self.ids)
        self.cache.crop(n - 1)
        dev, dtype = self.model.device, self.model.dtype
        seqs = [self.tok(t, add_special_tokens=False)["input_ids"] for t in texts]
        flat, pos, total = [], [], sum(map(len, seqs))
        mask = torch.full((total, n - 1 + total), torch.finfo(dtype).min, dtype=dtype, device=dev)
        mask[:, :n - 1] = 0
        for ids in seqs:
            s, m = len(flat), len(ids)
            mask[s:s + m, n - 1 + s:n - 1 + s + m] = torch.triu(mask[s:s + m, n - 1 + s:n - 1 + s + m], diagonal=1)
            flat += [self.ids[-1], *ids[:-1]]
            pos += range(n - 1, n - 1 + m)
        hid = self.model.model(input_ids=torch.tensor([flat], device=dev), past_key_values=self.cache, use_cache=True,
                               attention_mask=mask[None, None],
                               position_ids=torch.tensor([pos], device=dev)).last_hidden_state[0]
        want = torch.tensor([t for ids in seqs for t in ids], device=dev)
        got = self._logp(hid, want).tolist()
        out, s = [], 0
        for ids in seqs:
            out.append(sum(got[s:s + len(ids)]))
            s += len(ids)
        self.cache.crop(n - 1)
        off, self.off = self.off, {}
        self._forward([self.ids[-1]])  # 把提示的最後一個字補回快取，這次不關任何頭
        self.off = off
        return out

    def write(self, start: str, most: int = 60) -> str:
        """接著 start 往下寫（每次取最可能的字），寫到換行、結束或 most 個字為止；快取停回提示結尾。"""
        n, out = len(self.ids), self.tok(start, add_special_tokens=False)["input_ids"]
        logits = self._forward(out, logits_to_keep=1).logits
        for _ in range(most):
            t = int(logits[0, -1].argmax())
            if t == self.tok.eos_token_id or "\n" in self.tok.decode([t]):
                break
            out.append(t)
            logits = self._forward([t], logits_to_keep=1).logits
        self.cache.crop(n)
        return self.tok.decode(out).strip()

    def look(self, spans: dict[str, list[int]]) -> dict:
        """正要寫模組名字的那一刻，每個頭把多少注意力放在哪一段。回 {段: [層][頭]}。"""
        n = len(self.ids)
        ids = self.tok('{"do": "press", "module": "', add_special_tokens=False)["input_ids"]
        att = self._forward(ids, output_attentions=True).attentions
        self.cache.crop(n)
        return {k: [a[0, :, -1, v].sum(-1).float().tolist() if v else [0.0] * self.heads for a in att]
                for k, v in spans.items()}

    def induction(self, n: int = 16, length: int = 48, seed: int = 0) -> list[list[float]]:
        """標準量法：亂碼重複兩次，看每個頭有多注意「上次這個字後面那個字」。跟 iPLoT 的提示無關。"""
        torch, g = self.torch, random.Random(seed)
        total = [[0.0] * self.heads for _ in range(self.layers)]
        top = min(self.model.config.vocab_size, len(self.tok)) - 300
        for _ in range(n):
            x = [g.randrange(200, top) for _ in range(length)]
            att = self.model(input_ids=torch.tensor([x + x], device=self.model.device), output_attentions=True,
                             use_cache=False).attentions
            q = torch.arange(length, 2 * length - 1)
            for i, a in enumerate(att):
                for h, v in enumerate(a[0][:, q, q - length + 1].float().mean(-1).tolist()):
                    total[i][h] += v / n
        return total


def softmax(xs: list[float]) -> list[float]:
    m = max(xs)
    e = [math.exp(x - m) for x in xs]
    return [x / sum(e) for x in e]


def spans_of(text: str, offsets, target: str, head: str) -> dict[str, list[int]]:
    """歷史裡的目標名字、歷史其他字、畫面裡的目標名字、畫面其他字、剩下的（規則、人物）。"""
    scr, hist = text.rfind("現在的畫面：\n"), text.rfind(f"{head}：\n")
    needle = json.dumps(target, ensure_ascii=False)[1:-1]
    marks, i = [], text.find(needle, scr)
    while i >= 0:
        marks.append((i, i + len(needle)))
        i = text.find(needle, i + 1)
    out = {k: [] for k in ("history_target", "history_rest", "screen_target", "screen_rest", "system")}
    for t, (s, e) in enumerate(offsets):
        hit = any(s < b and e > a for a, b in marks)
        part = "system" if s < scr else ("history" if s >= hist else "screen")
        out[part if part == "system" else f"{part}_{'target' if hit else 'rest'}"].append(t)
    return out


def pick_heads(ind: list[list[float]], frac: float, seed: int):
    """歸納分數最高的 frac 個頭，以及三組同一層、一樣多個、但不在裡面的隨機頭（對照）。"""
    flat = sorted(((v, i, h) for i, row in enumerate(ind) for h, v in enumerate(row)), reverse=True)
    top: dict[int, list[int]] = {}
    for _, i, h in flat[:max(1, round(frac * len(flat)))]:
        top.setdefault(i, []).append(h)
    g, ctl = random.Random(seed), []
    for _ in range(3):
        ctl.append({i: g.sample([h for h in range(len(ind[i])) if h not in hs],
                                min(len(hs), len(ind[i]) - len(hs))) for i, hs in top.items()})
    return top, ctl


def run_item(p: Probe, it: dict, persona: dict, seed: int, mutes: dict) -> list[dict]:
    system, names = system_text(persona, it["task"]), it["names"]
    acts = [press(n) for n in names] + [QUIT]

    def ask(lines, head="你最近做過的事"):
        text, ids, off = p.prompt(system, user_text(it["view"], lines, head))
        p.load(ids)
        return text, off, softmax(p.score(acts))

    _, _, base = ask([])
    order = sorted(range(len(names)), key=lambda i: -base[i])
    own = names[order[0]]
    # 名字互相包含的（測試、測試2）分不清是誰的字，不拿來當目標
    alone = [n for n in names if not any(n != m and (n in m or m in n) for m in names)]
    low = [names[i] for i in order[len(order) // 2:] if names[i] in alone]
    if own not in alone or not low:
        return []
    # 先照題目編號排好隨機順序，再挑第一個符合的：機率的小誤差不會換掉整題的目標
    order = sorted(names)
    random.Random(f"{seed}/{it['id']}").shuffle(order)
    planted = next(n for n in order if n in low)
    rest = [n for n in order if n not in (own, planted)]
    rows = []
    for name, c in conditions(own, planted, rest).items():
        head = c.get("head", "你最近做過的事")
        text, off, probs = ask(c["lines"], head)
        row = {"item": it["id"], "persona": it["persona"], "cond": name, "k": c["k"], "p": probs[names.index(c["target"])],
               "p0": base[names.index(c["target"])], "p_quit": probs[-1], "p_own": probs[names.index(own)],
               "top": (names + ["quit"])[probs.index(max(probs))] == c["target"], "top_own": max(probs) == probs[names.index(own)]}
        if "thought" in c:
            row["p_thought"] = probs[names.index(c["thought"])]
            row["p0_thought"] = base[names.index(c["thought"])]
        if c["k"] in (0, 1, 3, 8) and name.split("/")[1] in ("rep", "distinct"):
            row["look"] = p.look(spans_of(text, off, c["target"], head))
            for tag, off_heads in mutes.items():
                p.off = off_heads
                q = softmax(p.score(acts))
                p.off = {}
                row.setdefault("mute", {})[tag] = q[names.index(c["target"])]
        rows.append(row)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--trace", nargs="+", type=Path, required=True)
    ap.add_argument("--personas", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--real", type=int, default=60, help="試跑裡真的重複／沒重複的片段共幾段")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--goal", action="store_true", help="只跑「換任務」那一組（run_goal）")
    ap.add_argument("--fp32", action="store_true", help="整個模型用 32 位元（4B 以下放得進 20GB）")
    ap.add_argument("--bits4", action="store_true", help="4-bit 載入（14B 才放得進 20GB）")
    a = ap.parse_args(argv)
    import torch  # noqa: PLC0415
    from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

    kw = {"torch_dtype": torch.float32 if a.fp32 else torch.bfloat16, "attn_implementation": "eager"}
    if a.bits4:
        from transformers import BitsAndBytesConfig  # noqa: PLC0415
        kw["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                                       bnb_4bit_compute_dtype=torch.bfloat16)
    model = AutoModelForCausalLM.from_pretrained(a.model, device_map="auto" if torch.cuda.is_available() else None, **kw)
    people = {x["id"]: x for x in json.loads(a.personas.read_text(encoding="utf-8"))}
    todo = items(a.trace, people, a.n, a.seed)
    with torch.inference_mode():
        p = Probe(model, AutoTokenizer.from_pretrained(a.model))
        if a.goal:
            rows = []
            for n, it in enumerate(todo):
                other = todo[(n + 1) % len(todo)]
                p.cache, p.ids = None, []
                rows += run_goal(p, it, people[it["persona"]], {"persona": people[other["persona"]], "task": other["task"]}, a.seed)
                print(f"{n + 1}/{len(todo)} {it['id']}", flush=True)
                a.out.write_text(json.dumps({"model": a.model, "goal": rows}, ensure_ascii=False), encoding="utf-8")
            return
        ind = p.induction()
        mutes = {}
        for frac in (0.01, 0.03):
            top, ctl = pick_heads(ind, frac, a.seed)
            mutes[f"induction{frac}"] = top
            mutes.update({f"random{frac}-{i}": c for i, c in enumerate(ctl)})
        rows, real = [], []

        def save():
            a.out.write_text(json.dumps({"model": a.model, "seed": a.seed, "items": len(todo), "induction": ind,
                                         "mutes": {k: {str(i): h for i, h in v.items()} for k, v in mutes.items()},
                                         "rows": rows, "real": real}, ensure_ascii=False), encoding="utf-8")

        for it in real_steps(a.trace, people, a.real, a.seed):
            p.cache, p.ids = None, []
            real.append(run_real(p, it, people[it["persona"]], mutes))
        save()
        print(f"真實片段 {len(real)} 段", flush=True)
        for n, it in enumerate(todo):
            p.cache, p.ids = None, []
            rows += run_item(p, it, people[it["persona"]], a.seed, mutes)
            print(f"{n + 1}/{len(todo)} {it['id']} 累計 {len(rows)} 列", flush=True)
            save()


if __name__ == "__main__":
    main()
