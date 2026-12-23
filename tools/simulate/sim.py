"""用模擬使用者操作真的 iPLoT，產生跟真人同格式的事件（給共同模型當訓練資料）。

每個人物一次 session：
  1. 把這份 iPLoT 複製到全新的沙盒資料夾（不碰任何人的工作資料夾），作業系統模組換成 sandbox_os.py；
  2. 用真的核心（Core）跑，畫面換成 SimView：面板、對話框、頁面都交給「大腦」（brain.py）決定下一步；
  3. 每次核心執行模組（按按鈕、角色呼叫）寫一筆事件，格式跟核心事件紀錄（kernel/events，v1）一致，source 標 synthetic；
     另寫一份 trace（人物的意圖文字、頁面上的呼叫、對話框的回答），用事件 id 對上。

用法：
  python3 tools/simulate/sim.py --personas tools/simulate/personas.json --steps 30 --out OUT [--brain claude|random]
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import html as htmllib
import inspect
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SKIP = {".git", ".local", "logs", "__pycache__", ".pytest_cache", ".ruff_cache", "tests", "docs", "tools"}


class SessionOver(BaseException):
    """人物決定結束（或步數用完）。
    不是 Exception：在模組的頁面上結束時，核心的 except Exception 會把它當成模組出錯（「工作坊第 48 行出錯：SessionOver」），
    這一段不會結束，人物還以為工作坊壞了、回去重開（12/23 長跑）。"""


def _shape(value) -> dict:
    """只記形狀：型別名＋大小（跟核心 events.shape 一樣，不記內容）。"""
    try:
        return {"type": type(value).__name__, "size": len(value)}
    except TypeError:
        return {"type": type(value).__name__}


VERSION = re.compile(r"^## \[(\d[^\]]*)\]", re.M)


def _ver(folder: Path):
    """跟核心 events.version 一樣：CHANGELOG.md 最上面那一個有版本號的節。"""
    try:
        found = VERSION.search((folder / "CHANGELOG.md").read_text(encoding="utf-8", errors="replace")[:8192])
    except OSError:
        return None
    return found.group(1) if found else None


def _text(html: str, limit=700) -> str:
    """頁面 HTML 轉成大概看得到的字（給大腦看畫面）。"""
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", html))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _brief(value, limit=500) -> str:
    try:
        s = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        s = repr(value)
    return s if len(s) <= limit else s[:limit] + "…"


def make_home(sandbox: Path) -> Path:
    """全新的 iPLoT 副本：只帶開機程式、config 與 modules/，作業系統換成模擬的。"""
    home = sandbox / "iPLoT"
    home.mkdir(parents=True)
    for item in REPO.iterdir():
        if item.name in SKIP:
            continue
        if item.is_dir():
            shutil.copytree(item, home / item.name, ignore=shutil.ignore_patterns(*SKIP))
        else:
            shutil.copy2(item, home / item.name)
    os_mod = home / "modules" / "作業系統"
    shutil.rmtree(os_mod)
    os_mod.mkdir()
    shutil.copy2(HERE / "sandbox_os.py", os_mod / "iplot.py")
    (home / "config.py").write_text('ROOTS = ["modules"]\n' + _workshop_line(), encoding="utf-8")  # 不掃 iPLoT 外面
    return home


def _workshop_line() -> str:
    """工作坊的清單網址照真的 iPLoT 設（沒設的話，被派去「從工作坊安裝」的人只會看到「尚未設定」、一直按）。
    SIM_WORKSHOP_URL 可以換（設成空字串＝不設，比回舊環境）。只讀清單與下載模組（GET），沙盒照樣擋往外寫。
    更新（UPDATE_URL）不設：更新會把整份 iPLoT 換掉，不是模擬要看的。"""
    url = os.environ.get("SIM_WORKSHOP_URL")
    if url is None:
        m = re.search(r'^WORKSHOP_URL\s*=\s*"([^"]*)"', (REPO / "config.py").read_text(encoding="utf-8"), re.M)
        url = m.group(1) if m else ""
    return f"WORKSHOP_URL = {url!r}\n" if url else ""


class Recorder:
    def __init__(self, out: Path, persona: dict, run_id: str):
        self.out, self.persona, self.run_id = out, persona, run_id
        self.events = (out / "events.jsonl").open("a", encoding="utf-8")
        self.trace = (out / "trace.jsonl").open("a", encoding="utf-8")
        self.n_events = 0
        self.own: set[str] = set()  # 這個人自己新增的模組（同一個人的下一段也算，見 _load_own）
        self.edited: set[str] = set()  # 他改過原始碼、但不是他做的模組
        self.bad: str | None = None  # 上一個動作的結果不正常時是哪一種（invalid），寫進下一步

    def origin(self, module) -> str | None:
        """紀錄裡標「這個模組是誰的」：own 他自己做的、edited 別人的但他改過；其餘不標（隨附、工作坊裝的）。"""
        return "own" if module in self.own else "edited" if module in self.edited else None

    def _base(self):
        return {"v": 1, "t": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="milliseconds"),
                "id": secrets.token_hex(6), "run": getattr(self, "core_run", self.run_id)}

    def event(self, tags=None, **kw) -> str:
        if org := self.origin(kw.get("module")):
            tags = {**(tags or {}), "origin": org}
        rec = self._base() | kw | {"source": "synthetic", "privacy": "shared",
                                   "tags": {"persona": self.persona["id"], "run_id": self.run_id,
                                            "task": self.persona.get("task")} | (tags or {})}
        self.events.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.events.flush()
        self.n_events += 1
        return rec["id"]

    def step(self, **kw) -> None:
        rec = self._base() | {"persona": self.persona["id"], "task": self.persona.get("task"), "sim_run": self.run_id} | kw
        if self.bad and "action" in kw:  # 上一步 iPLoT 沒做（沒有這個動作）：記在這一步，halluc.py／repair.py 照這個認，不必猜畫面上的字
            rec["prev_result"], self.bad = self.bad, None
        a = kw.get("action") or {}
        org = "own" if a.get("do") == "create" else self.origin(a.get("module") or kw.get("module"))
        if org:
            rec["origin"] = org
        self.trace.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        self.trace.flush()

    def close(self):
        self.events.close()
        self.trace.close()


class SimView:
    """核心看到的「面板」：每個需要人決定的地方都交給大腦。"""

    def __init__(self, brain, rec: Recorder, steps: int):
        self.brain, self.rec, self.left = brain, rec, steps
        self.core = None
        self.logs: list[str] = []
        self.groups = ()
        self.where: list = []  # 面板停在哪一層（ModuleInfo 的清單），面板自己記（D177）
        self.quit = False  # 看了畫面之後選了離開（不是步數用完）
        self.last_event = None
        self.pending = None  # 在頁面上做了主面板的動作：關頁之後回面板照做（不再問一次）
        self.code = None  # view_code 之後，下一個主面板畫面附上那個模組的原始碼

    def pop_code(self):
        code, self.code = self.code, None
        return code

    # ── 大腦 ──
    def decide(self, screen: dict) -> dict:
        if self.left <= 0:
            raise SessionOver
        self.left -= 1
        t0 = time.time()
        action = self.brain.decide(screen)
        # view：人物這一步看到的完整畫面。訓練「看到這個畫面 → 下一步做什麼」要用（to_train.py）
        self.rec.step(screen=screen["kind"], title=screen.get("title"), view=screen, think=action.get("think"),
                      wish=action.get("wish"),  # 想要卻找不到的功能（推斷該長出什麼新模組用）
                      action={k: v for k, v in action.items() if k not in ("think", "wish")},
                      brain_ms=int((time.time() - t0) * 1000), after_event=self.last_event)
        if action.get("do") == "quit":
            self.quit = True  # 看了這個畫面才離開（步數用完的那一次沒看到畫面）
            raise SessionOver
        return action

    def _recent_logs(self):
        return self.logs[-6:]

    def _expect(self, a: dict, allowed: tuple) -> dict:
        """這個畫面不收的 do：照原本的行為處理（多半當成取消），但記成 invalid，halluc.py 才算得到（之前只記主面板）。"""
        if a.get("do") not in allowed:
            self.rec.bad = "invalid"
        return a

    # ── View 介面 ──
    def show(self, groups):
        self.groups = groups

    def log(self, text):
        self.logs.append(str(text))

    def report(self, error):
        self.logs.append(f"錯誤：{self.core.describe(error) if self.core else error}")

    def ask(self, prompt, default=""):
        a = self._expect(self.decide({"kind": "ask", "prompt": prompt, "default": default, "logs": self._recent_logs()}),
                         ("answer", "cancel"))
        return None if a.get("do") == "cancel" or a.get("text") is None else str(a.get("text"))

    def confirm(self, prompt):
        a = self.decide({"kind": "confirm", "prompt": prompt, "logs": self._recent_logs()})
        if "yes" not in a:
            self._expect(a, ("yes", "no"))
        return bool(a.get("yes", a.get("do") == "yes"))

    def choose_files(self):
        files = sorted(p for p in (Path.home() / "Documents").rglob("*") if p.is_file())[:30]
        a = self._expect(self.decide({"kind": "choose_files", "files": [str(p.relative_to(Path.home())) for p in files]}),
                         ("pick", "cancel"))
        return [Path.home() / f for f in a.get("files", []) if (Path.home() / f).is_file()]

    def choose_folder(self):
        dirs = [p for p in Path.home().rglob("*") if p.is_dir() and ".Trash" not in p.parts][:30]
        a = self._expect(self.decide({"kind": "choose_folder", "folders": [str(p.relative_to(Path.home())) for p in dirs]}),
                         ("pick", "cancel"))
        f = a.get("folder")
        return Path.home() / f if f and (Path.home() / f).is_dir() else None

    def page(self, title, html, api):
        methods = {}
        if api is not None:
            for name, fn in inspect.getmembers(api, callable):
                if name.startswith("_"):
                    continue
                with contextlib.suppress(TypeError, ValueError):
                    sig = str(inspect.signature(fn))
                    doc = (inspect.getdoc(fn) or "").split("\n")[0][:120]
                    methods[name] = f"{name}{sig}  {doc}"
        text, last = _text(html), None
        while True:
            a = self.decide({"kind": "page", "title": title, "text": text, "methods": list(methods.values()),
                             "last_result": last, "logs": self._recent_logs()})
            if a.get("do") != "call" or a.get("method") not in methods:
                a, msg, close = self._page_retarget(a, methods, title)
                if close:
                    return None
                if a is None:
                    last = msg
                    continue
            args = a.get("args") or []
            t0 = time.time()
            try:
                value, ok, err = getattr(api, a["method"])(*args), True, None
            except SessionOver:
                raise
            except Exception as exc:  # noqa: BLE001  頁面上的 JS 呼叫壞了，真人看到的是狀態列錯誤
                value, ok, err = None, False, type(exc).__name__
            ms = int((time.time() - t0) * 1000)
            if isinstance(value, dict) and "error" in value:
                ok, err = False, err or "PageError"
            info = self.core.running[-1] if self.core and self.core.running else None
            self.last_event = self.rec.event(
                module=info.name if info else None, ver=_ver(info.folder) if info else None, kind="page",
                handler=a["method"], role=None, caller=None, args=[type(x).__name__ for x in args],
                result=_shape(value), ms=ms, ok=ok, error=err)
            last = _brief(value) if ok else f"出錯：{err} {_brief(value)}"

    def _page_retarget(self, a: dict, methods: dict, title: str):
        """頁面上不收的動作怎麼辦：回（要照常執行的 call 或 None, 給人物看的話, 要不要關頁）。
        12/23 bulk4：只告訴它怎麼寫，它照樣連著寫錯（56 次裡 34 次），卡在頁面上最久 19 步。所以想做的事對、只是格式錯的
        直接照做；在頁面上做主面板的動作就關頁、回面板做（面板和頁面本來是兩個視窗，真人可以直接去按面板）。
        兩種都記在 prev_result（format、off_page），跟真正的幻覺（invalid）分開算。"""
        do = a.get("do")
        if do in ("close", "back", "cancel"):
            return None, None, True
        name = str(do).split("(")[0].strip()
        if do != "call" and name in methods:  # 把功能名（連括號寫法 fork(snapshot)）當成 do
            self.rec.bad = "format"
            args = a.get("args")
            if args is None:  # {"do": "start", "module": "實驗報告整理"}：別的欄位當參數，不然那個模組名就掉了
                args = [v for k, v in a.items() if k not in ("do", "think", "wish")]
            return {"do": "call", "method": name, "args": args if isinstance(args, list) else [args]}, None, False
        if do in ("press", "enter", *ACTS):
            self.rec.bad, self.pending = "off_page", a
            return None, None, True
        self.rec.bad = "invalid"
        if do == "call":
            return None, f"（頁面上沒有 {a.get('method')} 這個功能）", False
        return None, (f"（這是「{title}」的頁面，沒有 {do} 這個動作。用頁面上的功能請寫 do 為 call；"
                      '要回主面板請寫 {"do": "close"}）'), False

    def paging(self, title, opened):
        pass

    def restart(self):
        self.logs.append("（模擬）重新啟動")


PERSONAL = re.compile(r"^(?P<base>[0-9][0-9.]*)(?:\+本機\.(?P<n>\d+))?$")


def _lineage(folder: Path) -> list[dict]:
    try:
        lines = (folder / ".local" / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        with contextlib.suppress(ValueError):
            row = json.loads(line)
            if isinstance(row, dict) and isinstance(row.get("version"), str):
                out.append(row)
    return out


def _next_personal(parent, folder: Path | None = None):
    """個人版本：公開版+本機.N（工作坊比較只看 + 前面）。沒有版本的模組從 0.0.0 起算。
    N 是這個模組族譜裡同一個公開版用過的最大的加一：回舊版再改（「版本」模組，D187）之後才不會撞號。"""
    m = PERSONAL.match(parent or "")
    base, n = (m.group("base"), int(m.group("n") or 0)) if m else ("0.0.0", 0)
    for row in _lineage(folder) if folder else ():
        if (r := PERSONAL.match(row["version"])) and r.group("base") == base:
            n = max(n, int(r.group("n") or 0))
    return f"{base}+本機.{n + 1}"


def _sha(data: bytes) -> str:
    """跟「版本」模組 vbranch.sha 一樣：認得出 .history/ 裡哪一份是哪一版。"""
    return hashlib.sha256(data).hexdigest()[:16]


def personal_version(folder: Path, rec: Recorder, view: SimView, a: dict, kind: str) -> None:
    """人物新增或改了模組原始碼：升一個個人版本。

    - 舊的 iplot.py 存進 .history/（跟核心 history.py 同樣的檔名格式）
    - CHANGELOG.md 最上面加一節（版本號＋人物當時想的那句話）
    - .local/lineage.jsonl 記一筆族譜：版本、父版本、觸發這次修改的事件 id
    - 事件紀錄多一筆 kind "edit"，tags 帶 parent 與 trigger，可以直接建版本樹的邊
    """
    parent = _ver(folder) if kind == "edit" else None
    new = _next_personal(parent, folder)
    file = folder / "iplot.py"
    old_code = file.read_bytes() if kind == "edit" and file.exists() else None
    if kind == "edit" and file.exists():
        hist = folder / ".history"
        hist.mkdir(exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        snap, i = hist / f"{stamp}.py", 0
        while snap.exists():
            i += 1
            snap = hist / f"{stamp}_{i}.py"
        snap.write_bytes(file.read_bytes())
    log = folder / "CHANGELOG.md"
    old = log.read_text(encoding="utf-8") if log.exists() else "# 變更紀錄\n"
    head, _, rest = old.partition("\n")
    note = (a.get("think") or ("新增" if kind == "create" else "改了程式")).replace("\n", " ")
    log.write_text(f"{head}\n\n## [{new}]\n\n- {note}\n{rest}", encoding="utf-8")
    trigger = view.last_event
    (folder / ".local").mkdir(exist_ok=True)
    with (folder / ".local" / "lineage.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"version": new, "parent": parent, "trigger": trigger, "kind": kind,
                            "persona": rec.persona["id"], "run_id": rec.run_id,
                            "sha": _sha(str(a.get("code") or "").encode()),
                            "parent_sha": _sha(old_code) if old_code is not None else None}, ensure_ascii=False) + "\n")
    view.last_event = rec.event(module=folder.name, ver=new, kind="edit", handler=kind, role=None, caller=None,
                                args=[], result=None, ms=0, ok=True, error=None,
                                tags={"parent": parent, "trigger": trigger, "version": new})


def right_click(core, view: SimView, rec: Recorder, target) -> None:
    """右鍵一個模組：跟網頁面板一樣問每個提供 menu.module 的模組（主控面板 panel_menu.items），人物挑一項就按下去。
    挑的那一項是「版本」模組的分岔（D187）時，族譜多出來的 kind "fork" 各記一筆 edit 事件（parent＝回去的那一版），
    trigger 是右鍵之前最後一筆事件（多半是那次出錯的按下）。"""
    before = view.last_event
    picks, labels = [], []
    for provider, value in core.each("menu.module", target):
        for item in value if isinstance(value, list | tuple) else ():
            if isinstance(item, list | tuple) and len(item) == 2 and all(isinstance(x, str) for x in item):
                picks.append((provider, item[1]))
                labels.append(item[0])
    if not labels:
        view.logs.append(f"（右鍵『{target.name}』沒有任何選項）")
        return
    a = view.decide({"kind": "menu", "module": target.name, "items": labels, "logs": view._recent_logs()})
    if a.get("do") != "pick" or a.get("item") not in labels:
        if a.get("do") != "cancel":
            rec.bad = "invalid"
        return
    provider, handler = picks[labels.index(a["item"])]
    seen = len(_lineage(target.folder))
    core.press(provider, handler, (target,), quiet=True)
    for row in _lineage(target.folder)[seen:]:
        if row.get("kind") != "fork":
            continue
        view.last_event = rec.event(module=target.name, ver=row["version"], kind="edit", handler="fork", role=None,
                                    caller=None, args=[], result=None, ms=0, ok=True, error=None,
                                    tags={"parent": row.get("parent"), "trigger": before, "version": row["version"],
                                          "from": row.get("from")})
    core.rescan()


def build_core(home: Path, view: SimView, rec: Recorder):
    os.environ["IPLOT_EVENT_SOURCE"] = "synthetic"
    tags = {"persona": rec.persona["id"], "run_id": rec.run_id, "task": rec.persona.get("task")}
    if getattr(rec, "variety", None):
        tags |= {"seed": rec.variety["seed"], "style": rec.variety["style"]}
    os.environ["IPLOT_EVENT_TAGS"] = json.dumps(tags, ensure_ascii=False)
    sys.path.insert(0, str(home / "modules" / "核心"))
    from core.core import Core, load_config  # noqa: PLC0415  要先把沙盒裡的核心放進 sys.path

    native = (home / "modules" / "核心" / "core" / "events.py").is_file()  # 核心自己會記事件（kernel/events，D182）
    rec.native = native

    class SimCore(Core):
        """真的核心。核心還不會記事件時（kernel/events 之前），這裡照同一個格式代記按下與角色呼叫。"""

        def press(self, info, handler="run", args=(), quiet=False, **kw):
            if native:
                return super().press(info, handler, args, quiet, **kw)
            caller = self.running[-1].name if self.running else None
            role = next((r for r, h in info.provides if h == handler), None) if handler != "run" else None
            t0 = time.time()
            result = super().press(info, handler, args, quiet)
            err = result.error.kind if result.error is not None else None
            view.last_event = rec.event(
                module=info.name, ver=_ver(info.folder), kind="call" if role else "press", handler=handler,
                role=role, caller=caller, args=[type(x).__name__ for x in args],
                result=_shape(getattr(result, "value", None)), ms=round((time.time() - t0) * 1000),
                ok=result.ok, error=err)
            return result

    if native:
        from core import events  # noqa: PLC0415
        rec.core_run = events.RUN  # 頁面上的呼叫用核心同一個 run 編號，連得起來
    config, _ = load_config(home / "config.py")
    core = SimCore(home, config, view)
    view.core = core
    return core


def main_screen(core, view):
    if view.where:
        mods = core.children_of(view.where[-1])
    else:
        mods = [m for g in core.top() for m in g.modules]
    return mods, {"kind": "panel", "where": [m.title for m in view.where],
                  "modules": [{"name": m.name, "title": m.title, "desc": (m.description or "")[:80],
                               "has_children": m.has_children, "runnable": m.has_run,
                               **({"mine": True} if m.name in view.rec.own else {})} for m in mods],
                  "logs": view._recent_logs(), **({"code": view.pop_code()} if view.code else {})}


def guard_outside(rec) -> None:
    """模擬不准對外寫東西：urllib 只准 GET（工作坊、更新讀清單照常），瀏覽器不真的開（只記一筆）。
    iPLoT 隨附模組目前沒有任何 POST；這層是給人物自己寫的模組與之後的新模組。"""
    import urllib.request  # noqa: PLC0415
    import webbrowser  # noqa: PLC0415

    real = urllib.request.urlopen

    def urlopen(url, data=None, *a, **kw):
        method = url.get_method() if isinstance(url, urllib.request.Request) else ("POST" if data else "GET")
        if method != "GET":
            rec.step(screen="blocked", what=f"urllib {method}")
            raise PermissionError("模擬環境不准對外送資料")
        return real(url, data, *a, **kw)

    urllib.request.urlopen = urlopen
    webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = (
        lambda url, *a, **kw: rec.step(screen="browser", url=str(url)[:200]) or True)
    os.environ["CW_NO_INSTALL"] = "1"  # 課程作業不建 venv、不跑 pip


class Hint:
    """主面板上的「你可能想按」：意外引擎給建議，記下顯示了什麼、人物按了什麼（設計稿第 1 階段）。"""

    def __init__(self, engine, out: Path, rec: Recorder):
        self.engine, self.rec, self.prev, self.n, self.open = engine, rec, None, 0, None
        self.file = (out / "surprise.jsonl").open("a", encoding="utf-8")

    def show(self, mods, screen) -> dict | None:
        names = [m.name for m in mods if m.has_run]
        if not names:
            return None
        shown = self.engine.suggest(self.prev, names)
        titles = {m.name: m.title for m in mods}
        # 真人看到的是骰子記號，不是機率；人物也一樣只看得到這些
        screen["suggest"] = [{"module": s["module"], "title": titles[s["module"]], "dice": s["surprise"]}
                             for s in shown["slots"]]
        self.open = shown  # 人物看到了、還沒做決定（他可能就這樣離開）
        return shown

    def after(self, shown: dict, pressed) -> None:
        self.open = None
        chosen = pressed if pressed in {s["module"] for s in shown["slots"]} else None
        row = self.engine.feedback(shown, chosen) | {
            "run": self.rec.run_id, "persona": self.rec.persona["id"], "task": self.rec.persona.get("task"),
            "n_before": self.n, "pressed": pressed, "source": "synthetic"}
        self.file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.file.flush()
        if pressed:
            self.engine.observe(self.prev, pressed)
            self.prev, self.n = pressed, self.n + 1

    def close(self, seen: bool):
        if self.open is not None and seen:  # 看到建議之後就離開（quit）：也算一次，什麼都沒按；步數用完那次沒看到，不算
            self.after(self.open, None)
        self.file.close()


def _sandbox(persona: dict, run_id: str, keep: Path | None = None) -> tuple[Path, Path]:
    """全新的沙盒：家目錄、人物自己電腦上的檔案、iPLoT 副本；回（沙盒, iPLoT 資料夾）。
    keep：同一個人每段都用這個資料夾。已經有 iPLoT 就接著用（他上一段做的模組、改的程式、資料都還在），不重建。"""
    sandbox = keep or Path(os.environ.get("SIM_SANDBOX", "/tmp")) / f"iplot-sim-{persona['id']}-{run_id}"
    os.environ["HOME"] = str(sandbox / "home")  # 模組看到的家目錄（行事曆的 ~/Documents/行事曆 等）也在沙盒裡
    if keep and (sandbox / "iPLoT").is_dir():
        os.chdir(sandbox / "iPLoT")
        return sandbox, sandbox / "iPLoT"
    (sandbox / "home" / "Documents").mkdir(parents=True)
    for rel, body in persona.get("files", {}).items():  # 人物自己電腦上已經有的檔案（作業、筆記）
        p = sandbox / "home" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    home = make_home(sandbox)
    os.chdir(home)
    return sandbox, home


def _drop_secrets() -> None:
    """大腦的 client 已經建好，憑證與 API 網址從環境變數拿掉：模組另開的子程序看不到。
    名字含 KEY、TOKEN、SECRET、PASSWORD、CREDENTIAL 的都拿掉（GITHUB_TOKEN、AWS_SECRET_ACCESS_KEY…）。
    同一個程序裡跑的模組碼仍摸得到 client 物件（與 /proc/self/environ），這裡擋不住；要真的隔開得讓模組在另一個程序跑。"""
    for k in [k for k in os.environ if risky(k)]:
        del os.environ[k]


def risky(name: str) -> bool:
    """像憑證或 API 網址的環境變數名字（daily.py 給子程序的環境也用這個濾）。"""
    return any(w in name.upper() for w in ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "BASE_URL",
                                           "ANTHROPIC", "SIM_LLM_URL"))


def _load_own(sandbox: Path, rec: Recorder) -> None:
    """同一個人上一段做的、改的模組（存在沙盒裡、iPLoT 資料夾外面，模組看不到）。"""
    f = sandbox / "own.json"
    if f.exists():
        d = json.loads(f.read_text(encoding="utf-8"))
        rec.own, rec.edited = set(d.get("own", [])), set(d.get("edited", []))


def _save_own(sandbox: Path, rec: Recorder) -> None:
    (sandbox / "own.json").write_text(json.dumps({"own": sorted(rec.own), "edited": sorted(rec.edited)},
                                                 ensure_ascii=False), encoding="utf-8")


def _native_events(home: Path, rec: Recorder) -> None:
    """核心自己寫的事件併進同一個 events.jsonl，補上 origin；併過就刪，同一個人的下一段不會再併一次。"""
    for f in sorted((home / ".local" / "events").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(json.JSONDecodeError, AttributeError, TypeError):
                r = json.loads(line)
                if org := rec.origin(r.get("module")):
                    r["tags"] = {**(r.get("tags") or {}), "origin": org}
                    line = json.dumps(r, ensure_ascii=False)
            rec.events.write(line + "\n")
            rec.n_events += 1
        f.unlink()


def _create(core, view: SimView, rec: Recorder, home: Path, a: dict, target) -> None:
    parent = view.where[-1].folder if view.where else home / "modules"
    folder = core.create(parent, str(a["name"]))
    if folder:
        rec.own.add(folder.name)
    # 實際建出來的名字（撞名時核心可能改名、或建不成）：統計「新增了幾個、之後有沒有再用」看這一筆
    rec.step(screen="created", asked=str(a["name"]), module=folder.name if folder else None, ok=bool(folder))
    if not folder:
        return
    if a.get("code"):
        (folder / "iplot.py").write_text(str(a["code"]), encoding="utf-8")
        personal_version(folder, rec, view, a, kind="create")
        core.rescan()


def _view_code(core, view: SimView, rec: Recorder, home: Path, a: dict, target) -> None:
    code = target.file.read_text(encoding="utf-8", errors="replace") if target.file.exists() else ""
    view.code = {"module": target.name, "text": code[:4000] + ("\n…（後面省略）" if len(code) > 4000 else "")}


def _edit_code(core, view: SimView, rec: Recorder, home: Path, a: dict, target) -> None:
    if not a.get("code"):
        view.logs.append("（沒有改：edit_code 要附上改好的完整 code）")
        return
    if target.name not in rec.own:
        rec.edited.add(target.name)
    personal_version(target.folder, rec, view, a, kind="edit")  # 先存舊版、記族譜，再蓋過去
    target.file.write_text(str(a["code"]), encoding="utf-8")  # 人自己改原始碼（iPLoT 的本意）
    view.logs.append(f"（已存檔：{target.name} 的 iplot.py）")  # 真人在編輯器按儲存時看得到
    core.rescan()


def _trash(core, view: SimView, rec: Recorder, home: Path, a: dict, target) -> None:
    core.action("trash", target.folder)
    core.rescan()


# 主面板上 press、enter 以外的動作：（要不要有對象, 怎麼做）
ACTS = {"back": (False, lambda core, view, *_: view.where and view.where.pop()),
        "create": (False, _create), "view_code": (True, _view_code), "edit_code": (True, _edit_code),
        "menu": (True, lambda core, view, rec, home, a, target: right_click(core, view, rec, target)),
        "trash": (True, _trash)}


def _why_not(view: SimView, a: dict, target, fn, need) -> str:
    """「沒有這個動作」後面那一句：為什麼、可以改做什麼（只說「沒有」，qwen 會一直重試同一個）。"""
    do = a.get("do")
    if do in ("press", "enter") and not a.get("module"):
        return "要寫是哪一個模組（module）"
    if do in ("press", "enter") and target is None:
        back = "；它如果在上一層，先 back" if getattr(view, "where", None) else ""
        return f"這一層找不到叫「{a.get('module')}」的模組，名字要跟畫面上的一字不差{back}"
    if do == "enter":
        return f"「{target.name}」底下沒有子模組，要執行它請用 press"
    if fn is None:
        return f"這個畫面能做的是 press、enter、{'、'.join(ACTS)}"
    if need:
        return f"找不到叫「{a.get('module') or a.get('name') or ''}」的模組，名字要跟畫面上的一字不差"
    return "create 要附上新模組的 name"


def _act(core, view: SimView, rec: Recorder, home: Path, a: dict, target) -> None:
    """主面板上的一個動作（press、enter 以外）。"""
    need, fn = ACTS.get(a.get("do"), (None, None))
    if fn is None or (need and target is None) or (a.get("do") == "create" and not a.get("name")):
        # 開頭固定（repair.py、halluc.py 認這幾個字）
        view.logs.append(f"（沒有這個動作：{_brief(a, 120)}。{_why_not(view, a, target, fn, need)}）")
        rec.bad = "invalid"
        return
    fn(core, view, rec, home, a, target)


def _start(persona: dict, steps: int, seed, avoid):
    run_id = secrets.token_hex(4)
    while run_id in (avoid or ()):
        run_id = secrets.token_hex(4)
    if seed is None:
        return run_id, None, persona
    from variety import Variety  # noqa: PLC0415

    var = Variety(seed, persona, steps)
    return run_id, var, var.persona(persona)


def session(persona: dict, brain, out: Path, steps: int, surprise=None, seed: int | None = None,
            avoid: set | None = None, keep: Path | None = None) -> dict:
    """surprise：意外引擎（surprise.Surprise）；給了就在主面板多一排建議，記在 out/surprise.jsonl。
    seed 有給就照 variety.py 抽「這次的狀況」與意外；avoid 是不准用的 run 編號（考卷來源）。
    keep：這個人自己的資料夾，每段接著用（見 _sandbox）。"""
    run_id, var, persona = _start(persona, steps, seed, avoid)
    sandbox, home = _sandbox(persona, run_id, keep)
    _drop_secrets()
    rec = Recorder(out, persona, run_id)
    _load_own(sandbox, rec)
    rec.variety = var.describe() if var else None
    guard_outside(rec)
    if var:
        var.break_one(home, rec)
    view = SimView(brain, rec, steps)
    brain.start(persona)
    core = build_core(home, view, rec)
    core.rescan()
    status = "done"
    hint = Hint(surprise, out, rec) if surprise else None
    try:
        while True:
            if var:
                var.tick(core, view, rec, home, steps - view.left)
            mods, screen = main_screen(core, view)
            shown = hint.show(mods, screen) if hint and not view.where else None
            a, view.pending = view.pending or view.decide(screen), None
            by_name = {m.name: m for m in mods}
            do, target = a.get("do"), by_name.get(a.get("module"))
            if var and do == "press":  # 只有按下會手滑；enter 滑到沒有子模組的會變成模擬器自己的假錯誤
                target = var.slip(mods, target, rec)
            if shown is not None:
                hint.after(shown, target.name if do == "press" and target else None)
            if do == "press" and target:
                core.press(target)
            elif do == "enter" and target and target.has_children:
                view.where.append(target)
            else:
                _act(core, view, rec, home, a, target)
    except SessionOver:
        pass
    except Exception:  # noqa: BLE001  模擬器自己壞了：記下來換下一個人物
        status = "crashed"
        rec.step(screen="crash", error=traceback.format_exc()[-2000:])
    finally:
        if hint:
            hint.close(seen=view.quit)
        if getattr(rec, "native", False):
            _native_events(home, rec)
        rec.close()
        _save_own(sandbox, rec)
        sys.path.remove(str(home / "modules" / "核心"))
        for name in [n for n in sys.modules if n.split(".")[0] in ("core", "ui")]:
            del sys.modules[name]
    return {"persona": persona["id"], "run_id": run_id, "status": status, "events": rec.n_events,
            "steps": steps - view.left, "usage": brain.usage(), "sandbox": str(sandbox),
            **({"variety": rec.variety} if var else {})}


def _with_task(persona: dict, i: int) -> dict:
    """人物這一次「今天要做的事」：tasks 裡第 i 件（沒有 tasks 就用 today）。大腦只看到這一件。"""
    tasks = persona.get("tasks") or [persona["today"]]
    p = {k: v for k, v in persona.items() if k != "tasks"}
    p["today"], p["task"] = tasks[i % len(tasks)], i % len(tasks)
    return p


PRINT = threading.Lock()


def _emit(row: dict) -> None:
    """一段的結果印成一行。幾個執行緒同時印會黏成一行；daily.py 從這些行算錢（finished），一行要一次寫完。"""
    with PRINT:
        sys.stdout.write(json.dumps(row, ensure_ascii=False) + "\n")
        sys.stdout.flush()


CHILD_TIMEOUT = 1800  # 一個人一段最多幾秒
REAP_TIMEOUT = 10  # 殺掉之後最多再等它幾秒


class _Done:
    def __init__(self, stdout: str, stderr: str, timed_out: bool):
        self.stdout, self.stderr, self.timed_out = stdout, stderr, timed_out


def _child(cmd: list[str], input: str | None = None) -> _Done:
    """跑一個人物的子程序。逾時就殺掉（POSIX 連它開的程序整組）、回 timed_out，不丟例外：
    12/06 有人按「重新啟動」後子程序卡到逾時，例外把整輪 sim.py 帶走，其他人的軌跡都沒併。
    輸出寫進暫存檔、不用管線：跑出群組的後代（自己開新 session、Windows 的孫程序）拿著也不會讓這裡等不完。"""
    group = hasattr(os, "killpg")
    box = Path(tempfile.mkdtemp(prefix="sim-child-"))
    try:
        with (box / "out").open("w+", encoding="utf-8", errors="replace") as fo, \
                (box / "err").open("w+", encoding="utf-8", errors="replace") as fe:  # 解不開的字換掉，不丟例外
            proc = subprocess.Popen(cmd, cwd=HERE, encoding="utf-8", stdin=subprocess.PIPE, stdout=fo, stderr=fe,
                                    start_new_session=group)
            with contextlib.suppress(OSError):  # 子程序一開始就死掉時寫不進去，照樣往下收
                proc.stdin.write(input or "")
            with contextlib.suppress(OSError):
                proc.stdin.close()
            try:
                proc.wait(timeout=CHILD_TIMEOUT)
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
            # 逾時要殺它；正常結束也收掉它留在同一群組的後代。自己另開 session 的後代收不到（Windows 正常結束時都不收）
            if group:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
            elif timed_out:  # Windows 沒有程序群組：只殺得到這一層
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=REAP_TIMEOUT)
            fo.seek(0)
            fe.seek(0)
            out, err = fo.read(), fe.read()
    finally:
        shutil.rmtree(box, ignore_errors=True)  # Windows 上還被後代開著的檔刪不掉，留在暫存區
    if timed_out:
        err += f"\n（超過 {CHILD_TIMEOUT} 秒，{'整組' if group else '子程序'}殺掉）"
    return _Done(out, err, timed_out)


def _merge(out: Path, parts: list[Path]) -> None:
    """每個子程序寫自己的資料夾（平行時才不會互相插行），最後併成一份。"""
    for name in ("events.jsonl", "trace.jsonl", "surprise.jsonl"):
        with (out / name).open("a", encoding="utf-8") as dst:
            for d in parts:
                f = d / name
                if f.exists():
                    dst.write(f.read_text(encoding="utf-8"))


def _home_root(parts_root: Path) -> Path:
    """每個人自己的 iPLoT 放哪：有 SIM_SANDBOX（daily.py 給的沙盒）就放那裡，不跟別人的輸出（parts/）擺在一起。"""
    return Path(os.environ["SIM_SANDBOX"]) if os.environ.get("SIM_SANDBOX") else parts_root


def _units(jobs: list, keep_home: bool, parts_root: Path) -> list[list]:
    """要平行跑的單位：平常一段一個；--keep-home 時同一個人的幾段排在一起、依序跑（第 r 段接著第 r-1 段的資料夾）。"""
    if not keep_home:
        return [[x] for x in enumerate(jobs)]
    by_p: dict[str, list] = {}
    for k, (p, r) in enumerate(jobs):
        by_p.setdefault(p["id"], []).append((k, (p, r)))
    for pid in by_p:  # 上一次留下的同名資料夾不接著用
        shutil.rmtree(_home_root(parts_root) / f"{pid}-home", ignore_errors=True)
    return list(by_p.values())


def _take_secret() -> dict | None:
    """daily.py 給的金鑰檔（SIM_KEY_FILE）：讀出來就刪檔、拿掉變數，之後只放在記憶體裡，用管線交給每個人物的子程序。"""
    f = os.environ.pop("SIM_KEY_FILE", None)
    if not f:
        return None
    secret = json.loads(Path(f).read_text(encoding="utf-8"))
    Path(f).unlink()
    return secret


def _one(args, personas: list[dict]) -> None:
    """子程序：只跑一個人物的一段，印一行結果（HOME、工作目錄、sys.modules 互不干擾）。"""
    from brain import make_brain  # noqa: PLC0415

    secret = json.loads(sys.stdin.read() or "null") if args.secret_stdin else None
    persona = _with_task(next(p for p in personas if p["id"] == args.one), args.task)
    from variety import excluded  # noqa: PLC0415
    engine = None
    if args.surprise != "none":
        from surprise import Surprise, load_prior  # noqa: PLC0415
        engine = Surprise(args.surprise, eps=args.surprise_eps, temperature=args.surprise_t,
                          seed=int(hashlib.sha256(f"{args.one}-{args.task}".encode()).hexdigest()[:8], 16))
        if args.surprise_prior:
            _, bad = load_prior(engine, args.surprise_prior)
            if bad:
                print(f"--surprise-prior 略過 {bad} 行讀不懂的事件", file=sys.stderr)
    result = session(persona, make_brain(args.brain, args.model, secret), args.out.resolve(), args.steps, engine,
                     seed=args.seed, avoid=excluded(args.exclude_runs), keep=args.home_dir)
    print(json.dumps(result | {"task": persona["task"], "today": persona["today"]}, ensure_ascii=False))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--personas", type=Path, default=HERE / "personas.json")
    ap.add_argument("--only", nargs="*", help="只跑這些人物 id")
    ap.add_argument("--steps", type=int, default=30)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--brain", choices=["claude", "local", "random"], default="claude")
    ap.add_argument("--model", default=os.environ.get("SIM_MODEL", "claude-haiku-5-5"))
    ap.add_argument("--runs", type=int, default=1, help="每個人物跑幾次；第 r 次做 tasks 裡第 r 件事（輪流）")
    ap.add_argument("--jobs", type=int, default=1, help="同時跑幾個人物（各自一個子程序、一個沙盒）")
    ap.add_argument("--one", help="（內部用）在子程序裡只跑這一個人物")
    ap.add_argument("--task", type=int, default=0, help="（內部用）這次做第幾件事")
    ap.add_argument("--task-start", type=int, default=0, help="第 r 次改做 tasks 裡第 start+r 件事（每天一批用，輪到不同的事）")
    ap.add_argument("--seed", type=int, help="給了就每次 session 抽不同的狀況與意外（variety.py），第 k 個是 seed*10000+k")
    ap.add_argument("--exclude-runs", type=Path, help="考卷來源的 run 清單（JSON 的 runs），新的 run 編號不准跟它們一樣")
    ap.add_argument("--surprise", choices=["none", "off", "on", "random"], default="none",
                    help="none（預設）沒有建議，跟以前一樣；主面板多一排建議：off 只給最常按的、on 有神經元自己挑的意外、random 意外隨便抽（對照）")
    ap.add_argument("--surprise-prior", type=Path, help="先用這份 events.jsonl 教神經元大家通常怎麼走")
    ap.add_argument("--surprise-eps", type=float, default=0.1)
    ap.add_argument("--surprise-t", type=float, default=1.0)
    ap.add_argument("--keep-home", action="store_true",
                    help="同一個人的每一段依序跑、接著用他自己的 iPLoT 資料夾（第 2 段看得到第 1 段做的模組）")
    ap.add_argument("--home-dir", type=Path, help="（內部用）這個人自己的資料夾")
    ap.add_argument("--secret-stdin", action="store_true", help="（內部用）金鑰從標準輸入讀")
    ap.add_argument("--task-has", help="只做 tasks 裡含這段字的那一件（例如「改壞」）；沒有這件事的人物不跑")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    personas = json.loads(args.personas.read_text(encoding="utf-8"))
    if args.one:  # 每個人物一個子程序：HOME、工作目錄、sys.modules 互不干擾
        _one(args, personas)
        return
    wanted = [p for p in personas if not args.only or p["id"] in args.only]
    jobs = [(p, args.task_start + r) for r in range(args.runs) for p in wanted]
    if args.task_has:  # 指定那一件事：每個有這件事的人物跑 --runs 次，都做那一件
        jobs = [(p, i) for p in wanted for i, t in enumerate(p.get("tasks") or []) if args.task_has in t
                for _ in range(args.runs)]
    parts_root = args.out.resolve() / "parts"
    secret = _take_secret()

    def run(numbered):
        k, (p, r) = numbered
        part = parts_root / f"{p['id']}-{r}-{k}"  # k：同一件事跑好幾次（--task-has）時各自一個資料夾，不會併兩次
        part.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(HERE / "sim.py"), "--personas", str(args.personas.resolve()), "--steps",
               str(args.steps), "--out", str(part), "--brain", args.brain, "--model", args.model,
               "--one", p["id"], "--task", str(r), "--surprise", args.surprise,
               "--surprise-eps", str(args.surprise_eps), "--surprise-t", str(args.surprise_t)]
        if args.surprise_prior:
            cmd += ["--surprise-prior", str(args.surprise_prior.resolve())]
        if args.seed is not None:
            cmd += ["--seed", str(args.seed * 10000 + k)]
        if args.exclude_runs:
            cmd += ["--exclude-runs", str(args.exclude_runs.resolve())]
        if args.keep_home:
            cmd += ["--home-dir", str(_home_root(parts_root) / f"{p['id']}-home")]
        if secret:
            cmd.append("--secret-stdin")
        res = _child(cmd, input=json.dumps(secret) if secret else None)
        line = (res.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            out = json.loads(line)
        except json.JSONDecodeError:
            out = {}
        if res.timed_out:  # 卡住（例如按了重新啟動，換成整個 iPLoT 在等）：記成 timeout，不拖垮整輪
            out = {"persona": p["id"], "task": r, "status": "timeout", "stderr": res.stderr[-1500:]}
        elif "persona" not in out:  # 子程序沒印出結果（當掉或被砍）：記成 failed，附上錯誤輸出
            out = {"persona": p["id"], "task": r, "status": "failed", "stderr": res.stderr[-1500:]}
        _emit(out)
        return out, part

    units = _units(jobs, args.keep_home, parts_root)

    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = [x for unit in pool.map(lambda u: [run(x) for x in u], units) for x in unit]
    _merge(args.out, [part for _, part in results])
    summary = [res for res, _ in results]
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
