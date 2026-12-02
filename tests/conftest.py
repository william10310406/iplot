import dataclasses
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

from core import scan
from core.scan import module_info
from core.types import DEFAULT_CONFIG

DEFAULT_SRC = 'def run(app):\n    print("ok")\n'
# 網頁面板在隨附的「主控面板」裡（D162）：它的檔照模組的規矩用 import panel_web 互相找，測試也這樣 import
PANEL_DIR = Path(__file__).resolve().parents[1] / "modules" / "主控面板"
sys.path.insert(0, str(PANEL_DIR))


def make_module(parent, name, src=DEFAULT_SRC):
    """在 parent 底下建資料夾 name 並寫入 iplot.py，回傳資料夾。換行照 src 寫（Windows 的文字模式不會把 \\n 換成 \\r\\n）。"""
    folder = parent / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "iplot.py").write_text(src, encoding="utf-8", newline="\n")
    return folder


def headless() -> bool:
    """Linux 而且沒有 DISPLAY、也沒有 WAYLAND_DISPLAY：Tk 開不了視窗是預期中的。"""
    return sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def new_tk(make=None, *, module_level=False):
    """建一個 Tk（make 預設是當下的 tkinter.Tk）回傳。開不起來時，只有 headless() 才以「沒有顯示器」跳過；
    其他情況的 TclError 照原本 Tcl 的訊息丟出去，讓測試失敗——macOS、Windows 沒有「沒有顯示器」這回事。"""
    import tkinter

    try:
        return (make or tkinter.Tk)()
    except tkinter.TclError:
        if headless():
            pytest.skip("沒有顯示器", allow_module_level=module_level)
        raise


class FakeView:
    """不開視窗的 View：依序記錄事件，對話框回固定答案。"""

    answer = ...  # ask 的答案：... 表示回 default；測試可以設成字串，或 None（按了取消）

    def __init__(self):
        self.events = []
        self.confirmed, self.answers = [], []  # confirm 問過的句子；依序要回的答案，用完之後回 True

    @property
    def asks(self):
        return [e[1] for e in self.events if e[0] == "ask"]

    @property
    def logs(self):
        return [e[1] for e in self.events if e[0] == "log"]

    @property
    def shows(self):
        return [e[1] for e in self.events if e[0] == "show"]

    @property
    def reports(self):
        return [e[1] for e in self.events if e[0] == "report"]

    def show(self, groups):
        self.events.append(("show", groups))

    def log(self, text):
        self.events.append(("log", text))

    def report(self, error):
        self.events.append(("report", error))

    def ask(self, prompt, default=""):
        self.events.append(("ask", prompt))
        return default if self.answer is ... else self.answer

    def confirm(self, prompt):
        self.confirmed.append(prompt)
        return self.answers.pop(0) if self.answers else True

    def page(self, title, html, api):
        self.events.append(("page", (title, html, api)))

    def choose_files(self):
        return [Path("/f")]

    def choose_folder(self):
        return Path("/d")


class FakeApp:
    """模組拿到的 app 的替身：記下 log、confirm、page、rescan；設定用關鍵字給（update_url=…）。"""

    def __init__(self, home, version="0.4.9", **config):
        self.home, self.version = home, version
        self.config = dataclasses.replace(DEFAULT_CONFIG, **config)
        self.logs, self.confirms, self.answers, self.pages, self.rescans = [], [], [], [], 0

    def log(self, text):
        self.logs.append(text)

    def confirm(self, prompt):
        self.confirms.append(prompt)
        return self.answers.pop(0) if self.answers else True

    def page(self, title, html, api=None):
        self.pages.append((title, html, api))

    def rescan(self):
        self.rescans += 1


class FakeCore:
    """只記錄呼叫的假 Core，給 test_app 用。"""

    def __init__(self, home, config, view):
        self.home, self.config, self.view = home, config, view
        self.memories = {}
        self.calls = []

    def top(self):
        return tuple(scan.find_modules(self.roots()))

    @staticmethod
    def children_of(info):
        return tuple(scan.find_children(info.folder, info.root))

    def providers(self, role):
        return []

    @staticmethod
    def describe(error):
        from core.errors import describe
        return describe(error)

    def roots(self):
        return scan.roots_from_config(self.home, self.config.roots)

    def run_by_name(self, name, near=None):
        self.calls.append(("run_by_name", name))
        return "result"

    def rescan(self):
        self.calls.append(("rescan",))

    def action(self, name, *args):
        self.calls.append(("action", name, *args))
        return "value"


