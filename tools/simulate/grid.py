"""人物從屬性格子抽，不讓模型自由發揮；寫成人之後由程式去重（每天一批用，daily.py）。

每個人有兩件事：第一件新增或改一個模組（照「怎麼寫模組／寫出來的品質／取名習慣」三格），第二件照「今天的目的」。
1. Sampler.take()：每個屬性各自把值洗牌、一輪一輪接著排（一天裡每個值出現次數差最多 1），組成 n 組屬性。
2. write()：把這 n 組屬性交給模型，請它照屬性寫成具體的人（名字、身分一句話、習慣、今天要做的 1～2 件事）。
   回來的人物帶著 attrs，對不上（缺欄、數量錯）的丟掉。
3. Dedup：人物描述切成字的雙字組，跟已有的每個人算 Jaccard，太像（>= 門檻）就丟掉。
"""

from __future__ import annotations

import json
import random

from gen_personas import MODULES, first_json

ATTRS = {
    "身分": ["大一新生", "大三學生", "碩一", "碩二趕畢業", "博士生", "博士後", "助理教授", "資深教授", "系辦行政", "工讀生",
           "研究助理", "校外合作廠商", "交換生", "退休返校的老師", "高中來實習的學生", "圖書館館員", "實驗室技術員",
           "隔壁研究室借用的人"],
    "科系": ["物理", "化學", "生科", "醫學", "護理", "中文", "歷史", "外文", "哲學", "經濟", "會計", "法律", "社工", "心理",
           "教育", "設計", "建築", "音樂", "體育", "資工", "電機", "機械", "土木", "農藝", "新聞", "圖資", "數學", "統計"],
    "電腦熟練度": ["1/5", "2/5", "3/5", "4/5", "5/5"],
    "今天的目的": ["排行程、看行事曆", "出作業或建一門課", "收作業、改作業", "回報問題或在論壇問人", "從工作坊裝別人做的模組",
              "整理或丟掉用不到的模組", "沒特別要做什麼、隨便看看",
              "讓兩個模組互相呼叫", "更新或重新啟動 iPLoT", "跟著別人給的步驟做一件不熟的事"],
    "操作習慣": ["先看清楚再按", "按很快常按錯再回頭", "一次開很多東西", "只看得懂中文、看到英文就停", "會停下來想很久、翻筆記再按",
             "照著紙本筆記一步一步做", "很怕弄壞東西、每步都猶豫", "不看說明直接改程式", "手機很熟但電腦很少用",
             "名字取得很隨便"],
    "會不會被打斷": ["不會", "會"],
    "好奇心": ["低", "中", "高"],
    "耐心": ["低", "中", "高"],
    "出錯後": ["馬上放棄", "換個方法再試", "去回報與討論問", "截圖問同事", "自己翻原始碼", "回頭照筆記從頭再做一次", "亂按直到有反應",
            "重新啟動再試一次"],
    # 每個人都會寫或改模組（iPLoT 的本意：人人改原始碼、用 AI 寫模組）。下面三格決定他怎麼寫、寫成什麼樣子、怎麼取名
    "怎麼寫模組": ["請 AI（ChatGPT／Claude）寫好整段貼上", "照範例或現有模組改", "自己從頭寫", "抄別人的模組來改"],
    "寫出來的品質": ["能跑", "有小錯：跑得起來，但結果不對或某些輸入會出錯", "跑不起來：語法錯或少了東西",
                "能跑但違反規則：import core", "能跑但違反規則：用了 app.call 卻沒寫 NEEDS",
                "能跑但違反規則：寫死別的模組的路徑", "能跑但違反規則：run 裡自己抽籤（random）"],
    "取名習慣": ["清楚好懂", "隨便（test、新的2、aaa）", "英文", "跟隨附模組撞名"],
}

# 哪個屬性值讓人物在模擬裡變成哪種樣子（variety.from_attrs 用；改了 ATTRS 的字，這裡跟著改，測試會擋）
STYLE_OF = {("會不會被打斷", "會"): "被打斷", ("好奇心", "高"): "好奇", ("操作習慣", "按很快常按錯再回頭"): "手快"}


class Sampler:
    """每個屬性各自把值洗牌、一輪一輪接著排：同一天抽幾輪下來，每個值出現的次數差最多 1。"""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.cols: dict[str, list[str]] = {k: [] for k in ATTRS}
        self.used = 0

    def take(self, n: int) -> list[dict]:
        for k, vals in ATTRS.items():
            while len(self.cols[k]) < self.used + n:
                block = vals[:]
                self.rng.shuffle(block)
                self.cols[k] += block
        rows = [{k: self.cols[k][self.used + i] for k in ATTRS} for i in range(n)]
        self.used += n
        return rows


