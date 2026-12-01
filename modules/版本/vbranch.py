"""模組的版本樹：回到舊版再改（長出新的一支）、好幾支並存、換用哪一支（D184）。

只動「那個模組自己的資料夾」，而且只動這幾樣：
- 讀 `.history/`（核心每按一次替模組存的 iplot.py 快照，D173）；
- 讀寫 `.local/lineage.jsonl`（族譜：一行一個版本，`version`、`parent`、`trigger`、`kind`；跟模擬使用者 batch3 同格式；
  可有可無的 `sha`、`parent_sha` 是這一版與父版本 iplot.py 內容的雜湊，用來認出 .history/ 裡哪一份是哪一版）；
- 讀寫 `.local/branches/<版本>/`（沒在用的那幾支，各自最上層的程式檔）；
- 換支、分岔時改最上層的程式檔（CODE 那幾種副檔名）與 CHANGELOG.md。資料夾、點檔、資料檔一律不碰。

同一個模組任何時候只有一支是「現在這一支」（就是資料夾裡的檔案），所以核心只看到一個模組、一份 PROVIDES：
兩支不可能同時去提供同一個角色。不同模組提供同一個角色時，選哪一個是 D183（右鍵「讓它負責」）的事。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

VERSION = re.compile(r"^## \[(\d[^\]]*)\]", re.M)  # 跟核心事件紀錄讀版本的方式一樣：CHANGELOG 最上面有版本號的那一節
PERSONAL = re.compile(r"^(?P<base>\d[^+]*?)(?:\+本機\.(?P<n>\d+))?$")  # 個人版本：公開版+本機.N
SNAP = re.compile(r"\d{4}-\d{2}-\d{2}_\d{6}(_\d+)?")  # 核心 history.py 的快照檔名；別的檔不碰
CODE = {".py", ".html", ".js", ".css", ".md"}  # 「一支」包含的檔：最上層、這幾種副檔名、不是點檔
UNVERSIONED = "未標版本"


def version(folder: Path) -> str | None:
    try:
        found = VERSION.search((folder / "CHANGELOG.md").read_text(encoding="utf-8", errors="replace")[:8192])
    except OSError:
        return None
    return found.group(1) if found else None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def lineage(folder: Path) -> list[dict]:
    """族譜，舊到新；壞掉的行略過。"""
    try:
        lines = (folder / ".local" / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("version"), str):
            out.append(row)
    return out


def _key(v: str | None) -> str:
    """版本號當資料夾名字：斜線換掉；沒有版本的叫「未標版本」。"""
    return re.sub(r"[/\\:]", "_", v) if v else UNVERSIONED


def _code_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in CODE)


def known_versions(folder: Path) -> set[str]:
    found = {r["version"] for r in lineage(folder)}
    found |= {v for v in (version(folder),) if v}
    store = folder / ".local" / "branches"
    if store.is_dir():
        found |= {v for d in store.iterdir() if d.is_dir() and (v := version(d))}
    return found


def next_personal(folder: Path, parent: str | None) -> str:
    """新的個人版本號：parent 的公開版 + 本機.N，N 是這個模組用過的最大的 N 加一（分岔後不會撞號）。
    parent 沒有版本（或是「@快照時間」）時用現在這一支的公開版，再沒有就從 0.0.0 起算。"""
    def base(v):
        m = PERSONAL.match(v or "")
        return m.group("base") if m else None

    b = base(parent) or base(version(folder)) or "0.0.0"
    used = [int(m.group("n")) for v in known_versions(folder) if (m := PERSONAL.match(v)) and m.group("base") == b and m.group("n")]
    return f"{b}+本機.{max(used, default=0) + 1}"


def snapshots(folder: Path) -> list[dict]:
    """.history/ 裡的快照，新到舊；內容一樣的只留最新一份。認得出是哪一版的（族譜記過內容的雜湊、或是哪一支的頭）標上版本。"""
    rows = lineage(folder)
    labels = {r["parent_sha"]: r["parent"] for r in rows if r.get("parent_sha") and r.get("parent")}  # 改之前那一份是父版本
    labels |= {r["sha"]: r["version"] for r in rows if r.get("sha")}  # 改好那一份是這一版
    for b in branches(folder):
        if b["sha"]:
            labels.setdefault(b["sha"], b["version"])
    files = [p for p in (folder / ".history").glob("*.py") if SNAP.fullmatch(p.stem)] if (folder / ".history").is_dir() else []
    out, seen = [], set()
    for p in sorted(files, key=lambda p: (p.stem[:17], int(p.stem[18:] or 0)), reverse=True):
        h = sha(p.read_bytes())
        if h in seen:
            continue
        seen.add(h)
        when = datetime.strptime(p.stem[:17], "%Y-%m-%d_%H%M%S")
        out.append({"name": p.name, "time": when.strftime("%Y-%m-%d %H:%M:%S"), "version": labels.get(h), "sha": h})
    return out


def _head_sha(folder: Path) -> str | None:
    f = folder / "iplot.py"
    return sha(f.read_bytes()) if f.is_file() else None


def branches(folder: Path) -> list[dict]:
    """每一支的頭：現在這一支在最前面，其他的照版本號。"""
    out = [{"key": None, "version": version(folder) or UNVERSIONED, "current": True, "sha": _head_sha(folder)}]
    store = folder / ".local" / "branches"
    if store.is_dir():
        for d in sorted(p for p in store.iterdir() if p.is_dir()):
            out.append({"key": d.name, "version": version(d) or d.name, "current": False, "sha": _head_sha(d)})
    return out


def save_head(folder: Path) -> str:
    """把現在這一支（最上層的程式檔）存進 .local/branches/<版本>/，回那個資料夾名。同名的舊存檔換成這份。"""
    key = _key(version(folder))
    dest = folder / ".local" / "branches" / key
    tmp = dest.with_name(key + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for f in _code_files(folder):
        shutil.copy2(f, tmp / f.name)
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    return key


def _put_head(folder: Path, files: dict[str, bytes]) -> None:
    """資料夾最上層的程式檔換成 files；files 裡沒有的程式檔拿掉（它們剛剛已經存進原本那一支了）。"""
    for f in _code_files(folder):
        if f.name not in files:
            f.unlink()
    for name, data in files.items():
        (folder / name).write_bytes(data)


def _append(folder: Path, row: dict) -> None:
    (folder / ".local").mkdir(exist_ok=True)
    with (folder / ".local" / "lineage.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def fork(folder: Path, snapshot: str, note: str = "", trigger: str | None = None) -> dict:
    """回到 .history/ 裡的 snapshot 那一版再改：現在這一支先存起來，iplot.py 換成那一份，升一個新的個人版本，
    父版本記那一份的版本（認不出是哪一版就記「@快照時間」，族譜一樣連得起來）。回族譜那一行。"""
    if not SNAP.fullmatch(Path(snapshot).stem) or Path(snapshot).name != snapshot:
        raise ValueError(snapshot)
    src = folder / ".history" / snapshot
    data = src.read_bytes()
    label = next((s["version"] for s in snapshots(folder) if s["sha"] == sha(data)), None)
    parent = label if label and label != UNVERSIONED else "@" + Path(snapshot).stem
    was = version(folder)
    save_head(folder)
    new = next_personal(folder, parent)
    files = {f.name: f.read_bytes() for f in _code_files(folder)}
    files["iplot.py"] = data
    log = files.get("CHANGELOG.md", b"# Changelog\n").decode("utf-8", errors="replace")
    head, _, rest = log.partition("\n")
    when = datetime.strptime(Path(snapshot).stem[:17], "%Y-%m-%d_%H%M%S").strftime("%Y-%m-%d %H:%M")
    line = note or f"回到 {label or when + ' 那一版'} 再改，從那裡分出新的一支；原本的 {was or UNVERSIONED} 還在，可以換回去。"
    files["CHANGELOG.md"] = f"{head}\n\n## [{new}]\n\n- {line}\n{rest}".encode()
    _put_head(folder, files)
    row = {"version": new, "parent": parent, "trigger": trigger, "kind": "fork", "from": was, "snapshot": snapshot,
           "sha": sha(data), "t": datetime.now().astimezone().isoformat(timespec="seconds")}
    _append(folder, row)
    return row


def switch(folder: Path, key: str) -> str:
    """換用存著的那一支：現在這一支先存起來，再把那一支的檔案放回來，存檔拿掉（它現在就在資料夾裡）。回換過去的版本。"""
    store = folder / ".local" / "branches"
    src = store / key
    if Path(key).name != key or key.startswith(".") or not src.is_dir():
        raise ValueError(key)
    if _key(version(folder)) == key:  # 兩支版本號一樣（例如都沒標版本）：存現在這一支會蓋掉要換的那一支，不能這樣換
        raise FileExistsError(key)
    files = {f.name: f.read_bytes() for f in _code_files(src)}
    save_head(folder)
    _put_head(folder, files)
    shutil.rmtree(src)
    return version(folder) or UNVERSIONED
