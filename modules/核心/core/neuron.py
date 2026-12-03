"""每個模組自己就是一顆神經元（D194）。記憶放在模組自己的資料夾 .local/neuron.json，不放在任何中央的地方：
out：「按完我之後，接著按了誰、幾次」（往外的連結）；eps：我自己的好奇心；said：我上次發出的訊號（下一次按下時結算）。
每顆都照同一套規則記、傳（像每個細胞帶同一份 DNA），核心只負責在按下之後照規則交給它，不看是哪個模組、也不替誰猜。
亮起誰、帶不帶骰子、好奇心多大，全看這一顆自己的記憶；每次發出的訊號和種子記在它自己的 .local/neuron.jsonl，可以重播。"""

import json
import os
import random
import threading
from datetime import timedelta
from pathlib import Path

K = 3  # 一次最多亮幾顆
EPS, FLOOR, COOL = 0.1, 0.02, 0.8  # 好奇心起始值、最低值；提的意外沒人理就乘上 COOL，被按了就調回去
ALPHA = 0.5  # 沒走過的連結也有一點點機會
MIN_OUT = 5  # 往外連的次數不到這麼多，還沒有想法，不亮也不說
FRESH = timedelta(minutes=30)  # 上一次按下比這更早，就不算「接著按」
LOG_MAX = 256 * 1024  # neuron.jsonl 超過這麼大就換成 .1（只留上一份），不會一直長


def read(folder: Path) -> dict:
    """這一顆的記憶；沒有或讀不懂就是剛出生（空的）。值不對的那一項丟掉（.local 是模組自己能寫的，不能讓一個怪值卡住按下）。"""
    try:
        data = json.loads(Path(folder, ".local", "neuron.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return clean(data) if isinstance(data, dict) else {}


def clean(data: dict) -> dict:
    """out 只留文字名字與正整數次數；eps 是 0 到 1 的數字；said 要像自己寫出去的樣子。其他的鍵照留。"""
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
    out, eps, said = data.get("out"), data.get("eps"), data.get("said")
    data["out"] = {k: v for k, v in out.items() if isinstance(k, str) and type(v) is int and 0 < v < 10 ** 9} if isinstance(out, dict) else {}
    if not (num(eps) and 0 <= eps <= 1):
        data.pop("eps", None)
    if said is not None and not (isinstance(said, dict) and isinstance(said.get("to"), str) and isinstance(said.get("dice"), bool)):
        data.pop("said")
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
    state["out"] = out
    settle(state, name)
    return state


def settle(state: dict, name: str | None = None) -> bool:
    """結算上次發出的訊號：提的意外被按了（name 就是它）好奇心調回去，沒人理就收斂一點。有東西結算回 True。"""
    said = state.pop("said", None)
    if isinstance(said, dict) and said.get("dice"):
        eps = float(state.get("eps", EPS))
        state["eps"] = min(EPS, eps / COOL) if said.get("to") == name else max(FLOOR, eps * COOL)
    return said is not None


def fire(state: dict, names: list[str], seed: int) -> list[dict]:
    """這一顆發出訊號：連結最強的幾顆亮起來，亮度是連結占的比例；好奇的時候，最後一顆換成平常很少走的一條（帶骰子）。
    names 是可以亮的模組名字（不含自己）。往外連的次數還太少就什麼都不亮。"""
    out = state.get("out") if isinstance(state.get("out"), dict) else {}
    seen = {n: int(out.get(n, 0)) for n in names}
    if sum(seen.values()) < MIN_OUT:
        return []
    weight = {n: seen[n] + ALPHA for n in names}
    total = sum(weight.values())
    order = sorted(names, key=lambda n: (-weight[n], n))
    lit = [{"name": n, "strength": round(weight[n] / total, 4), "dice": False} for n in order[:K] if seen[n]]
    rng, rest = random.Random(seed), order[len(lit):]
    if rest and rng.random() < float(state.get("eps", EPS)):
        pick = rng.choices(rest, weights=[1 / weight[n] for n in rest])[0]  # 越少走的越容易抽到
        lit = lit[:K - 1] + [{"name": pick, "strength": round(weight[pick] / total, 4), "dice": True}]
    return lit
