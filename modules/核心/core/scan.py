"""找模組：資料夾裡有 iplot.py 就是模組。只看檔名和 ast，不執行任何模組程式碼。"""

import contextlib
import os
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from .meta import read_meta
from .text import T
from .types import Group, Level, Meta, ModuleInfo, Root

MARKER = "iplot.py"
ICONS = ("icon.png", "icon.svg")  # 模組資料夾裡的圖示檔，前面的優先（D65）


def _nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def home_path(s: str) -> Path | None:
    """「~」與「~/…」把 ~ 換成家目錄；「~名字」各平台都不認，回 None。不靠 expanduser 丟不丟例外：Windows 不丟，會猜成別人的家目錄。"""
    if not s.startswith("~"):
        return Path(s)
    return Path(s).expanduser() if s[1:2] in ("", "/", os.sep) else None


def is_module(folder: Path) -> bool:
    """folder 是資料夾（不是符號連結），裡面有檔名剛好是 iplot.py 的檔案；讀不到就不是。"""
    with contextlib.suppress(OSError):  # APFS 不分大小寫，所以比對 listdir 的實際檔名，iPLoT.py 不算
        return (not folder.is_symlink() and folder.is_dir()
                and MARKER in os.listdir(folder) and (folder / MARKER).is_file())
    return False


def _entries(folder: Path) -> dict[str, os.DirEntry]:
    """folder 裡的東西，檔名對 DirEntry；讀一次目錄就好，是不是資料夾、符號連結大多不用再問系統。讀不到丟 OSError。"""
    with os.scandir(folder) as it:
        return {e.name: e for e in it}


def _marked(entries: dict[str, os.DirEntry]) -> bool:
    """跟 is_module 一樣的判斷，但用已經讀好的目錄：有檔名剛好是 iplot.py 的檔案。"""
    e = entries.get(MARKER)
    return e is not None and e.is_file()


def _subdirs(entries: dict[str, os.DirEntry]) -> list[os.DirEntry]:
    """不是 . 開頭、不是符號連結的子資料夾。"""
    return [e for e in entries.values() if not e.name.startswith(".") and not e.is_symlink() and e.is_dir()]


def _module_dirs(folder: Path) -> list[tuple[Path, dict[str, os.DirEntry]]]:
    """folder 底下是模組的子資料夾和它們各自的目錄內容，按名稱排序；folder 讀不到時丟 OSError，子資料夾讀不到就不算。"""
    found = []
    for e in _subdirs(_entries(folder)):
        with contextlib.suppress(OSError):
            entries = _entries(Path(e.path))
            if _marked(entries):
                found.append((Path(e.path), entries))
    return sorted(found, key=lambda t: _nfc(t[0].name))


# 登記表（D178）：每個 iplot.py 讀出來的 Meta，用檔案的（修改時間, 大小, inode）認；沒變就不再 ast 解析。
# 模組一多，找角色每次都重新解析全部 iplot.py 是最大的成本（1000 個約 0.66 秒）；加速只放在這一處。
# 工作程序開始時由主程序整份交過來（worker.py），工作程序裡第一次找角色也不用重新解析。
METAS: dict[Path, tuple[tuple[int, int, int], Meta]] = {}


def meta_of(file: Path) -> Meta:
    """file 的 Meta：跟登記時一樣就用登記表裡的，否則重新解析並記下；stat 不了就照舊解析、不記。"""
    try:
        st = file.stat()
    except OSError:
        return read_meta(file)
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = METAS.get(file)
    if hit is not None and hit[0] == sig:
        return hit[1]
    meta = read_meta(file)
    METAS[file] = (sig, meta)
    return meta


def module_info(folder: Path, root: Path, level: Level, entries: dict[str, os.DirEntry] | None = None) -> ModuleInfo:
    """讀一個模組的資訊，不執行它。圖示檔是檔名剛好叫 icon.png 或 icon.svg 的檔案：
    跟 iplot.py 一樣比對實際檔名，Icon.png 不算。entries：已經讀好的目錄內容（掃描時一起交來，不再讀一次）。"""
    name, file = _nfc(folder.name), folder / MARKER
    if entries is None:
        try:
            entries = _entries(folder)
        except OSError:  # 資料夾讀不到：當作沒有圖示檔、沒有子模組
            entries = {}
    meta = meta_of(file)
    icon_file = next((folder / n for n in ICONS if n in entries and entries[n].is_file()), None)
    has_children = any(is_module(Path(e.path)) for e in _subdirs(entries))
    return ModuleInfo(name, meta.title or name, meta.description, folder, file, root, level,
                      meta.has_run, meta.accepts_files, has_children, meta.error, meta.icon, icon_file,
                      meta.provides, meta.min_api, meta.role_names)


def _same(a: Path, b: Path) -> bool:
    """同一個資料夾：都存在時用 samefile（不分大小寫也認得），否則比 resolve 後的字串。"""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return str(a) == str(b)


def roots_from_config(home: Path, roots: Iterable[str]) -> list[Root]:
    """把 config 的 ROOTS 變成 Root 清單；解析到同一個資料夾的只留第一個。"""
    result: list[Root] = []
    for s in roots:
        if s == "modules":
            root = Root(T["here"], "here", (home / "modules").resolve())
        elif s == "..":
            root = Root(T["parent"], "parent", home.parent.resolve())
        else:
            p = home_path(s) or Path(s)  # 「~Desktop」少了斜線：當成相對路徑
            root = Root(s, "extra", (p if p.is_absolute() else home / p).resolve())
        if not any(_same(root.path, r.path) for r in result):
            result.append(root)
    return result


def find_modules(roots: list[Root]) -> list[Group]:
    """每個根目錄一組；根目錄找不到或讀不到時是空的組，note 說明原因。"""
    groups = []
    for r in roots:
        try:
            mods = tuple(module_info(f, r.path, r.level, e) for f, e in _module_dirs(r.path))
            groups.append(Group(r.label, r.level, r.path, mods))
        except FileNotFoundError:
            groups.append(Group(r.label, r.level, r.path, (), T["root_missing"].format(path=r.path)))
        except OSError:
            groups.append(Group(r.label, r.level, r.path, (), T["root_unreadable"].format(path=r.path)))
    return groups


def find_children(folder: Path, root: Path) -> list[ModuleInfo]:
    """folder 底下的子模組（level 為 child）；讀不到就當作沒有。"""
    with contextlib.suppress(OSError):
        return [module_info(f, root, "child", e) for f, e in _module_dirs(folder)]
    return []


def parent_of(info: ModuleInfo, roots: list[Root]) -> ModuleInfo | None:
    """info 的父層：資料夾上一層是模組、而且不是根目錄；沒有就回 None。level 跟面板進到那一層時一樣。"""
    up = info.folder.parent
    if up == info.root or not is_module(up):
        return None
    top = up.parent == info.root
    return module_info(up, info.root, next((r.level for r in roots if top and r.path == info.root), "child"))
