"""事件工作台：通用的「用／不要」卡片底座，不綁定任何特定任務，只要點擊就能完成並可復原。"""

import os
import pathlib
from pathlib import Path

import page_ui
import workbench

ICON = "📥"
NEEDS = ("event.happened", "app.page", "os.open", "os.reveal", "os.activate")
ROLE_NAMES = {"event.happened": "接收事件並提議卡片"}
MIN_API = 8
NET = {}
SCREEN = "投入檔案後顯示可展開的用／不要卡片，套用後可打開或復原，右上角可叫回已藏起項目"
OPEN = (".local", "開著")
LOCK_AT = 1 << 20
ALREADY = "事件工作台已經開著"
ALREADY_BEHIND = "事件工作台已經開著，在主面板後面，請把主面板移開"


def hold(path: pathlib.Path):
    """拿「開著」的鎖：拿到了寫上目前程序 pid、回打開的檔；別的程序拿著回 None（Windows 未經實機驗證）。"""
    path.parent.mkdir(exist_ok=True)
    f = open(path, "a+", encoding="utf-8")  # noqa: SIM115  開著的期間一直拿著，關頁面時才關
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(LOCK_AT)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def open_pid(path: pathlib.Path) -> int | None:
    """讀取目前開著的視窗程序 pid；讀不到回 None。"""
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _open_bench(app, initial_paths=None):
    session = workbench.Session(app)
    snap = session.ingest([Path(p) for p in initial_paths]) if initial_paths else session.snapshot()
    api = page_ui.WorkbenchApi(app, session)
    app.page("事件工作台", page_ui.render_html(snap), api)


def open_or_focus(app, folder: Path | None = None, *, hold=hold, initial_paths=None) -> None:
    """同一時間只開一個工作台視窗：已開著就叫回最前面；若拖檔進來則仍處理該批檔案（Windows 未經實機驗證）。"""
    base = Path(folder) if folder is not None else Path(app.module.folder)
    lock_path = base.joinpath(*OPEN)
    lock = hold(lock_path)
    if lock is None:
        if initial_paths:
            _open_bench(app, initial_paths)
            return
        pid = open_pid(lock_path)
        try:
            ok = bool(pid is not None and app.call("os.activate", pid))
        except Exception:  # noqa: BLE001
            ok = False
        app.log(ALREADY if ok else ALREADY_BEHIND)
        return
    try:
        _open_bench(app, initial_paths)
    finally:
        lock.close()


def run(app):
    open_or_focus(app)


def on_files(app, paths):
    open_or_focus(app, initial_paths=paths)
