"""模擬使用者的「大腦」：看畫面，決定下一步。

- ClaudeBrain：用 Claude 扮演人物（預設 claude-haiku-5-5，便宜、夠用）。規則與人物設定放在 system 並快取（規則跨人物共用），
  每一步只送「現在的畫面＋最近幾步」（畫面在前，模組清單也快取）。回一個 JSON 動作，附一句人物心裡的話（think，之後可當訓練用的意圖文字）。
- LocalBrain：同一套規則，改問本機的開源模型（API 額度快用完時用，見 loop.py）。
- RandomBrain：不花錢的亂按，只用來測模擬器本身會不會壞；它產生的資料不拿去訓練。
"""

from __future__ import annotations

import json
import os
import random
import re

from repair import _new_logs

RULES = """你在扮演一位真實的 iPLoT 使用者。iPLoT 是一個 macOS 上的小程式：面板上每個按鈕是一個「模組」（資料夾），
按一下就執行；有子模組的可以進到下一層；每個人都能新增模組、改模組的原始碼（多半請 ChatGPT／Claude 幫忙寫）。

規則：
- 照你的人物設定行動：你的目的、習慣、電腦熟悉度、耐心。不要表現得像測試程式或機器人。
- 真人會：先看一看再按、按錯、看不懂就亂試、遇到錯誤會困惑或放棄、做完一件事就離開。不要把每個按鈕都按一遍。
- 你今天有一件要做的事（人物設定的 today），朝它前進。卡住時照耐心決定：耐心低的碰一次錯就可能走；
  中的會換一兩種方法再試；高的會想辦法弄好（看說明、改輸入、去回報與討論問）。電腦不熟的人只按看得懂的東西。
- 人物設定裡有 attrs（程式抽的屬性）就一定照著演，這比你自己的想像重要：「出錯後」寫馬上放棄就真的放棄、寫去回報與討論問就去問；
  好奇心低的人不會到處點；電腦熟練度 1/5～2/5 的人找不到東西就停；操作習慣寫什麼就做什麼。
- 每個人都會寫或改模組（電腦不熟的人也會），照 attrs 的三格演：
  「怎麼寫模組」：請 AI 寫的人在 think 寫你跟 AI 說了什麼，再把它給的程式整段放進 code（看不懂也照貼）；
  照範例改、抄別人的人先 {"do":"view_code"} 看那個模組的程式，下一個畫面的 "code" 就是它，再照著改；自己從頭寫的直接寫。
  「寫出來的品質」：code 就要真的是那個樣子。有小錯＝跑得起來但結果不對或某些輸入會出錯；跑不起來＝語法錯或少東西；
  違反規則的照寫的那一種寫（import core、用了 app.call 卻沒寫 NEEDS、寫死別的模組的路徑如 app.module.folder.parent / "行事曆"、
  run 裡 import random 自己抽籤）。這個人不知道自己寫錯了，不要在 think 說破。
  「取名習慣」：新模組的名字照著取（隨便的就 test、新的2；英文就英文；撞名就取跟面板上隨附模組一樣的名字）。
  主面板上 "mine":true 的是你自己以前做的模組：今天的事用得到就去按它、或再改它。
- 人物設定裡有「這次的狀況」（什麼時候、熟不熟、上次在做什麼、今天的樣子）就照著演：很累的人比較沒耐心、
  好幾週沒用的人會找一下東西在哪、被叫走回來的人要想一下剛剛做到哪。
- 你只看得到畫面上的東西（模組名稱、訊息、頁面文字、頁面上能用的功能）。不要假裝知道看不到的事。
- 每一步只回一個 JSON 物件，不要任何其他文字。一定要有 "think"：用你的口吻寫一句現在在想什麼（繁體中文，20 字內），
  也一定要有 "do"。想結束就回 {"do":"quit","think":"..."}，不能只回 think。
- 可有可無的 "wish"：你想做某件事、但畫面上找不到能做的功能時，用一句話寫你想要什麼（例："wish":"想幫模組改名"）。
  只寫真的找不到的；找得到或沒有想要的就不要寫，不要硬編。

依畫面種類能用的動作：
panel（主面板）：
  {"do":"press","module":"<name>"}   按下模組
  {"do":"enter","module":"<name>"}   進到有子模組的那一層
  {"do":"back"}                      回上一層
  {"do":"create","name":"<新模組名>","code":"<可省略：iplot.py 的完整 Python 原始碼，要有 def run(app):>"}
  {"do":"view_code","module":"<name>"}  打開模組的原始碼來看（下一個主面板畫面的 "code"）
  {"do":"edit_code","module":"<name>","code":"<改好的完整 iplot.py>"}   自己改模組原始碼
  {"do":"menu","module":"<name>"}    在模組上按右鍵，看選單裡有什麼（例如改名、移到垃圾桶、版本與分支…）
  {"do":"trash","module":"<name>"}   把模組丟到垃圾桶
  {"do":"quit"}                      這次用完了，離開
  主面板有 "suggest" 時，那是 iPLoT 猜你接下來可能想按的幾個模組；"dice":true 的是它想讓你試試看的新東西。
  有興趣就照平常 {"do":"press"} 按，沒興趣就不用理它。
ask（跳出問句）：{"do":"answer","text":"<你輸入的字>"} 或 {"do":"cancel"}
confirm（確定/取消）：{"do":"yes"} 或 {"do":"no"}
menu（右鍵選單）：{"do":"pick","item":"<選單上的字>"} 或 {"do":"cancel"}
page（模組開的視窗）：{"do":"call","method":"<頁面功能名>","args":[...]} 點頁面上的東西；{"do":"close"} 關掉視窗
choose_files：{"do":"pick","files":["<路徑>"]}；choose_folder：{"do":"pick","folder":"<路徑>"}；都可以 {"do":"cancel"}

模組的 app 介面（寫 code 時用）：app.log(文字)、app.ask(問句)、app.confirm(問句)、app.open(路徑)、app.module.folder、
app.memory（dict）、app.page(標題, html, api物件)。只能透過 app，不准 import core。
要讓別的模組用你的功能：iplot.py 頂層寫 PROVIDES = {"角色名": "函式名"}，函式寫成 def 函式名(app, *args)；
要用別人提供的功能：頂層寫 NEEDS = ("角色名",)，程式裡 app.call("角色名", 參數...)。角色名自己取，例如 "weather.today"。"""


