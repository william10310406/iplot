"""每按一次、每次角色被叫，記一筆事件到 iPLoT 資料夾的 .local/events/YYYY-MM-DD.jsonl（D182）。
這是神經元之間「誰叫了誰」的原料，之後拿來訓練大家共用的小模型；核心只記、不判斷，怎麼用是模組的事。
只記形狀不記內容：傳入值、回傳值只留型別名與大小，不留文字、路徑。寫檔只在主程序，工作程序的交回來寫。
IPLOT_EVENT_SOURCE（預設 user）、IPLOT_EVENT_TAGS（JSON 物件）原樣蓋在每一筆上：模擬使用者的程序用它標 synthetic。"""

import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

RUN = secrets.token_hex(6)  # 這次開 iPLoT 的編號：同一次的事件連得起來
SHORT = 80  # 事件裡一個值最長幾個字
FIELDS = ["v", "t", "id", "run", "module", "ver", "kind", "handler", "role", "caller", "args", "result", "ms", "ok", "error", "source", "privacy", "tags"]
VERSION = re.compile(r"^## \[(\d[^\]]*)\]", re.M)


def shape(value: Any) -> dict:
    """型別名，有長度的加上長度；不碰內容。"""
    try:
        return {"type": type(value).__name__, "size": len(value)}
    except TypeError:
        return {"type": type(value).__name__}


def version(folder: Path) -> str | None:
    """模組 CHANGELOG.md 最上面那一個有版本號的節；沒有回 None。"""
    try:
        found = VERSION.search(Path(folder, "CHANGELOG.md").read_text(encoding="utf-8", errors="replace")[:8192])
    except OSError:
        return None
    return found.group(1) if found else None


def tags() -> dict:
    try:
        value = json.loads(os.environ.get("IPLOT_EVENT_TAGS", "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def record(info: Any, handler: str, role: str | None, caller: Any, args: tuple, result: Any) -> dict:
    """一筆事件（JSON 物件）。info、caller 是 ModuleInfo（caller 可以是 None：面板直接按的）。"""
    return {"v": 1, "t": datetime.now().astimezone().isoformat(timespec="milliseconds"), "id": secrets.token_hex(6),
            "run": RUN, "module": info.name, "ver": version(info.folder), "kind": "call" if role else "press",
            "handler": handler, "role": role, "caller": caller.name if caller else None,
            "args": [shape(a)["type"] for a in args], "result": shape(result.value), "ms": round(result.duration * 1000),
            "ok": result.ok, "error": result.error.kind if result.error else None,
            "source": os.environ.get("IPLOT_EVENT_SOURCE", "user"), "privacy": "shared", "tags": tags()}


def plain(event: Any) -> bool:
    """長得跟 record 做出來的一樣：鍵一樣、值是短的文字數字（工作坊裝來的模組交回來的只收這種，不能拿事件夾帶東西出去，D196）。"""
    short = lambda v: v is None or isinstance(v, (bool, int, float)) or (isinstance(v, str) and len(v) <= SHORT)  # noqa: E731
    return (isinstance(event, dict) and list(event) == FIELDS and all(short(v) for k, v in event.items() if k not in ("args", "result", "tags"))
            and isinstance(event["args"], list) and len(event["args"]) <= SHORT and all(isinstance(a, str) and len(a) <= SHORT for a in event["args"])
            and isinstance(event["result"], dict) and set(event["result"]) <= {"type", "size"} and all(map(short, event["result"].values()))
            and event["tags"] == tags())


def write(home: Path, found: list) -> None:
    """接在今天那個檔的後面；寫不了丟 OSError。一筆一行，一次寫完。"""
    if not found:
        return
    folder = Path(home, ".local", "events")
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(e, ensure_ascii=False, default=str) + "\n" for e in found)
    with open(folder / f"{datetime.now():%Y-%m-%d}.jsonl", "a", encoding="utf-8") as f:
        f.write(text)