class FakeEvent:
    """pywebview 的事件：用 += 掛處理函式。"""

    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class FakeWindow:
    """不開視窗的 pywebview 視窗：evaluate_js 的字串存進 js，檔案對話框回 dialog_result。"""

    def __init__(self, title, kw):
        self.title, self.kw = title, kw
        self.js, self.dialogs, self.dialog_result, self.js_error = [], [], None, None
        self.shown, self.destroyed = False, False  # show()／hide()／destroy() 只記狀態
        self.exposed = {}  # expose() 加的函式：名字（__name__）→ 函式
        self.events = types.SimpleNamespace(loaded=FakeEvent(), closing=FakeEvent(), closed=FakeEvent())

    def show(self):
        self.shown = True

    def hide(self):
        self.shown = False

    def destroy(self):
        self.destroyed = True

    def expose(self, *functions):
        for fn in functions:
            self.exposed[fn.__name__] = fn

    def evaluate_js(self, script):
        if self.js_error and script.startswith(self.js_error):  # 模擬頁面那一頭的 JS 丟例外
            raise FakeWebview.JavascriptException(script[:40])
        self.js.append(script)

    def create_file_dialog(self, *args, **kw):
        self.dialogs.append((args, kw))
        return self.dialog_result

    def fire(self, name):
        for handler in getattr(self.events, name).handlers:
            handler()

    def calls(self, name):
        """推給頁面的 iplot.<name>(…) 呼叫，每筆是解析過的參數清單。"""
        head = f"iplot.{name}("
        return [json.loads("[" + j[len(head):-1] + "]") for j in self.js if j.startswith(head)]


class FakeWebview:
    """假的 webview 套件：create_window 回 FakeWindow；start 立刻觸發 loaded 然後回傳。"""

    class JavascriptException(Exception):
        pass

    class WebViewException(Exception):
        pass

    class FileDialog:
        OPEN, FOLDER, SAVE = 10, 20, 30

    def __init__(self):
        self.windows = []

    def create_window(self, title, **kw):
        self.windows.append(FakeWindow(title, kw))
        return self.windows[-1]

    def start(self):
        self.windows[0].fire("loaded")


def until(condition, timeout=3.0):
    """等到 condition() 成立（另一條執行緒在做事的時候用）；逾時就失敗。"""
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "等太久了"
        time.sleep(0.005)


@pytest.fixture(autouse=True)
def _restore_excepthooks(monkeypatch):
    """main.main() 會裝全域的例外處理（ui/errlog.install）：每個測試之後換回原本的。"""
    import threading

    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)


@pytest.fixture(autouse=True)
def _no_boot_hook(monkeypatch):
    """ui/start.py 的 main() 會設 Core.up（第一次畫出模組時記 .good，D173）：每個測試之後拿掉，別的測試的重掃才不會去記。"""
    from core.core import Core

    monkeypatch.setattr(Core, "up", None)


@pytest.fixture
def panel(home):
    """接好 Core、跑過 run() 的 WebPanel：假的 webview，不開視窗；啟動時的重掃已經做完。"""
    from panel_web import WebPanel

    from core.core import Core

    p = WebPanel(home, "0.4.0", False, webview=FakeWebview())
    p.offer.muted = True  # 自動問「要回報嗎？」會等頁面回答：測它的測試（test_offer.py）自己打開
    p.attach(Core(home, DEFAULT_CONFIG, p))
    p.run()
    p.wait()
    return p


@pytest.fixture
def home(tmp_path):
    """假的 iPLoT 程式資料夾：tmp/iPLoT，裡面有空的 modules/。"""
    h = tmp_path / "iPLoT"
    (h / "modules").mkdir(parents=True)
    return h


@pytest.fixture
def info(home):
    return module_info(make_module(home / "modules", "A"), home / "modules", "here")


@pytest.fixture
def fake_core(home):
    return FakeCore(home, DEFAULT_CONFIG, FakeView())


@pytest.fixture
def view():
    return FakeView()


@pytest.fixture(autouse=True)
def _no_start_wait(monkeypatch):
    """行事曆、主控面板、互通的 nav.py 另開程序之後等 IPLOT_START_WAIT 秒看它有沒有馬上出錯結束（D160 第 3 條）。
    測試裡的 popen 多半是假的、不回程序物件：預設不等；要測等待的測試自己把 wait 傳進去（tests/test_spawn.py）。"""
    monkeypatch.setenv("IPLOT_START_WAIT", "0")


def git_in(repo, *args):
    """在暫時的 git repo 裡跑 git（測審查機器人用）：身分、HOME 都指到 repo，不吃本機的設定。"""
    import subprocess
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(repo)}
    subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=repo, check=True, capture_output=True, env=env)
