"""過渡用（D201）：「更新」換掉磁碟上的核心之後、重新啟動之前，記憶體裡的面板還是 1.0–1.2，它開的工作程序卻已經是這一份，
兩邊說的話不一樣，連「重新啟動」都按不動。所以被舊面板叫起來的工作程序照舊用 pickle 跟它說話。
只有工作程序用、讀的只有開它的那個面板；而且只准建出列出來的幾種資料，不是什麼都執行。面板那一頭（pipe.py）完全不讀 pickle。"""

import builtins
import io
import pickle
from typing import Any

from .pipe import RECORDS, BadMessage, Pipe


class _Listed(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if module == "core.types" and name in RECORDS:
            return RECORDS[name]
        found = getattr(builtins, name, None) if module == "builtins" else None
        if (isinstance(found, type) and issubclass(found, Exception)) or (
                module.split(".")[0] == "pathlib" and name in ("PosixPath", "WindowsPath")):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"{module}.{name}")


class OldPipe(Pipe):
    def dumps(self, message: Any) -> bytes:
        return pickle.dumps(message)

    def loads(self, data: bytes) -> Any:
        try:
            return _Listed(io.BytesIO(data)).load()
        except (pickle.UnpicklingError, ValueError, TypeError, LookupError, AttributeError, EOFError) as exc:
            raise BadMessage(str(exc)) from exc
