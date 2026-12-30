"""模組包存在磁碟上的東西（D205）：裝進模組資料夾、從模組資料夾打包、記住裝了哪一版與認得哪些作者。

裝的做法：先在旁邊把新的資料夾整個準備好，舊的存一份快照，再用改名換上去；換不成就把舊的放回來。
所以任何時候模組資料夾不是舊的一整份，就是新的一整份。
裝進來的帶著 .origin 與 .unconfirmed，跟工作坊裝的一樣：核心照樣守門（D196）、第一次執行前先問。"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path

import pkg_format as fmt
import pkg_lineage as lineage

ORIGIN, UNCONFIRMED = ".origin", ".unconfirmed"
KEEP = (".local", ".history")  # 模組自己的資料：整個搬過去，不複製（可能很大）
MARKS = {ORIGIN, UNCONFIRMED, "__pycache__", ".DS_Store"}
# 跟著 iPLoT 一起來的模組由「更新」換，模組包不碰；最後一個是這個模組自己
BUNDLED = ("主控面板", "互通", "作業系統", "共同訓練", "回報與討論", "導覽列", "工作坊", "整理",
           "更新", "核心", "版本", "行事曆", "重新啟動", "開Terminal", "開工", "頁面",
           "預熱池", "模組包")


class StoreError(Exception):
    """沒有裝成、沒有打包成。訊息就是要給人看的那一句。"""


def _write(path, data, private=False):
    """寫到旁邊的暫存檔再換上去，寫到一半斷電也不會留下半個檔。"""
    path.parent.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")  # 一開始就只有自己讀得到
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if not private:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class Book:
    """.local/ 裡的紀錄：每個名字現在是哪一版（heads）、認得的作者（authors）、作廢的金鑰（revoked）、自己的金鑰（me）。"""

    def __init__(self, folder):
        self.path = Path(folder) / ".local" / "紀錄.json"
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.data = {"heads": {}, "authors": {}, "revoked": {}, "me": None}
        except (OSError, ValueError):
            self.data = None
        if not isinstance(self.data, dict) or not {"heads", "authors", "revoked", "me"} <= set(self.data):
            # 不自己重來：重來就忘了認得誰、自己的金鑰也沒了
            raise StoreError(f"記作者與版本的檔案壞了，所以先停下來。請從備份放回這個檔：{self.path}")

    def save(self):
        _write(self.path, json.dumps(self.data, ensure_ascii=False, indent=1).encode("utf-8"), private=True)

    def head(self, name, folder):
        """這個名字現在裝著哪一版；資料夾不在、或後來被別的方式換掉了（工作坊、自己重寫），紀錄就不算數。"""
        head = self.data["heads"].get(name)
        if head and folder.exists() and (head["made"] or read_origin(folder).get("sha256") == head["id"]):
            return head
        return None

    def judge(self, package, folder):
        head, past = self.head(package.name, folder), self.data["heads"].get(package.name)
        kind = lineage.judge(head, package, self.data["authors"], self.data["revoked"])
        if (kind == "new" and past and past["author"] == package.author
                and fmt.version_key(package.version) < fmt.version_key(past["newest"])):
            return "older"  # 刪掉模組不會讓它忘記看過的最新版
        return kind

    def remember(self, package, made=False):
        """裝好或打包好之後：記住這一版；作者換過金鑰的話，舊的那一把從此作廢。"""
        d, author = self.data, package.manifest["author"]
        for old in lineage.replaced(d["authors"], package):
            d["revoked"][old] = package.author
            d["authors"].pop(old)
            for head in d["heads"].values():
                head["author"] = package.author if head["author"] == old else head["author"]
        d["authors"].setdefault(package.author, {"name": author["name"], "recovery": author["recovery"]})
        before = d["heads"].get(package.name)
        seen = [package.version] + ([before["newest"]] if before and before["author"] == package.author else [])
        d["heads"][package.name] = {
            "id": package.id, "version": package.version, "newest": max(seen, key=fmt.version_key), "made": made,
            "author": package.author, "history": lineage.full_history(package), "credits": package.manifest["credits"]}
        self.save()


def read_origin(folder):
    """.origin 的內容（一行一個「key: value」，跟工作坊寫的一樣）；沒有或讀不懂就回空的。"""
    try:
        lines = (folder / ORIGIN).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return {}
    return {key: value for key, sep, value in (line.partition(": ") for line in lines) if sep}


def _digest(folder, rels):
    """跟 modules/工作坊/workshop.py 的 digest 算法一樣：工作坊要看得出這個模組有沒有被改過。"""
    h = hashlib.sha256()
    for rel in sorted(rels):
        path = folder / rel
        h.update(rel.encode("utf-8") + b"\0" + (path.read_bytes() if path.is_file() else b"<missing>") + b"\0")
    return h.hexdigest()


def _listed(origin):
    try:
        files = json.loads(origin.get("files", "[]"))
    except ValueError:
        return []
    return files if isinstance(files, list) and all(isinstance(f, str) for f in files) else []


def bundled(name, modules_dir):
    if unicodedata.normalize("NFC", name).casefold() in {b.casefold() for b in BUNDLED}:
        return True
    folder = modules_dir / name  # 檔案系統可能把寫法不同的兩個名字當成同一個
    return folder.exists() and any((modules_dir / b).exists() and folder.samefile(modules_dir / b) for b in BUNDLED)


def target(package, modules_dir):
    """要裝到哪個資料夾；不能裝就丟 StoreError。"""
    if bundled(package.name, modules_dir):
        raise StoreError(f"「{package.name}」是跟著 iPLoT 一起來的模組，不能用模組包換掉。")
    folder = modules_dir / package.name
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise StoreError(f"「{package.name}」這個位置放著捷徑或檔案，不是模組資料夾。先把它移開，再裝一次。")
    return folder


def losses(package, folder):
    """裝下去會換掉的、你自己的東西，一項一句；空的就是沒有。換掉的都在快照裡。"""
    if not folder.exists():
        return []
    origin = read_origin(folder)
    if not origin:
        return ["這個名字的模組是你自己寫的，或不是從別處裝來的，會整個換掉。"]
    listed, out = _listed(origin), []
    if origin.get("digest") != _digest(folder, listed):
        out.append("你改過這個模組的程式，改的部分會被換掉。")
    mine = [rel for rel, _ in _loose(folder, listed)]
    hit = [rel for rel in mine if _covered(rel, package.files)]
    if hit:
        out.append("這些是你或模組後來存的檔，會被換掉：" + "、".join(hit[:5]) + (" 等" if len(hit) > 5 else ""))
    return out


def _covered(rel, files):
    low = rel.casefold()
    return any(f == low or f.startswith(low + "/") or low.startswith(f + "/") for f in map(str.casefold, files))


def _loose(folder, listed):
    """資料夾裡不是當初裝進來的檔（相對路徑、實際位置）；捷徑算一個檔，不走進去。"""
    listed, out = set(listed), []
    for top, dirs, names in os.walk(folder):
        here = Path(top)
        if here == folder:
            dirs[:] = [d for d in dirs if d not in KEEP]
        links = [d for d in dirs if (here / d).is_symlink()]
        dirs[:] = [d for d in dirs if d not in links and d != "__pycache__"]
        for name in [*names, *links]:
            rel = (here / name).relative_to(folder).as_posix()
            if name not in MARKS and rel not in listed:
                out.append((rel, here / name))
    return out


def _prepare(package, folder, new):
    """在 new 準備好整個新資料夾：包裡的檔、你自己的檔（跟包裡的撞到就不帶）、兩種記號。"""
    new.mkdir()
    for rel, data in package.files.items():
        (new / rel).parent.mkdir(parents=True, exist_ok=True)
        (new / rel).write_bytes(data)
    if folder.exists():
        origin = read_origin(folder)
        for rel, path in _loose(folder, _listed(origin)) if origin else []:
            if not _covered(rel, package.files):
                (new / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, new / rel, follow_symlinks=False)
    for script in list(new.rglob("iplot.py")):
        (script.parent / UNCONFIRMED).touch()
    rels = sorted(package.files)
    origin = {"url": f"package:{package.author}", "version": package.version, "sha256": package.id,
              "digest": _digest(new, rels), "files": json.dumps(rels, ensure_ascii=False),
              "installed": f"{datetime.now():%Y-%m-%d %H:%M:%S}"}
    (new / ORIGIN).write_text("".join(f"{k}: {v}\n" for k, v in origin.items()), encoding="utf-8")


def _snapshot(folder):
    """舊的整個存進它自己的 .history/（.local/、.history/ 不存，它們會原封不動搬過去）。回那個 zip。"""
    (folder / ".history").mkdir(exist_ok=True)
    fd, saved = tempfile.mkstemp(dir=folder / ".history", prefix=f"{datetime.now():%Y%m%d-%H%M%S}-", suffix="-folder.zip")
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            for rel, path in _loose(folder, []):
                if path.is_file():
                    z.write(path, rel)
    except OSError:
        os.unlink(saved)
        raise
    return Path(saved)


def _swap(folder, new, old):
    """old 是暫時放舊資料夾的地方。照順序改名，錯了就照反方向一步步改回來。"""
    steps = [(folder, old), *((old / k, new / k) for k in KEEP if (folder / k).exists()), (new, folder)]
    done = []
    try:
        for a, b in steps:
            os.rename(a, b)
            done.append((a, b))
    except OSError:
        try:
            for a, b in reversed(done):
                os.rename(b, a)
        except OSError:
            raise StoreError(f"沒有裝成，舊的模組也放不回去。它還好好的在這裡：{old}，請把它搬回 {folder}。") from None
        raise


def install(package, modules_dir, confirmed=False):
    """把檢查過的 package 裝進 modules_dir，回舊資料夾的快照（原本沒有就回 None）。沒裝成的話，舊的原封不動。"""
    folder = target(package, modules_dir)
    if losses(package, folder) and not confirmed:
        raise StoreError("裝下去會換掉你自己的東西，要先確認。")
    tmp, keep_tmp = Path(tempfile.mkdtemp(dir=modules_dir, prefix=".package-tmp-")), False
    try:
        _prepare(package, folder, tmp / "new")
        if not folder.exists():
            os.rename(tmp / "new", folder)
            return None
        saved = _snapshot(folder)
        _swap(folder, tmp / "new", tmp / "old")
        return saved
    except StoreError:
        keep_tmp = True  # 舊的模組還在裡面，不能刪
        raise
    except (OSError, RecursionError) as exc:
        raise StoreError("沒有裝成，原本的模組沒有動。可能是磁碟滿了、資料夾不能寫，或模組正開著。"
                         "關掉那個模組的視窗，看一下磁碟空間，再試一次。") from exc
    finally:
        if not keep_tmp:
            shutil.rmtree(tmp, ignore_errors=True)


# 打包

def latest_version(folder):
    """CHANGELOG.md 最上面那一節（[Unreleased] 不算）的版本號。"""
    with contextlib.suppress(OSError, ValueError):
        for line in (folder / "CHANGELOG.md").read_text(encoding="utf-8-sig").splitlines():
            found = re.match(r"## \[([^\]]+)\]", line)
            if found and found[1].lower() != "unreleased":
                if fmt.VERSION.fullmatch(found[1]):
                    return found[1]
                break
    raise StoreError("讀不到版本號。在模組的 CHANGELOG.md 最上面加一節，例如「## [1.0.0] - 2026-12-30」，再打包一次。")


def collect(folder):
    """要打包的檔（相對路徑 → 內容）。點開頭的、設定.json、.pid 是這台電腦自己的，不放；有捷徑就停下來。"""
    files, total, root = {}, 0, folder.resolve()
    for top, dirs, names in os.walk(folder):
        here = Path(top)
        dirs[:] = [d for d in dirs if not _private(d)]
        for name in [*names, *dirs]:
            path = here / name
            if _private(name):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(root):  # Windows 的 junction 不算 symlink
                raise StoreError(f"「{path.relative_to(folder)}」是捷徑，不能打包：捷徑可能指到模組外面的檔。換成真的檔案再打包。")
            if path.is_file():
                total += path.stat().st_size
                if total > fmt.MAX_UNPACKED or len(files) >= fmt.MAX_FILES:
                    raise StoreError("模組太大了：最多 2000 個檔、100 MB。把不需要給別人的檔移出去再打包。")
                files[unicodedata.normalize("NFC", path.relative_to(folder).as_posix())] = path.read_bytes()
    return files


def _private(name):
    return name.startswith(".") or name.casefold() in fmt.LOCAL or name.lower().endswith(".pid")


def draft(name, folder, author, head, merged=None):
    """這一版的清單（還沒有 files）。上一版是 head；merged 是合進來的那一包，會成為第二個上一版。"""
    version = latest_version(folder)
    parents, history, credits_ = [], {}, []
    for past_id, past_version, past_history, past_credits in _pasts(head, merged):
        if fmt.version_key(version) <= fmt.version_key(past_version):
            raise StoreError(f"版本號要比 {past_version} 大。改 CHANGELOG.md 最上面那一節，再打包一次。")
        parents.append(past_id)
        history.update(past_history)
        credits_ += [c for c in past_credits if c not in credits_]
    me = {"name": author["name"], "key": author["key"]}
    return {"name": name, "version": version, "author": author, "parents": parents,
            "history": lineage.trim(history, parents), "credits": credits_ if me in credits_ else [*credits_, me]}


def _pasts(head, merged):
    if head:
        yield head["id"], head["version"], head["history"], head["credits"]
    if merged:
        if not head:
            raise StoreError("要先有自己的一版（裝過或打包過），才能把別人的合進來。")
        if merged.id == head["id"] or merged.id in lineage.ancestors(head["history"], head["id"])[0]:
            raise StoreError("你選的那一版早就在你的版本裡了，不用再合一次。")
        yield merged.id, merged.version, lineage.full_history(merged), merged.manifest["credits"]
