"""讓模擬資料多樣：同一個人物每次來的狀況不同，使用中也會碰到意外（每天一批用，daily.py）。

一次 session 抽一組「這次的狀況」（全部由 seed 決定，重跑得出同一組）：
- 樣子：平常、好奇亂點、手快常按錯再回頭、中途被打斷。
- 哪一天：星期幾、幾點、心情、多久沒用、上次在做什麼（同一人物不同天的變化）。
- 意外：某個模組第一次按會壞掉、用到一半多出一個新模組。

人物看得到的部分（樣子、哪一天）放進人物設定的「這次的狀況」；按錯和意外是模擬器真的做的，
trace 記一筆 screen="variety"（沒有畫面和動作，to_train.py 不會拿它當題目），之後看得出哪幾步受了影響。
時間只寫在人物設定裡，沙盒的時鐘沒有改（模組看到的還是真的現在）。
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

STYLES = [  # (名字, 權重, 給人物看的話)
    ("平常", 4, ""),
    ("好奇", 2, "今天你比較好奇：看到沒用過的模組會點進去看看、也會按右鍵看選單，不一定照最短的路做完今天的事。"),
    ("手快", 2, "今天你手比較快、常按錯；按錯了會發現，再回頭找對的。"),
    ("被打斷", 2, "今天很忙，用到一半可能會被叫走；回來時要想一下剛剛做到哪。"),
]
WHEN = ["星期一早上八點半，趕著開會前", "星期二下午兩點，剛吃飽有點睏", "星期三晚上九點，在家", "星期四上午十點，在研究室",
        "星期五晚上十一點，很累", "星期六中午，有空慢慢弄", "星期日晚上，明天要交東西", "期末考前一週的深夜，很焦慮",
        "開學第一週的早上，事情很多"]
FAMILIAR = ["第一次打開 iPLoT", "上禮拜才第一次用", "用了一個月，大概知道東西在哪", "好幾週沒用，忘了東西放在哪",
            "每天都在用"]
FAILS = ["連不上伺服器（逾時），請稍後再試。", "找不到設定檔，可能被移走了。", "讀檔時發生錯誤：檔案正在被別的程式使用。",
         "記憶體不足，執行到一半停下來了。"]
# 用到一半出現的新模組：(名字, 一句說明, run 印出來的字)。像是同事幫忙裝的、或從工作坊自己更新進來的
NEW_MODULES = [
    ("番茄鐘", "25 分鐘專心計時", "開始計時 25 分鐘，時間到會提醒你。"),
    ("影印額度", "查這學期還剩多少影印張數", "這學期還剩 312 張。"),
    ("論文格式檢查", "檢查論文的邊界、字型和參考文獻格式", "請先選一個 Word 或 PDF 檔。"),
    ("訂便當", "研究室中午訂便當登記", "今天的便當：排骨、雞腿、素食。登記到 11 點。"),
    ("實驗室值日生", "看這週誰值日", "這週值日：小陳（倒垃圾、關冷氣）。"),
    ("借儀器", "登記借用研究室的儀器", "目前可以借：投影機、示波器 2 台。"),
]
RUN = re.compile(r"^def run\(", re.M)
MARK = "# ── 模擬：這一次第一次按會壞掉"  # 已經接過的不再接（--keep-home 下一段沿用同一個資料夾）
FAIL_PATCH = '''

# ── 模擬：這一次第一次按會壞掉（variety.py 加的，只在沙盒裡）──
_sim_real_run = run


def run(app):
    import pathlib
    flag = pathlib.Path(app.module.folder) / ".local" / "sim-failed-once"
    if not flag.exists():
        flag.parent.mkdir(exist_ok=True)
        flag.write_text("1")
        raise RuntimeError({msg!r})
    return _sim_real_run(app)
'''


class Variety:
    def __init__(self, seed: int, persona: dict, steps: int):
        self.rng = r = random.Random(seed)
        self.seed = seed
        self.style = from_attrs(persona.get("attrs") or {}, r) or r.choices([s[0] for s in STYLES],
                                                                             weights=[s[1] for s in STYLES])[0]
        others = [t for t in (persona.get("tasks") or []) if t != persona.get("today")]
        self.situation = {"什麼時候": r.choice(WHEN), "熟不熟": r.choice(FAMILIAR)}
        if others and r.random() < 0.5:
            self.situation["上次用的時候在做"] = r.choice(others)
        hint = dict(STYLES_TEXT)[self.style]
        if hint:
            self.situation["今天的樣子"] = hint
        self.slip_rate = 0.2 if self.style == "手快" else 0.03
        self.interrupt_at = r.randint(3, max(4, steps // 2)) if self.style == "被打斷" or r.random() < 0.1 else None
        self.fail = r.random() < 0.3
        self.new_at = r.randint(2, max(3, steps // 2)) if r.random() < 0.3 else None
        self.done: set[str] = set()

    def describe(self) -> dict:
        """記在 summary 與事件 tags：之後能照狀況分組看。"""
        return {"seed": self.seed, "style": self.style, "fail": self.fail, "new_at": self.new_at,
                "interrupt_at": self.interrupt_at, **self.situation}

    def persona(self, persona: dict) -> dict:
        return dict(persona, **{"這次的狀況": self.situation})

    def break_one(self, home: Path, rec) -> None:
        """挑一個隨附、可以按的最上層模組，讓它這次第一次按就出錯（只改沙盒裡那一份）。"""
        if not self.fail:
            return
        cands = sorted(p for p in (home / "modules").glob("*/iplot.py")
                       if own(p, home) and p.parent.name not in getattr(rec, "own", ()) and MARK not in p.read_text(
                           encoding="utf-8", errors="replace") and RUN.search(p.read_text(encoding="utf-8", errors="replace")) and p.parent.name != "核心")
        if not cands:
            return
        f = self.rng.choice(cands)
        msg = self.rng.choice(FAILS)
        f.write_text(f.read_text(encoding="utf-8") + FAIL_PATCH.format(msg=msg), encoding="utf-8")
        rec.step(screen="variety", what="fail", module=f.parent.name, message=msg)

    def tick(self, core, view, rec, home: Path, used: int) -> None:
        """每一步之前：到了就讓人物被叫走、或多出一個新模組。"""
        if self.interrupt_at is not None and used >= self.interrupt_at and "interrupt" not in self.done:
            self.done.add("interrupt")
            mins = self.rng.choice([5, 15, 30, 60, 120])
            view.logs.append(f"（你被叫走了，過了大約 {mins} 分鐘才回到電腦前）")
            rec.step(screen="variety", what="interrupt", minutes=mins, at=used)
        if self.new_at is not None and used >= self.new_at and "new" not in self.done:
            self.done.add("new")
            name, desc, out = self.rng.choice(NEW_MODULES)
            folder = home / "modules" / name
            if folder.exists() or not own(folder.parent, home):
                return
            folder.mkdir()
            (folder / "iplot.py").write_text(f'"""{desc}"""\n\n\ndef run(app):\n    app.log({out!r})\n', encoding="utf-8")
            told = self.rng.random() < 0.5
            if told:
                view.logs.append(f"（同事幫你裝了一個新模組：{name}）")
            rec.step(screen="variety", what="new_module", module=name, told=told, at=used)
            core.rescan()

    def slip(self, mods: list, target, rec):
        """手滑：按到旁邊那一個。回真的被按到的模組。"""
        if target is None or len(mods) < 2 or self.rng.random() >= self.slip_rate:
            return target
        i = mods.index(target) if target in mods else 0
        j = min(len(mods) - 1, max(0, i + self.rng.choice([-1, 1])))
        if j == i:
            j = i + 1 if i + 1 < len(mods) else i - 1
        rec.step(screen="variety", what="slip", intended=target.name, actual=mods[j].name)
        return mods[j]


def own(path: Path, home: Path) -> bool:
    """只准改沙盒自己的副本：不是連結、真的在 home 底下、檔案沒有別的硬連結（make_home 哪天改用連結省硬碟也不會寫回 repo）。"""
    try:
        inside = not path.is_symlink() and path.resolve().is_relative_to(home.resolve())
        return inside and (path.is_dir() or path.stat().st_nlink == 1)
    except OSError:
        return False


STYLES_TEXT = [(s[0], s[2]) for s in STYLES]


def from_attrs(attrs: dict, r: random.Random) -> str | None:
    """照格子抽的人物（grid.py）：樣子跟著他的屬性走，不另外亂抽。沒有屬性回 None。"""
    if not attrs:
        return None
    from grid import STYLE_OF  # noqa: PLC0415  屬性的字只寫在 grid.py 一處

    picks = [style for (k, v), style in STYLE_OF.items() if attrs.get(k) == v]
    return r.choice(picks) if picks else "平常"


def excluded(path: Path | None) -> set[str]:
    """考卷來源的 run（persona/run_id），新批次不准用到同一個 run 編號。"""
    if not path or not path.exists():
        return set()
    return {r.split("/", 1)[-1] for r in json.loads(path.read_text(encoding="utf-8")).get("runs", [])}
