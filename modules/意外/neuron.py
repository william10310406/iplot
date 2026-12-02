"""意外的神經元（D193）：每個模組是一個神經元，記得「從它出去之後大家都按了什麼」。

記憶不是另外存的，就是核心本來就在記的使用紀錄（iPLoT 資料夾的 .local/events/，D182）。所以任何模組，
現在的和以後新增的，一出現在面板上就自動是神經元，不用另外寫。

給建議：照次數排前 K 名；有 eps 的機率把最後一格換成前 K 名以外的一個（意外），依這個神經元自己的次數抽。
意外被忽略，這個神經元的 eps 乘上 COOL；被按了就調回去。每天最多 DAILY 次意外。
每次給的建議記在這個模組的 .local/hints.jsonl：種子、eps、每格的機率與名次、之後按了什麼，可以重播。
"""

import json
import os
import random
import secrets
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

K = 3
EPS = 0.1  # 大約十次建議有一次意外（William 2026-12-02 選「預設低量開啟」）
FLOOR, COOL = 0.02, 0.8
DAILY = 10
ALPHA = 0.5  # 沒按過的也有一點機會
DAYS = 30  # 只看最近幾天的紀錄
MIN_HISTORY = 5  # 按過不到這麼多次，還猜不出什麼，那排先不出現
FRESH = timedelta(minutes=30)  # 最後一次按下比這更早，就當成剛打開 iPLoT


def _when(text):
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()  # 沒寫時區的當成本地時間，不然跟帶時區的比會出錯


def row(line: str) -> dict | None:
    """一行 JSON 物件；讀不懂（被砍斷的半行）或不是物件就回 None，叫的人略過。"""
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def presses(events: Path, today: datetime) -> list[tuple[str, datetime, str]]:
    """最近 DAYS 天按下的模組：(那次開 iPLoT 的編號, 時間, 模組名)，照檔案裡的順序。讀不懂的行略過。"""
    out = []
    first = (today - timedelta(days=DAYS)).date().isoformat()
    for path in sorted(events.glob("*.jsonl")) if events.is_dir() else []:
        if path.stem < first:
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            e = row(line)
            when = _when(e.get("t")) if e else None
            if when and e.get("kind") == "press" and e.get("handler", "run") == "run" and e.get("module"):
                out.append((str(e.get("run")), when, str(e["module"])))
    return out


def transitions(steps) -> dict:
    """每個神經元（上一個按的模組；None 是剛打開）出去之後按了什麼、各幾次。"""
    table = defaultdict(Counter)
    prev_run, prev = object(), None
    for run, _, name in steps:
        if run != prev_run:
            prev_run, prev = run, None
        table[prev][name] += 1
        prev = name
    return table


def current(steps, now: datetime):
    """現在在哪個神經元：最後一次按下的模組；太久以前的就當成剛打開。"""
    if not steps:
        return None
    _, when, name = steps[-1]
    return name if now - when <= FRESH else None


def choose(seen: Counter, names: list, eps: float, budget: int, seed: int) -> list[dict]:
    """要顯示的建議：每格 name、p（機率）、rank（名次）、surprise（是不是意外）。"""
    rng = random.Random(seed)
    raw = {n: seen.get(n, 0) + ALPHA for n in names}
    z = sum(raw.values()) or 1.0
    p = {n: v / z for n, v in raw.items()}
    order = sorted(names, key=lambda n: (-p[n], n))
    top, rest = order[:K], order[K:]
    pick = None
    if rest and budget > 0 and rng.random() < eps:
        pick = rng.choices(rest, weights=[p[n] for n in rest])[0]
    shown = top[:-1] + [pick] if pick else top
    rank = {n: i + 1 for i, n in enumerate(order)}
    return [{"name": n, "p": round(p[n], 6), "rank": rank[n], "surprise": n == pick} for n in shown]


class Memory:
    """這個模組自己的 .local/：設定、每個神經元的 eps、今天用了幾次、上一次給的建議還沒結算的那一筆。"""

    def __init__(self, folder: Path):
        self.dir = folder / ".local"
        self.file = self.dir / "state.json"
        try:
            self.data = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        if not isinstance(self.data, dict):
            self.data = {}

    @property
    def on(self) -> bool:
        return self.data.get("on", True) is not False

    def set_on(self, value: bool) -> None:
        self.data["on"] = bool(value)
        self.save()

    def eps(self, cur) -> float:
        return float(self.data.get("eps", {}).get(str(cur), EPS))

    def budget(self, today: str) -> int:
        if self.data.get("day") != today:
            self.data["day"], self.data["used"] = today, 0
        return DAILY - int(self.data.get("used", 0))

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        part = self.file.with_name(f"{self.file.name}.{os.getpid()}.part")  # 先寫好再換上去：中途被打斷也不會留下半份，把「關掉」讀成開
        part.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(part, self.file)

    def log(self, row: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "hints.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def settle(self, steps) -> None:
        """上一次給的建議之後，第一個按下的是什麼：寫進 hints.jsonl，並照有沒有按意外調這個神經元的 eps。"""
        last = self.data.pop("pending", None)
        if not isinstance(last, dict):
            return
        since = _when(last.get("t"))
        chosen = next((name for _, when, name in steps if since and when > since), None)
        shown = {s["name"] for s in last.get("slots", [])}
        chosen = chosen if chosen in shown else None
        surprise = next((s["name"] for s in last.get("slots", []) if s.get("surprise")), None)
        if surprise is not None:
            cur, e = str(last.get("cur")), self.eps(last.get("cur"))
            self.data.setdefault("eps", {})[cur] = min(EPS, e / COOL) if chosen == surprise else max(FLOOR, e * COOL)
        self.log(last | {"chosen": chosen, "accepted": surprise is not None and chosen == surprise})

    @staticmethod
    def _still(last: dict, steps, names: list, now: datetime) -> bool:
        """上一次的建議還能用：之後沒有按過任何模組、沒過太久、建議的模組都還在面板上。"""
        since = _when(last.get("t"))
        if since is None or now - since > FRESH or any(when > since for _, when, _ in steps):
            return False
        return all(s.get("name") in names for s in last.get("slots", []))

    def suggest(self, events: Path, names: list, now: datetime) -> tuple:
        """結算上一次、給這一次的建議。回 (神經元, 建議)；同時記成待結算的那一筆。關掉時不出意外（eps 是 0）。"""
        steps = presses(events, now)
        last = self.data.get("pending")
        if isinstance(last, dict) and self._still(last, steps, names, now):
            return last.get("cur"), last.get("slots", [])  # 面板重畫（視窗拿到焦點等）不換建議，按了東西才換
        self.settle(steps)
        if len(steps) < MIN_HISTORY:
            self.save()
            return None, []
        cur = current(steps, now)
        seed = secrets.randbits(32)
        today = now.date().isoformat()
        eps = self.eps(cur) if self.on else 0.0
        slots = choose(transitions(steps).get(cur, Counter()), [n for n in names if n != cur], eps,
                       self.budget(today), seed)
        if any(s["surprise"] for s in slots):
            self.data["used"] = int(self.data.get("used", 0)) + 1
        self.data["pending"] = {"t": now.isoformat(), "cur": cur, "seed": seed, "eps": eps, "k": K,
                                "n_candidates": len(names), "slots": slots}
        self.save()
        return cur, slots
