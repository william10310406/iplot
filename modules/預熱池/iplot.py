"""預熱池：先開好一個等著的工作程序（Python、核心、網頁視窗的套件都先載好），按下模組時直接用它，視窗早大約 0.14 秒出來（D184）。
每個程序還是只跑一個模組、跑完就結束，模組之間照樣互不影響（D161）。核心的檔改了，等著的那一個就丟掉、照新的再開。
iPLoT 開起來時主控面板問一次「誰提供 worker.spawn」，把這裡的 popen 交給核心；不要它就把這個資料夾移到垃圾桶、重新啟動 iPLoT，照舊每按一次才開程序。"""
import contextlib
import importlib.util
import subprocess
import threading
from pathlib import Path

ICON = "🔥"
PROVIDES = {"worker.spawn": "spawner"}
# 工作坊裝來的模組要提供這個角色時，「要允許嗎？」用這個名字說（D166）
ROLE_NAMES = {"worker.spawn": "按下模組時開程序的方式（預熱池）"}
HELLO = ("預熱池：開著 iPLoT 的時候，旁邊會有一個先準備好的程序等著，按下模組時直接用它，視窗出來得比較快。"
         "開 iPLoT 後第一次按下之後才開始準備；核心改了會自動換新的。不要它的話，到 Finder 把 iPLoT 資料夾裡的 modules/預熱池 移到垃圾桶，重新啟動 iPLoT。")
# 等著的程序跑的是這一段：先載網頁視窗的套件（裝在 lib 的話，連同它在 macOS 上用的 pyobjc），再照原樣跑核心要它跑的那一段 -c。
# 核心那一段會先 import 核心、再等主程序送工作來；主程序在送工作之前就關了（iPLoT 關掉、這一個被丟掉），就安靜結束。
WRAP = """import sys
code, lib = sys.argv.pop(1), sys.argv.pop(1)
if lib:
    sys.path.insert(0, lib)
    for name in ("webview", "AppKit", "Foundation", "WebKit"):  # 後三個是 macOS 上 pywebview 開視窗用的（pyobjc）；別的系統沒有就跳過
        try:
            __import__(name)
        except Exception:
            pass
    sys.path.remove(lib)
try:
    exec(compile(code, "<string>", "exec"), {"__name__": "__main__"})
except EOFError:
    pass
"""


def run(app):
    app.log(HELLO)


def spawner(app):
    """主控面板開起來時叫一次：回一個代替 subprocess.Popen 的函式，核心開工作程序時用它。"""
    return Pool(_lib()).popen


def _lib() -> str:
    """網頁視窗的套件（pywebview）所在的資料夾；這個程序找不到它就回空字串，等著的程序就不先載。"""
    spec = importlib.util.find_spec("webview")
    origin = getattr(spec, "origin", None)
    return str(Path(origin).parent.parent) if origin else ""


def _stamp(folder: str) -> tuple:
    """folder 底下每個 .py 的（路徑, 修改時間, 大小）；點開頭的資料夾（.local、.history）不算。改了任何一個，等著的程序就是舊的。"""
    found = []
    for path in sorted(Path(folder).rglob("*.py")):
        if any(part.startswith(".") for part in path.relative_to(folder).parts):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        found.append((str(path), st.st_mtime_ns, st.st_size))
    return tuple(found)


def _drop(proc) -> None:
    """不用了：關掉它的輸入，它會自己結束；另一條執行緒收屍。"""
    with contextlib.suppress(OSError, AttributeError):
        proc.stdin.close()
    threading.Thread(target=proc.wait, daemon=True).start()


class Pool:
    """一次只備一個。指令（python -c 程式碼 參數…）、工作目錄、核心的檔都跟備好時一樣，它也還活著，才拿來用；
    用掉一個就在背景再備一個。不是 -c 的指令不備，照常現開。"""

    def __init__(self, lib: str, popen=subprocess.Popen) -> None:
        self.lib, self._popen, self._lock, self._ready = lib, popen, threading.Lock(), None

    def _key(self, argv: list, kw: dict):
        if len(argv) < 4 or argv[1] != "-c":
            return None
        return tuple(argv), str(kw.get("cwd")), _stamp(argv[-1])

    def popen(self, argv: list, **kw):
        """核心要開 argv 時叫：有合用的就給備好的那一個，否則現開；之後背景再備一個。現開失敗照樣丟 OSError。"""
        key = self._key(argv, kw)
        with self._lock:
            ready, self._ready = self._ready, None
        if ready is not None and (key is None or ready[0] != key or ready[1].poll() is not None):
            _drop(ready[1])
            ready = None
        proc = ready[1] if ready is not None else self._popen(argv, **kw)
        if key is not None:
            threading.Thread(target=self.fill, args=(argv, kw, key), daemon=True).start()
        return proc

    def fill(self, argv: list, kw: dict, key) -> None:
        """照 argv 再備一個。錯誤輸出接到核心這次給的同一個記錄檔（另外開一次，核心給的那個它會自己關）；開不起來就算了，下次照常現開。"""
        kw = dict(kw)
        name = getattr(kw.get("stderr"), "name", None)
        try:
            kw["stderr"] = open(name, "ab") if isinstance(name, str) else None  # noqa: SIM115  交給 Popen 之後就關
        except OSError:
            kw["stderr"] = None
        try:
            proc = self._popen([argv[0], "-c", WRAP, argv[2], self.lib, *argv[3:]], **kw)
        except OSError:
            return
        finally:
            if kw["stderr"] is not None:
                kw["stderr"].close()
        with self._lock:
            old, self._ready = self._ready, (key, proc)
        if old is not None:
            _drop(old[1])
