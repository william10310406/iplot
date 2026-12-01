"""模擬用的「作業系統」模組（放進模擬用的 iPLoT 副本，取代真的作業系統模組）。

模擬在雲端無頭跑：打開檔案、開終端機、叫視窗到最前面都沒有對象，所以只記一筆、回一個合理的值；
垃圾桶照真的做（搬進沙盒裡的 .Trash），模組看到的結果跟在 Mac 上一樣。角色與函式名跟真的作業系統模組一致。
"""

import shutil
import time
from pathlib import Path

ICON = "🖥️"
PROVIDES = {"os.open": "open", "os.edit": "edit", "os.reveal": "reveal", "os.terminal": "terminal", "os.trash": "trash",
            "os.requirements": "requirements", "os.webview_ready": "webview_ready",
            "os.activate": "activate", "os.app_name": "app_name"}


def _note(app, what, path=None):
    app.log(f"（模擬）{what}{'：' + Path(path).name if path else ''}")


def run(app):
    app.log("作業系統：模擬環境（雲端無頭），打開檔案與終端機只記一筆。")


def open(app, path):  # noqa: A001  角色函式名跟真的作業系統模組一致
    _note(app, "打開", path)


def edit(app, path, editor, line):
    _note(app, "用編輯器打開", path)


def reveal(app, path):
    _note(app, "在 Finder 顯示", path)


def terminal(app, path):
    _note(app, "開終端機", path)


def trash(app, path):
    path = Path(path)
    bin_ = Path.home() / ".Trash"
    bin_.mkdir(parents=True, exist_ok=True)
    target = bin_ / f"{path.name}.{int(time.time() * 1000)}"
    shutil.move(str(path), str(target))
    return target


def requirements(app):
    return ""


def webview_ready(app):
    return True


def activate(app, pid):
    return True


def app_name(app, name):
    return None