def prompt(attrs: list[dict], avoid: list[str]) -> str:
    return f"""iPLoT 是 macOS 上的小程式：面板上每個按鈕是一個「模組」，按一下就執行，每個人都能新增模組、改原始碼。
使用者主要是台灣一間大學裡的人。{MODULES}

下面有 {len(attrs)} 組屬性，每組請寫成一個具體、真實的人。屬性一定要照著寫，不要改（who 的身分和科系就用屬性裡那一個，
不要再加別的身分）；habits 要寫出「操作習慣」和「出錯後」具體會怎麼做，以及他怎麼寫模組；其餘細節（名字、在做哪門課哪份報告、
誰叫他做的）自己補，越具體越好，每個人都要跟別人明顯不同。
{json.dumps(attrs, ensure_ascii=False, indent=0)}

不要用這些名字：{'、'.join(avoid) or '（無）'}

只回一個 JSON 陣列，順序跟上面一樣，每個元素：
{{"i": 第幾組（從 0 起）, "name": "暱稱", "who": "一句身分（要含身分和科系）", "habits": "一兩句具體的習慣（含操作習慣和出錯後怎麼做）",
  "tasks": ["第一件：新增或改一個模組（照「怎麼寫模組」，要具體：做什麼用、新增還是改哪一個）",
            "第二件：跟「今天的目的」一致的事，要具體；自然的話會用到或再改第一件做的模組"]}}
每個人都會寫或改模組，電腦不熟的人也會（多半請 AI 寫好貼上，看不懂也照貼）。"""


def write(client, model: str, attrs: list[dict], avoid: list[str]) -> list[dict]:
    """請模型照屬性寫人。回沒有 id 的人物（帶 attrs）；對不上的丟掉。"""
    r = client.messages.create(model=model, max_tokens=8000, output_config={"effort": "low"},
                               messages=[{"role": "user", "content": prompt(attrs, avoid)}])
    text = "".join(b.text for b in r.content if b.type == "text")
    rows = first_json(text, "[", lambda v: isinstance(v, list))
    out = []
    for row in rows if isinstance(rows, list) else []:
        i = row.get("i") if isinstance(row, dict) else None
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(attrs) or not isinstance(row.get("tasks"), list):
            continue  # tasks 回成字串會被拆成一個字一件事，整筆丟掉
        tasks = [str(t) for t in row["tasks"] if str(t).strip()][:2]
        if not row.get("name") or len(tasks) < 2:  # 第一件寫模組、第二件今天的目的，缺一件就不收
            continue
        a = attrs[row["i"]]
        out.append({"name": str(row["name"]), "who": str(row.get("who", "")), "today": tasks[0],
                    "computer_skill": a["電腦熟練度"], "patience": a["耐心"], "habits": str(row.get("habits", "")),
                    "based_on": "Claude 照屬性格子寫（grid.py）", "tasks": tasks, "attrs": a})
    return out


def bigrams(p: dict) -> set[str]:
    text = "".join(str(p.get(k, "")) for k in ("who", "habits")) + "".join(p.get("tasks") or [])
    text = "".join(ch for ch in text if not ch.isspace() and ch not in "，。、；：「」（）,.;:()")
    return {text[i:i + 2] for i in range(len(text) - 1)}


class Dedup:
    """跟已有的每個人比描述：字的雙字組 Jaccard >= limit 就算太像。"""

    def __init__(self, existing: list[dict], limit: float = 0.45):
        self.limit = limit
        self.names = {p.get("name") for p in existing}
        self.grams = [bigrams(p) for p in existing]
        self.index: dict[str, list[int]] = {}
        for i, g in enumerate(self.grams):
            for b in g:
                self.index.setdefault(b, []).append(i)

    def closest(self, p: dict) -> float:
        g = bigrams(p)
        shared: dict[int, int] = {}
        for b in g:
            for i in self.index.get(b, ()):
                shared[i] = shared.get(i, 0) + 1
        best = 0.0
        for i, s in shared.items():
            best = max(best, s / (len(g) + len(self.grams[i]) - s or 1))
        return best

    def accept(self, p: dict) -> tuple[bool, float]:
        """描述不太像就收進來（之後的人也要跟它比）。撞名不丟人，名字後面加區別字（人已經花錢生了）。"""
        sim = self.closest(p)
        if sim >= self.limit:
            return False, sim
        base, k = p.get("name"), 2
        while p.get("name") in self.names:
            p["name"], k = f"{base}{k}", k + 1
        self.names.add(p.get("name"))
        i = len(self.grams)
        self.grams.append(bigrams(p))
        for b in self.grams[-1]:
            self.index.setdefault(b, []).append(i)
        return True, sim
