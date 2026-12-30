"""主程序與工作程序之間的管道（D161）。一則訊息是 4 位元組的長度加上 JSON（D201）：收的那一頭只認得下面列的幾種資料，
不會因為讀一則訊息就執行別人的程式；看不懂的一律丟 BadMessage。以前用 pickle，讀進來就能執行程式。

訊息只有四種：主程序 → 工作程序 ("start", 資料)、("res", 編號, 成功?, 值)；
工作程序 → 主程序 ("req", 編號, 名稱, 參數)、("done", Result, (變了的 memory 的 JSON 文字, 存不了的), 事件)。

JSON 沒有的種類寫成只有一個鍵的物件，鍵是種類的名字，例如 (1, 2) 是 {"tuple": [1, 2]}；字典也是（{"dict": [[鍵, 值], …]}），
所以模組自己的字典不會被看成記號。"""

import base64
import builtins
import dataclasses
import json
import math
import struct
import threading
from pathlib import Path, PurePath
from typing import Any, BinaryIO

from .text import T
from .types import Config, ErrorInfo, Meta, ModuleInfo, Result

LIMIT = 64 * 1024 * 1024  # 一則訊息最多幾個位元組：送的不送、收的只看長度就拒絕，不先把內容讀進記憶體
RECORDS = {cls.__name__: cls for cls in (Config, ErrorInfo, Meta, ModuleInfo, Result)}


class NotPassable(TypeError):
    """這個值不能在程序之間傳；文字是給人看的種類，例如 function。"""


class BadMessage(ValueError):
    """對方送來的不是我們的訊息。"""


def pack(value: Any) -> Any:
    """value 換成 JSON 寫得出來的樣子；不在列出來的種類裡就丟 NotPassable。"""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value if abs(value) < 2 ** 63 else {"int": hex(value)}  # Python 不肯把幾千位的整數寫成十進位
    if isinstance(value, float):
        return value if math.isfinite(value) else {"float": str(float(value))}
    if isinstance(value, list):
        return [pack(v) for v in value]
    if isinstance(value, dict):
        return {"dict": [[pack(k), pack(v)] for k, v in value.items()]}
    for kind in (tuple, set, frozenset):
        if isinstance(value, kind):
            return {kind.__name__: [pack(v) for v in value]}
    if isinstance(value, bytes):
        return {"bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, PurePath):
        return {"path": str(value)}
    if type(value) in RECORDS.values():
        return {"record": [type(value).__name__, [pack(getattr(value, f.name)) for f in dataclasses.fields(value)]]}
    if isinstance(value, Exception):
        return {"error": _pack_error(value)}
    raise NotPassable(type(value).__name__)


def _pack_error(exc: Exception) -> list:
    """[內建例外的名字, 參數]。不是內建的，換成它繼承的最近一種內建例外，只留它的那句話。"""
    name = next(c.__name__ for c in type(exc).__mro__ if c.__module__ == "builtins")
    args = (exc.errno, exc.strerror, exc.filename) if isinstance(exc, OSError) and exc.errno is not None else exc.args
    try:
        return [name, [pack(a) for a in (args if name == type(exc).__name__ else (str(exc),))]]
    except NotPassable:
        return [name, [str(exc)]]


def _items(value: Any) -> list:
    if not isinstance(value, list):
        raise BadMessage
    return [unpack(v) for v in value]


def _record(value: Any) -> Any:
    name, values = value
    cls = RECORDS[name]
    if len(values) != len(dataclasses.fields(cls)):
        raise BadMessage
    return cls(*_items(values))


def _error(value: Any) -> Exception:
    name, args = value
    cls, args = getattr(builtins, name), _items(args)
    if not issubclass(cls, Exception):
        raise BadMessage
    try:
        return cls(*args)
    except TypeError:  # 這一種要特定的參數（例如 UnicodeDecodeError），只剩一句話時建不起來
        return RuntimeError(*args)


KINDS = {
    "int": lambda v: int(v, 16), "float": float, "tuple": lambda v: tuple(_items(v)), "set": lambda v: set(_items(v)), "frozenset": lambda v: frozenset(_items(v)),
    "dict": lambda v: {unpack(k): unpack(x) for k, x in v}, "bytes": lambda v: base64.b64decode(v, validate=True),
    "path": Path, "record": _record, "error": _error,
}


def unpack(value: Any) -> Any:
    """pack 的反面。"""
    if isinstance(value, list):
        return _items(value)
    if isinstance(value, dict):
        [(kind, inner)] = value.items()
        return KINDS[kind](inner)
    return value


def _refuse(name: str) -> None:
    raise BadMessage(name)  # NaN、Infinity 不是 JSON；我們自己寫成 {"float": "nan"}


class Pipe:
    """一進一出兩條位元組流。send 可以從多條執行緒同時呼叫；recv 只給一條執行緒用。"""

    def __init__(self, read: BinaryIO, write: BinaryIO) -> None:
        self._read, self._write, self._lock = read, write, threading.Lock()

    def dumps(self, message: Any) -> bytes:
        try:
            data = json.dumps(pack(message), allow_nan=False).encode("ascii")
        except RecursionError:
            raise NotPassable(T["pass_loop"]) from None
        if len(data) > LIMIT:
            raise NotPassable(T["pass_big"].format(mb=LIMIT // 1024 ** 2))
        return data

    def loads(self, data: bytes) -> Any:
        try:
            return unpack(json.loads(data, parse_constant=_refuse))
        except (ValueError, TypeError, LookupError, AttributeError, RecursionError) as exc:
            raise BadMessage(type(exc).__name__) from exc

    def send(self, message: tuple) -> None:
        """送一則；傳不了的（例如模組回傳了一個視窗物件）丟 NotPassable，一個位元組都不送，呼叫的人決定怎麼說。"""
        data = self.dumps(message)
        with self._lock:
            self._write.write(struct.pack(">I", len(data)) + data)
            self._write.flush()

    def recv(self) -> Any:
        """收一則；對方關掉了（程序結束）丟 EOFError，看不懂、太長丟 BadMessage。"""
        head = self._read.read(4)
        if len(head) < 4:
            raise EOFError
        size = struct.unpack(">I", head)[0]
        if size > LIMIT:
            raise BadMessage(size)
        data = self._read.read(size)
        if len(data) < size:
            raise EOFError
        return self.loads(data)
