"""意外：面板最上面多一排「你可能想按」，大約十次會有一次帶 🎲，是 iPLoT 想讓你試試看、平常很少按的模組。
每個模組都是一個神經元，記得大家從它出去之後按了什麼；記憶就是 iPLoT 本來在記的使用紀錄，所以新模組也自動算數（D193）。
按一下這個模組可以關掉或打開。它只決定「面板上出現什麼」，不會改你按下去之後跑的東西。"""

from datetime import datetime
from pathlib import Path

import neuron

ICON = "🎲"
MIN_API = 5  # 角色（app.call）是 iPLoT 0.8 起才有的
PROVIDES = {"panel.hint": "hint"}
ROLE_NAMES = {"panel.hint": "面板最上面「你可能想按」那一排"}
SCREEN = "面板最上面「你可能想按」那一排是這裡給的建議（主控面板畫的），帶 🎲 的是意外；按這個模組會問要不要關掉"

T = {
    "on": "意外現在是開的：面板最上面那排「你可能想按」，大約十次會有一次帶 🎲，是平常很少按、iPLoT 想讓你試試看的模組。"
          "到目前出現過 {shown} 次意外，你按了 {taken} 次。\n\n要關掉嗎？",
    "off": "意外現在是關的：面板最上面那排只會放你最常接著按的模組，不會出現 🎲。\n\n要打開嗎？",
    "now_on": "意外打開了。面板最上面那排偶爾會出現 🎲，不想要隨時再按一次「意外」關掉",
    "now_off": "意外關掉了。面板最上面那排只放你最常接著按的模組；想再試試看，按一次「意外」就能打開",
    "same": "意外沒有改，維持原本的設定",
    "why": "平常從「{cur}」之後，大約每 {n} 次才會按它一次；iPLoT 想讓你試試看。不想看到 🎲 的話，按「意外」關掉",
    "why_home": "剛打開 iPLoT 時，大約每 {n} 次才會先按它；iPLoT 想讓你試試看。不想看到 🎲 的話，按「意外」關掉",
}


def run(app):
    mem = neuron.Memory(app.module.folder)
    if mem.on:
        rows = _hints(app.module.folder)
        shown = sum(1 for r in rows if any(s.get("surprise") for s in r.get("slots", [])))
        taken = sum(1 for r in rows if r.get("accepted"))
        change = app.confirm(T["on"].format(shown=shown, taken=taken))
    else:
        change = app.confirm(T["off"])
    if not change:
        app.log(T["same"])
        return
    mem.set_on(not mem.on)
    app.log(T["now_on"] if mem.on else T["now_off"])


def hint(app, names):
    """主控面板問：面板上有這些模組（名字），最上面那排要放哪幾個。回 [{"name", "dice", "why"}]；關掉時只給最常按的。"""
    names = [str(n) for n in names or []]
    if not names:
        return []
    mem = neuron.Memory(app.module.folder)
    _, slots = mem.suggest(Path(app.home, ".local", "events"), names, datetime.now().astimezone())
    return [{"name": s["name"], "dice": s["surprise"], "why": _why(mem, s) if s["surprise"] else ""} for s in slots]


def _why(mem, slot):
    cur = mem.data.get("pending", {}).get("cur")
    n = max(2, round(1 / max(slot["p"], 1e-6)))
    return T["why"].format(cur=cur, n=n) if cur else T["why_home"].format(n=n)


def _hints(folder):
    path = folder / ".local" / "hints.jsonl"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    return [r for r in map(neuron.row, lines) if r]
