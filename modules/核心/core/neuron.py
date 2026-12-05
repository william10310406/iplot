"""每個模組自己就是一顆神經元（D194）。記憶放在模組自己的資料夾 .local/neuron.json，不放在任何中央的地方：
out：「按完我之後，接著按了誰、幾次」（往外的連結）；eps：我自己的好奇心；said：我上次發出的訊號（下一次按下時結算）；
seen、hours：我自己上次被按的時間、在一天的哪些鐘點被按（D198，傾向：越久沒被用越想被用、常被用的鐘點比較想回應）。
別的模組的訊號傳到我這裡時，我回應得多熱切（pull）只看我自己的記憶：送的那一顆不替我猜。
每顆都照同一套規則記、傳（像每個細胞帶同一份 DNA），核心只負責在按下之後照規則交給它，不看是哪個模組、也不替誰猜。
亮起誰、帶不帶骰子、好奇心多大，全看這一顆自己的記憶；每次發出的訊號和種子記在它自己的 .local/neuron.jsonl，可以重播。"""

import json
import math
import os
import random
import threading
import time
from datetime import timedelta
from pathlib import Path

K = 3  # 一次最多亮幾顆
EPS, FLOOR, COOL = 0.1, 0.02, 0.8  # 好奇心起始值、最低值；提的意外沒人理就乘上 COOL，被按了就調回去
ALPHA = 0.5  # 沒走過的連結也有一點點機會
MIN_OUT = 2  # 往外連的次數不到這麼多，還沒有想法，不亮也不說（D200：原本 5，要來回按五輪才亮，用的人根本等不到）
FRESH = timedelta(minutes=30)  # 上一次按下比這更早，就不算「接著按」
DAY = 86400  # 一天的秒數
TAU, HUNGER = 2 * DAY, 0.5  # 多久沒被用就開始想被用（時間常數，秒）、最多多想幾成
LOW, HIGH = 0.5, 2.0  # 一顆再熱切、再冷淡，回應的強度也只在這之間：誰都不能霸佔畫面
MIN_HOURS = 10  # 被按過的次數不到這麼多，還看不出偏好哪個鐘點
CAP = 200  # out 或 hours 加起來超過這麼多就全部減半：舊的搭檔、舊的習慣慢慢淡掉，檔案也不會一直長
HOURS, SEEN_MAX = 24, 10 ** 11  # 一天分幾格；比這個大的時間（約公元 5000 年）當成怪值
LOG_MAX = 256 * 1024  # neuron.jsonl 超過這麼大就換成 .1（只留上一份），不會一直長


