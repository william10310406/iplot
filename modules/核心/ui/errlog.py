"""沒接住的例外寫進 logs/iplot.log（D150）：開機時裝的全域例外處理。只寫 iPLoT 自己的 logs/，寫不了就算了：
記錄出錯不能讓面板跟著出錯。最近的訊息、「要回報嗎？」是網頁面板（主控面板）的事，救援面板沒有（D176）。"""

import contextlib
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

# 面板開著時，別的執行緒沒接住的例外交給它（網頁面板設；tkinter 不能從別的執行緒碰，不設）
sink: Callable[[BaseException], None] | None = None


def log(home: Path, exc: BaseException) -> None:
    """例外與 traceback 寫進 logs/iplot.log；寫不了就算了。"""
    import traceback

    with contextlib.suppress(OSError, ValueError):
        (home / "logs").mkdir(exist_ok=True)
        with (home / "logs" / "iplot.log").open("a", encoding="utf-8", errors="replace") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n{''.join(traceback.format_exception(exc))}\n")


def install(home: Path) -> None:
    """全域的例外處理：主執行緒與其他執行緒沒接住的例外，照樣印在終端機，也寫進 logs/iplot.log；
    網頁面板開著的話，別的執行緒的再交給 sink 進面板。"""
    default, thread_default = sys.excepthook, threading.excepthook

    def main_hook(kind, exc, tb):
        log(home, exc)
        default(kind, exc, tb)

    def thread_hook(args):
        if args.exc_value is not None and not isinstance(args.exc_value, SystemExit):
            log(home, args.exc_value)
            if sink is not None:  # 只是排進面板的工作佇列，不會在這裡出錯
                sink(args.exc_value)
        thread_default(args)

    sys.excepthook, threading.excepthook = main_hook, thread_hook
