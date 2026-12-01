"""app.memory 存在模組自己的 .local/memory.json，iPLoT 重開還在（D181）。只收 JSON 的值：
程序之間、磁碟上都是 JSON 文字，不是 pickle，所以別的語言、別台電腦以後也讀得懂（分散式設計稿「跨程序只准 JSON」）。
寫檔只在主程序：工作程序把變了的那幾份（JSON 文字）交回來，主程序寫。"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

FILE = (".local", "memory.json")


def read(folder: Path) -> str | None:
    """磁碟上那一份的 JSON 文字；沒有或讀不到回 None。"""
    try:
        return Path(folder, *FILE).read_text(encoding="utf-8")
    except OSError:
        return None


def load(text: str | None) -> dict:
    """JSON 文字還原成 dict；None、壞掉、不是物件都從空的開始，不讓模組因此跑不了。"""
    try:
        value = json.loads(text) if text is not None else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def dump(memory: dict) -> str | None:
    """dict 變成 JSON 文字；有不是 JSON 的值（集合、Path、函式、NaN）或鍵不是字串，回 None。"""
    if not all(isinstance(key, str) for key in memory):
        return None
    try:
        return json.dumps(memory, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):  # 巢狀裡鍵的型別混在一起排不了序，也是 TypeError
        return None


def write(folder: Path, text: str) -> None:
    """先寫暫存再換上去，寫到一半當掉也不會留下半份；寫不了丟 OSError。"""
    path = Path(folder, *FILE)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


class Memories(dict):
    """core.memories：哪個模組的 memory 被用到（App 用 setdefault 拿），才去拿那一份（D178）。
    fetch(folder) 回 JSON 文字：主程序讀磁碟，工作程序向主程序要。got 記著拿到時的文字，
    changed 只交出變了的，同時開著的別的程序改過的不會被舊的蓋回去。
    fresh：每次拿都看一下來源變了沒（主程序用：工作程序可能剛寫過磁碟），沒變才沿用手上那一份。"""

    def __init__(self, fetch: Callable[[Any], str | None], texts: dict | None = None, fresh: bool = False) -> None:
        super().__init__()
        self._fetch, self._fresh, self.got = fetch, fresh, dict(texts or {})
        for folder, text in self.got.items():
            self[folder] = load(text)

    def setdefault(self, folder: Any, default: Any = None) -> Any:
        if folder in self and not self._fresh:
            return self[folder]
        text = self._fetch(folder)
        if folder not in self or text != self.got.get(folder):
            self.got[folder], self[folder] = text, load(text)
        return self[folder]

    def changed(self) -> tuple[dict, list]:
        """(變了的那幾份 {folder: JSON 文字}, 有不是 JSON 的值、這次沒存的 folder)。交出去的當作已經存了；沒存的退回上一次存的。"""
        found, bad = {}, []
        for folder, memory in self.items():
            if (text := dump(memory)) is None:
                bad.append(folder)
                self[folder] = load(self.got.get(folder))  # 回到上一次存的那一份，下次不再說
            elif text != self.got.get(folder) and (memory or self.got.get(folder) is not None):  # 沒存過又是空的：不建檔
                found[folder] = self.got[folder] = text
        return found, bad