def read(folder: Path) -> dict:
    """這一顆的記憶；沒有或讀不懂就是剛出生（空的）。值不對的那一項丟掉（.local 是模組自己能寫的，不能讓一個怪值卡住按下）。"""
    try:
        data = json.loads(Path(folder, ".local", "neuron.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return clean(data) if isinstance(data, dict) else {}


def clean(data: dict) -> dict:
    """out 只留文字名字與正整數次數；eps 是 0 到 1 的數字；said 要像自己寫出去的樣子；seen 是合理的時間、hours 是 24 個非負整數。其他的鍵照留。"""
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
    out, eps, said = data.get("out"), data.get("eps"), data.get("said")
    data["out"] = {k: v for k, v in out.items() if isinstance(k, str) and type(v) is int and 0 < v < 10 ** 9} if isinstance(out, dict) else {}
    if not (num(eps) and 0 <= eps <= 1):
        data.pop("eps", None)
    if said is not None and not (isinstance(said, dict) and isinstance(said.get("to"), str) and isinstance(said.get("dice"), bool)):
        data.pop("said")
    if not (num(data.get("seen")) and 0 <= data["seen"] < SEEN_MAX):  # nan 比什麼都不成立，也在這裡丟掉
        data.pop("seen", None)
    if not (isinstance(hours := data.get("hours"), list) and len(hours) == HOURS and all(type(h) is int and 0 <= h < 10 ** 9 for h in hours)):
        data.pop("hours", None)
    return data


def write(folder: Path, data: dict, fired: dict | None = None) -> None:
    """先寫暫存檔再換上去，中途被打斷也不會留下半份；fired 另外接在 neuron.jsonl 後面。寫不了丟 OSError。"""
    local = Path(folder, ".local")
    local.mkdir(exist_ok=True)  # 不帶 parents：模組資料夾已經不在（剛被移走、改名）就丟錯，不把它建回來
    if not (ignore := local / ".gitignore").exists():  # 使用軌跡不跟著模組被 git add、推上去（ROOTS 常是使用者自己的 repo）
        ignore.write_text("*\n", encoding="utf-8")
    part = local / f"neuron.json.{os.getpid()}.{threading.get_ident()}.part"
    part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        os.replace(part, local / "neuron.json")
    except OSError:  # 換不上去（Windows 上 neuron.json 正被別的程序打開）：暫存檔不留著越積越多
        part.unlink(missing_ok=True)
        raise
    if fired is not None:
        if (log := local / "neuron.jsonl").exists() and log.stat().st_size > LOG_MAX:
            os.replace(log, local / "neuron.jsonl.1")
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(fired, ensure_ascii=False) + "\n")


def learn(state: dict, name: str) -> dict:
    """按完這一顆之後接著按了 name：通往 name 的連結加強；上次提的意外被按了好奇心調回去，沒人理就收斂一點。"""
    out = state.get("out") if isinstance(state.get("out"), dict) else {}
    out[name] = int(out.get(name, 0)) + 1
    state["out"] = halve(out, keep=name) if sum(out.values()) > CAP else out  # 剛學到的不跟著被減掉
    settle(state, name)
    return state


def halve(counts: dict, keep: object = None) -> dict:
    """全部減半，減到 0 的拿掉；keep 那一個（剛記上的）至少留 1。"""
    return {k: max(1, v // 2) if k == keep else v // 2 for k, v in counts.items() if v // 2 or k == keep}


def mark(state: dict, t: float) -> dict:
    """記下我自己在 t 被按了一次（照使用者這台電腦的鐘點）。同一次按下可能記兩次（自己亮的時候、被接著用的時候），比上次晚才算。"""
    if t > (seen := float(state.get("seen", -1))) or seen > t + DAY:  # 比現在晚一天以上的 seen 是時鐘曾被調到未來，不能讓它卡住
        hours, hour = list(state.get("hours") or [0] * HOURS), time.localtime(t).tm_hour
        hours[hour] += 1
        kept = halve(dict(enumerate(hours)), keep=hour) if sum(hours) > CAP else dict(enumerate(hours))
        state["seen"], state["hours"] = t, [kept.get(i, 0) for i in range(HOURS)]
    return state


def pull(state: dict, now: float) -> float:
    """別人的訊號傳到我這裡，我回應得多熱切：越久沒被用越想被用，現在是我常被用的鐘點也比較想；沒有記憶就是 1（不偏不倚；所以「越久越想」只對有 seen 的成立，D198）。"""
    x = 1.0
    if "seen" in state:
        x *= 1 + HUNGER * (1 - math.exp(-max(0.0, now - state["seen"]) / TAU))
    if (total := sum(hours := state.get("hours") or [])) >= MIN_HOURS:
        x *= HOURS * (hours[time.localtime(now).tm_hour] + 1) / (total + HOURS)
    return round(min(HIGH, max(LOW, x)), 4)


def settle(state: dict, name: str | None = None) -> bool:
    """結算上次發出的訊號：提的意外被按了（name 就是它）好奇心調回去，沒人理就收斂一點。有東西結算回 True。"""
    said = state.pop("said", None)
    if isinstance(said, dict) and said.get("dice"):
        eps = float(state.get("eps", EPS))
        state["eps"] = min(EPS, eps / COOL) if said.get("to") == name else max(FLOOR, eps * COOL)
    return said is not None


def ready(state: dict, names: list[str]) -> bool:
    """往 names 連的次數夠多了，這一顆才有想法（亮、說話、去問鄰居多熱切都看這一個）。"""
    out = state.get("out") if isinstance(state.get("out"), dict) else {}
    return sum(int(out.get(n, 0)) for n in names) >= MIN_OUT


def fire(state: dict, names: list[str], seed: int, pulls: dict | None = None) -> list[dict]:
    """這一顆發出訊號：連結最強的幾顆亮起來，亮度是連結占的比例；好奇的時候，最後一顆換成平常很少走的一條（帶骰子）。
    names 是可以亮的模組名字（不含自己）；pulls 是收到的每一顆自己有多熱切（pull 算的，沒寫的是 1），會放大或縮小傳過去的訊號。
    往外連的次數還太少就什麼都不亮。"""
    pulls = pulls or {}
    out = state.get("out") if isinstance(state.get("out"), dict) else {}
    if not ready(state, names):
        return []
    walked = {n: int(out.get(n, 0)) for n in names}
    weight = {n: (walked[n] + ALPHA) * pulls.get(n, 1.0) for n in names}
    total = sum(weight.values())
    order = sorted(names, key=lambda n: (-weight[n], n))
    lit = [{"name": n, "strength": round(weight[n] / total, 4), "dice": False} for n in [m for m in order if walked[m]][:K]]
    shown = {x["name"] for x in lit}  # 沒走過的再熱切也可能排在走過的前面：亮的只挑走過的，骰子只從沒亮的抽
    rng, rest = random.Random(seed), [n for n in order if n not in shown]
    if rest and rng.random() < float(state.get("eps", EPS)):
        pick = rng.choices(rest, weights=[pulls.get(n, 1.0) / (walked[n] + ALPHA) for n in rest])[0]  # 越少走的、越想被用的越容易抽到
        lit = lit[:K - 1] + [{"name": pick, "strength": round(weight[pick] / total, 4), "dice": True}]
    return lit