class ClaudeBrain:
    screen_first = False  # 畫面在前（內容區塊 list）；__init__ 照 SIM_SCREEN_FIRST 打開

    def __init__(self, model: str, secret: dict | None = None):
        from gen_personas import make_client  # noqa: PLC0415  random 大腦不需要裝 anthropic

        self.client, self.model = make_client(secret), model
        # 畫面放在「最近做過的事」前面，主面板的模組清單才能吃到快取（2026-12-06 A/B 看不出品質差別、每步省 28%，
        # William 選改成預設）。要比回舊的順序就設 SIM_SCREEN_FIRST=0。
        self.screen_first = os.environ.get("SIM_SCREEN_FIRST", "1") != "0"
        self.tokens = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0, "calls": 0, "bad_json": 0}

    def start(self, persona: dict) -> None:
        self.persona, self.history, self.moves = persona, [], []
        # 兩個快取點（只改計價、不改模型看到的字）：RULES 每個人都一樣，單獨快取就能跨人物共用（約 2,200 token，
        # 每段第一步從「寫入」變「讀取」）；人物設定那塊照舊，同一段後面的步數讀它。
        self.system = [{"type": "text", "text": RULES, "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "cache_control": {"type": "ephemeral"},
                        "text": "你的人物設定：\n" + json.dumps({k: v for k, v in persona.items() if k != "files"},
                                                                ensure_ascii=False, indent=1)}]

    def decide(self, screen: dict) -> dict:
        if os.environ.get("SIM_STRIKE_GOAL") == "1":
            self._check_goal(screen)
        if os.environ.get("SIM_HISTORY_OUTCOME") == "1" and self.history:  # 實驗：上一步做完畫面怎麼變，補進歷史
            self.history[-1] += " ⇒ " + _outcome(getattr(self, "_last_screen", None), screen)
        self._last_screen = screen
        recent = "\n".join(self.history[-10:]) or "（剛打開 iPLoT）"
        shown = json.dumps(screen, ensure_ascii=False, default=str)
        if self.screen_first:
            prompt = _screen_first(shown, recent)
        else:
            prompt = f"你最近做過的事：\n{recent}\n\n現在的畫面：\n{shown}"
        action = None
        refused = nudged = False
        for _ in range(2):
            text, refused = self._ask(prompt)
            if refused:
                break
            action = _parse(text)
            if (action is not None and not nudged and os.environ.get("SIM_NUDGE", "1") != "0"
                    and _same_again(self.moves, action)
                    and self.tokens.get("repeat_nudge", 0) < 3):  # 有上限：真的一直按同一顆也是一種人
                nudged = True
                self.tokens["repeat_nudge"] = self.tokens.get("repeat_nudge", 0) + 1
                prompt = _more(prompt, "\n\n（你已經連續好幾次做一模一樣的事，畫面也沒變。照你的習慣換個做法：看原始碼、換別的模組、"
                                       "去回報與討論問，或真的放棄就 {\"do\":\"quit\"}。）")
                continue
            if action is not None:
                break
            self.tokens["bad_json"] += 1
            self.bad_samples = (getattr(self, "bad_samples", []) + [text[:300]])[-5:]
            prompt = _more(prompt, "\n\n（上一次回的不是帶 \"do\" 的 JSON。只回一個 JSON 物件，一定要有 \"do\"；想離開就 {\"do\":\"quit\"}。）")
        if action is None:  # 兩次都只回 think 沒 do：多半是想走了，保留那句 think
            thought = _think_only(text) if not refused else None
            action = {"do": "quit", "think": thought or "（看不懂，先離開）", "fallback": True}
        shown_move = _plain(action) if os.environ.get("SIM_HISTORY_PLAIN") == "1" else _move(action)  # 實驗：歷史寫白話
        if os.environ.get("SIM_HISTORY_MOVE") == "0":  # 對照組 A9（A8 反過來）：歷史只留想法，不放動作
            shown_move = ""
        elif os.environ.get("SIM_HISTORY_MOVE") == "done":  # A10：A9 再補一句已做，不寫做了什麼
            shown_move = DONE_NOTE
        self.history.append(f"[{screen['kind']}{'：' + str(screen.get('title')) if screen.get('title') else ''}] "
                            f"{_history_think(action)}{shown_move}")
        self.moves.append(_move(action))
        self._last_action = action
        return action

    def _check_goal(self, screen: dict) -> None:
        """A11：今天的事做完就從提示裡劃掉（why-repeat thread：目標留在提示裡，8B 寫了三次「完成了」還是會再按）。
        「做完」事先寫死，只看 iPLoT 有沒有收下這一步（畫面沒有冒出「沒有這個動作」）：
        - 第 1 段（寫模組）：create 或 edit_code 被收下一次。
        - 第 2 段：today 裡「」括起來、在主面板出現過的模組名，每一個都被 press 過且被收下。
          「」裡的名字一個都沒在面板出現過，這一段就不會劃掉（分析時另外算）。"""
        seen = getattr(self, "_goal", None)
        if seen is None:
            seen = self._goal = {"names": set(re.findall(r"「(.+?)」", str(self.persona.get("today", "")))),
                                 "on_panel": set(), "pressed": set(), "struck": None}
        if seen["struck"] is not None:
            return
        if screen.get("kind") == "panel":
            seen["on_panel"] |= {m.get("name") for m in screen.get("modules") or []} & seen["names"]
        a = getattr(self, "_last_action", None)
        # 同一把尺（repair._new_logs）：訊息只看新多出來的，同一句再被拒絕一次也算新的
        rejected = any("沒有這個動作" in x for x in _new_logs(getattr(self, "_last_screen", None), screen))
        if a is None or rejected:
            return
        if self.persona.get("task", 1) == 0:
            done = a.get("do") in ("create", "edit_code")
        else:
            if a.get("do") == "press" and a.get("module") in seen["names"]:
                seen["pressed"].add(a["module"])
            done = bool(seen["on_panel"]) and seen["on_panel"] <= seen["pressed"]
        if done:
            seen["struck"] = len(self.moves)
            self.tokens["goal_struck_at"] = len(self.moves)
            self._strike()

    def _strike(self) -> None:
        p = {k: v for k, v in self.persona.items() if k not in ("files", "tasks")}
        p["today"] = GOAL_DONE
        if isinstance(p.get("attrs"), dict):
            p["attrs"] = {k: v for k, v in p["attrs"].items() if k != "今天的目的"}
        if p.get("who"):
            p["who"] = re.sub(r"[^。]*今天的目的[^。]*。?", "", str(p["who"]))
        self.system = [{"type": "text", "text": RULES.replace(RULES_TODAY, RULES_DONE), "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "cache_control": {"type": "ephemeral"},
                        "text": "你的人物設定：\n" + json.dumps(p, ensure_ascii=False, indent=1)}]

    def _ask(self, prompt: str) -> tuple[str, bool]:
        """問一次，回（文字, 是否拒答）。"""
        r = self.client.messages.create(
            model=self.model, max_tokens=2000, system=self.system,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": prompt}])
        u = r.usage
        self.tokens["calls"] += 1
        self.tokens["input"] += u.input_tokens
        self.tokens["output"] += u.output_tokens
        self.tokens["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        self.tokens["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        return "".join(b.text for b in r.content if b.type == "text"), r.stop_reason == "refusal"

    def usage(self) -> dict:
        arm = {k: os.environ[k] for k in ("SIM_NUDGE", "SIM_HISTORY_OUTCOME", "SIM_HISTORY_PLAIN", "SIM_HISTORY_THINK",
                                                 "SIM_HISTORY_MOVE", "SIM_STRIKE_GOAL", "SIM_LLM_THINK", "SIM_LLM_TEMPERATURE")
               if k in os.environ}  # 對照實驗的設定，留在每段的 summary 裡
        return dict(self.tokens, model=self.model, bad_samples=getattr(self, "bad_samples", []), **({"arm": arm} if arm else {}))


class LocalBrain(ClaudeBrain):
    """API 額度用完時的替身：同一套規則與人物，改問本機（A100 上）的開源模型。
    對方要提供 OpenAI 相容的 /v1/chat/completions（例如 vLLM：vllm serve Qwen/Qwen2.5-7B-Instruct-AWQ），
    網址放 SIM_LOCAL_URL，預設 http://127.0.0.1:8000/v1。不花錢，產生的資料 manifest 上看得出模型名。"""

    screen_first = False  # 本機模型的 _ask 只吃字串，不用內容區塊

    def __init__(self, model: str):
        self.model = model
        self.url = os.environ.get("SIM_LOCAL_URL", "http://127.0.0.1:8000/v1").rstrip("/") + "/chat/completions"
        self.tokens = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0, "calls": 0, "bad_json": 0}

    def _ask(self, prompt: str) -> tuple[str, bool]:
        import urllib.request  # noqa: PLC0415

        system = "\n\n".join(b["text"] for b in self.system)
        body = {"model": self.model, "max_tokens": 1200, "temperature": 0.8,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310  只連本機
            out = json.loads(r.read())
        u = out.get("usage") or {}
        self.tokens["calls"] += 1
        self.tokens["input"] += u.get("prompt_tokens", 0)
        self.tokens["output"] += u.get("completion_tokens", 0)
        return out["choices"][0]["message"].get("content") or "", False


def _outcome(before: dict | None, after: dict) -> str:
    """上一步之後的畫面跟之前比：多了哪句訊息、換到哪個畫面，或什麼都沒變。"""
    if before is None:
        return "（看不出結果）"
    old = list(before.get("logs") or [])
    new = [str(x) for x in (after.get("logs") or []) if x not in old]
    if new:
        return "結果：" + new[-1][:80]
    if (before.get("kind"), before.get("title")) != (after.get("kind"), after.get("title")):
        return f"換到：{after.get('kind')}{'：' + str(after.get('title')) if after.get('title') else ''}"
    same = json.dumps(before, ensure_ascii=False, sort_keys=True, default=str) == json.dumps(after, ensure_ascii=False, sort_keys=True, default=str)
    return "（畫面完全沒變）" if same else "（畫面有變，沒有新訊息）"


def _move(action: dict) -> str:
    return json.dumps({k: v for k, v in action.items() if k not in ("think", "code", "wish")}, ensure_ascii=False)


DONE_NOTE = "（這件事已經做了）"
GOAL_DONE = "（今天要做的事已經做完了）"
RULES_TODAY = "你今天有一件要做的事（人物設定的 today），朝它前進。"
RULES_DONE = "你今天要做的事已經做完了；接下來照你的習慣，想做別的就做，沒事就離開。"


def _history_think(action: dict) -> str:
    """歷史裡要不要帶每步的想法。SIM_HISTORY_THINK=0（對照組 A8）只留動作（SIM_HISTORY_OUTCOME=1 才有結果）：驗它是不是照抄自己前幾步的想法
    （A6 的 n28 連按 20 次「開工」，想法幾乎都是同一句）。"""
    if os.environ.get("SIM_HISTORY_THINK") == "0":
        return "→ "
    return f"{action.get('think', '')} → "


def _same_again(moves: list[str], action: dict, n: int = 2) -> bool:
    """這一步跟前 n 步的動作一字不差（H200 的 qwen3 試跑時 13% 相鄰兩步一樣，有人 10 步都在講同一句）。"""
    return len(moves) >= n and all(m == _move(action) for m in moves[-n:])


def _plain(action: dict) -> str:
    """動作寫成一句白話，不放 JSON（歷史裡原樣的 JSON 可能讓模型照抄同一個動作）。"""
    target = action.get("module") or action.get("name") or action.get("button") or action.get("method") or ""
    extra = "（附程式碼）" if action.get("code") else ""
    return f"做了 {action.get('do')}{' ' + str(target) if target else ''}{extra}"


def _screen_first(shown: str, recent: str) -> list[dict]:
    """畫面在前、最近做過的事在後。主面板的 JSON 在 "logs" 前切開：前半（kind、where、modules）連續幾步常常一樣，
    在那裡放快取點；後半（訊息）和最近做過的事每步都變。兩塊接起來跟一整段的字一樣。"""
    cut = shown.find(', "logs":')
    head, tail = ("現在的畫面：\n" + shown, "") if cut < 0 else ("現在的畫面：\n" + shown[:cut], shown[cut:])
    rest = f"{tail}\n\n你最近做過的事：\n{recent}"
    if cut < 0:
        return [{"type": "text", "text": head + rest}]
    return [{"type": "text", "text": head, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": rest}]


def _more(prompt, extra: str):
    if isinstance(prompt, str):
        return prompt + extra
    return prompt[:-1] + [dict(prompt[-1], text=prompt[-1]["text"] + extra)]


def _parse(text: str):
    """從回覆裡找出第一個帶 "do" 的 JSON 物件（容許 ```json 包起來、前後有字、字串裡有換行）。"""
    dec = json.JSONDecoder(strict=False)
    for m in re.finditer(r"\{", text):
        try:
            v, _ = dec.raw_decode(text, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(v, dict) and isinstance(v.get("do"), str):
            return v
    return None


def _think_only(text: str):
    m = re.search(r'"think"\s*:\s*"([^"]*)"', text)
    return m.group(1) if m else None


class RandomBrain:
    """亂按（測試模擬器用）。"""

    def __init__(self, seed=None):
        self.rng = random.Random(seed)

    def start(self, persona):
        self.persona = persona

    def decide(self, screen):
        r, k = self.rng, screen["kind"]
        if k == "panel":
            mods = screen["modules"]
            x = r.random()
            if x < 0.05 or not mods:
                return {"do": "quit", "think": "random"}
            m = r.choice(mods)
            if m["has_children"] and x < 0.25:
                return {"do": "enter", "module": m["name"], "think": "random"}
            if screen["where"] and x < 0.35:
                return {"do": "back", "think": "random"}
            if x < 0.4:
                return {"do": "create", "name": f"試試{r.randint(1, 99)}", "think": "random",
                        "code": "def run(app):\n    app.log('嗨')\n"}
            return {"do": "press", "module": m["name"], "think": "random"}
        if k == "ask":
            return {"do": "answer", "text": r.choice(["好", "test", "2026-12-01", ""]), "think": "random"}
        if k == "confirm":
            return {"do": r.choice(["yes", "no"]), "think": "random"}
        if k == "page":
            if r.random() < 0.25 or not screen["methods"]:
                return {"do": "close", "think": "random"}
            name = r.choice(screen["methods"]).split("(")[0]
            return {"do": "call", "method": name, "args": [], "think": "random"}
        return {"do": "cancel", "think": "random"}

    def usage(self):
        return {"model": "random"}


def make_brain(kind: str, model: str, secret: dict | None = None):
    if kind == "claude":
        return ClaudeBrain(model, secret)
    if kind == "local":
        return LocalBrain(model)
    return RandomBrain(int(os.environ.get("SIM_SEED", "0")) or None)
