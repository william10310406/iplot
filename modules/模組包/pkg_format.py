"""模組包的格式（D205）：一個 .iplotpkg 檔就是一個 zip，裡面剛好有這些：

    signature.json   作者的公鑰、對 manifest.json 的簽章、換過金鑰的證明
    manifest.json    名稱、版本、作者、上一版、每個檔的大小與 SHA-256
    files/…          模組的檔案

這一版的編號（id）是 manifest.json 的 SHA-256。清單上有每個檔的 SHA-256，所以任何一個檔差一個字，編號就不同；
重新壓縮一次、換一種壓縮法，編號不變。
讀的順序：先看大小與檔名，再驗簽章，最後才解開檔案並一個個對 SHA-256。全程在記憶體裡，不把 zip 直接解到磁碟。"""

import ast
import hashlib
import io
import re
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass

import pkg_sign as sign

SUFFIX, FORMAT = ".iplotpkg", 1
MANIFEST, SIGNATURE, FILES = "manifest.json", "signature.json", "files/"
MODULE_USE, ROTATE_USE = b"iplot-module-package-v1", b"iplot-key-rotation-v1"  # 簽章的用途：一種不能拿去當另一種
MB = 1024 * 1024
MAX_PACKED, MAX_UNPACKED, MAX_FILES = 25 * MB, 100 * MB, 2000
MAX_MANIFEST, MAX_SIGNATURE, MAX_ROTATIONS, MAX_HISTORY = 2 * MB, MB // 4, 10, 2000
RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)  # Windows 不能用的檔名
HEX = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"\d{1,6}\.\d{1,6}\.\d{1,6}")
LOCAL = {"__pycache__", "設定.json"}  # 每台電腦自己的（規則 9）；點開頭的也都不收


class PackageError(Exception):
    """這個模組包不能用。訊息就是要給人看的那一句。"""


@dataclass(frozen=True)
class Package:
    id: str
    manifest: dict
    files: dict  # 相對路徑 → 內容
    public: bytes
    rotations: tuple = ()  # 檢查過的（舊、新、新的復原金鑰、誰簽的）
    proofs: tuple = ()  # 同一份的原文：作者換電腦之後接著用

    @property
    def author(self):
        return self.manifest["author"]["key"]

    @property
    def name(self):
        return self.manifest["name"]

    @property
    def version(self):
        return self.manifest["version"]


def version_key(version):
    return tuple(int(p) for p in version.split("."))


def safe_part(part):
    """路徑的一段在 Mac、Windows、Linux 都能當檔名，也不會跑到別的資料夾。"""
    return (isinstance(part, str) and 0 < len(part) <= 120 and not part.startswith(".") and part[-1] not in ". "
            and part == unicodedata.normalize("NFC", part) and not set(part) & set('/\\:*?"<>|')
            and all(unicodedata.category(c) not in ("Cc", "Cf", "Cs") for c in part)
            and not RESERVED.fullmatch(part) and part.casefold() not in LOCAL and not part.lower().endswith(".pid"))


def _check_paths(paths):
    seen = {}
    for path in paths:
        parts = path.split("/")
        if len(path) > 240 or not all(map(safe_part, parts)):
            raise PackageError(f"裡面有不能用的檔名（{path[:60]!r}），所以不能裝。請作者改名後重新打包。")
        for i in range(1, len(parts) + 1):  # 只差大小寫的兩個名字，在 Mac 和 Windows 上是同一個檔
            here, kind = "/".join(parts[:i]), i == len(parts)
            if seen.setdefault(here.casefold(), (here, kind)) != (here, kind) :
                raise PackageError(f"裡面有兩個檔名會互相蓋掉（{here[:60]}），所以不能裝。請作者改名後重新打包。")
    if len(set(paths)) != len(paths):
        raise PackageError("同一個檔案放了兩次，所以不能裝。")


def _text(value, longest):
    return (isinstance(value, str) and 0 < len(value.strip()) <= longest
            and all(unicodedata.category(c) not in ("Cc", "Cf", "Cs") for c in value))


def _ids(value, most):
    return (isinstance(value, list) and len(value) <= most and len(set(map(str, value))) == len(value)
            and all(isinstance(v, str) and HEX.fullmatch(v) for v in value))


def check_manifest(m):
    """清單的每一格都要是該有的樣子；作者亂填的東西不能讓後面的程式出錯。"""
    author = m.get("author") if isinstance(m, dict) else None
    if not isinstance(m, dict) or m.get("format") != FORMAT:
        raise PackageError("這個模組包的格式這台還看不懂，可能是比較新的「模組包」做的。先更新，再試一次。")
    history, files, credits_ = m.get("history"), m.get("files"), m.get("credits")
    good = (
        safe_part(m.get("name")) and isinstance(m.get("version"), str) and VERSION.fullmatch(m["version"])
        and isinstance(author, dict) and _text(author.get("name"), 60)
        and _ids([author.get("key")], 1) and _ids([author.get("recovery")], 1) and _ids(m.get("parents"), 2)
        and isinstance(history, dict) and len(history) <= MAX_HISTORY and _ids(list(history), MAX_HISTORY)
        and all(_ids(p, 2) for p in history.values())
        and isinstance(credits_, list) and 0 < len(credits_) <= 200
        and all(isinstance(c, dict) and _text(c.get("name"), 60) and _ids([c.get("key")], 1) for c in credits_)
        and isinstance(files, dict) and 0 < len(files) <= MAX_FILES
        and all(isinstance(f, dict) and type(f.get("size")) is int and f["size"] >= 0 and _ids([f.get("sha256")], 1)
                for f in files.values()))
    if not good:
        raise PackageError("這個模組包的清單寫得不對，所以不能裝。請作者重新打包一次。")
    _check_paths(list(files))
    if "iplot.py" not in files:
        raise PackageError("裡面沒有 iplot.py，不是 iPLoT 的模組。")
    if sum(f["size"] for f in files.values()) > MAX_UNPACKED:
        raise PackageError("解開之後超過 100 MB，所以不能裝。")


def rotation(old, new_public, new_recovery, recovery_key):
    """換金鑰的證明：用復原金鑰簽一句「old 這把換成新的這把，新的復原金鑰是這把」。"""
    statement = sign.canonical({"format": FORMAT, "old": old, "new": sign.fingerprint(new_public),
                                "recovery": new_recovery})
    return {"statement": statement.decode("utf-8"), "key": sign.encode(sign.public_of(recovery_key)),
            "signature": sign.encode(sign.sign(recovery_key, statement, ROTATE_USE))}


def _read_rotation(item):
    """回 (舊的指紋, 新的指紋, 新的復原金鑰指紋, 簽這句的那把的指紋)。"""
    statement, public = item["statement"].encode("utf-8"), sign.decode(item["key"])
    said = sign.parse(statement)
    if said.get("format") != FORMAT or not _ids([said["old"], said["new"], said["recovery"]], 3):
        raise ValueError("內容不對")
    if not sign.verify(public, sign.decode(item["signature"]), statement, ROTATE_USE):
        raise ValueError("簽章不對")
    return said["old"], said["new"], said["recovery"], sign.fingerprint(public)


def build(manifest, files, secret, rotations=()):
    """做出一個模組包（位元組）。做完自己讀一次，讀得回來才交出去。"""
    if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_UNPACKED:
        raise PackageError("模組太大了：最多 2000 個檔、100 MB。把不需要給別人的檔移出去再打包。")
    manifest = {**manifest, "format": FORMAT, "files": {
        rel: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for rel, data in files.items()}}
    raw = sign.canonical(manifest)
    signature = sign.canonical({
        "algorithm": sign.ALGORITHM, "key": sign.encode(sign.public_of(secret)),
        "signature": sign.encode(sign.sign(secret, raw, MODULE_USE)), "rotations": list(rotations)})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(SIGNATURE, signature)
        z.writestr(MANIFEST, raw)
        for rel in sorted(files):
            z.writestr(FILES + rel, files[rel])
    read(out.getvalue())
    return out.getvalue()


def _take(z, name, most):
    """解開一個檔，最多 most 個位元組：不信 zip 自己寫的大小，讀到超過就停。"""
    with z.open(name) as f:
        data = f.read(most + 1)
    if len(data) > most:
        raise PackageError("裡面的檔案比清單寫的大，所以不能裝。")
    return data


def read(data):
    """讀一個模組包，全部檢查過才回 Package；有一點不對就丟 PackageError。"""
    if len(data) > MAX_PACKED:
        raise PackageError("這個模組包超過 25 MB，所以不能裝。")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return _read(z)
    except sign.SignError as exc:
        raise PackageError(str(exc)) from exc
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, OSError, ValueError,
            KeyError, TypeError, AttributeError) as exc:
        raise PackageError("這個檔案讀不懂，可能沒有下載完整，或不是模組包。請作者再給你一次。") from exc


def _read(z):
    names = [i.filename for i in z.infolist()]
    if len(names) > MAX_FILES + 2 or len(set(names)) != len(names):
        raise PackageError("裡面的檔案太多，或同一個檔放了兩次，所以不能裝。")
    signed, raw = sign.parse(_take(z, SIGNATURE, MAX_SIGNATURE)), _take(z, MANIFEST, MAX_MANIFEST)
    if signed.get("algorithm") != sign.ALGORITHM:  # 接受哪一種由 iPLoT 決定，不是檔案說了算
        raise PackageError("這個模組包用了 iPLoT 不接受的簽章方式，所以不能裝。先更新「模組包」，再試一次。")
    public = sign.decode(signed["key"])
    if not sign.verify(public, sign.decode(signed["signature"]), raw, MODULE_USE):
        raise PackageError("簽章不對：這個檔案在作者簽好之後被改過，或已經損壞。不要安裝，請直接跟作者再拿一次。")
    manifest = sign.parse(raw)
    check_manifest(manifest)
    if manifest["author"]["key"] != sign.fingerprint(public):
        raise PackageError("清單寫的作者跟簽章的人不是同一個，所以不能裝。")
    if len(signed["rotations"]) > MAX_ROTATIONS:
        raise PackageError("換金鑰的紀錄太多，所以不能裝。")
    rotations = tuple(_read_rotation(r) for r in signed["rotations"])
    if set(names) != {MANIFEST, SIGNATURE, *(FILES + rel for rel in manifest["files"])}:
        raise PackageError("裡面的檔案跟作者簽過的清單對不上，所以不能裝。")
    files = {}
    for rel, want in manifest["files"].items():
        got = _take(z, FILES + rel, want["size"])
        if len(got) != want["size"] or hashlib.sha256(got).hexdigest() != want["sha256"]:
            raise PackageError(f"「{rel}」跟作者簽過的內容不一樣，所以不能裝。請直接跟作者再拿一次。")
        files[rel] = got
    return Package(hashlib.sha256(raw).hexdigest(), manifest, files, public, rotations,
                   tuple(signed["rotations"]))


# 權限：從真正會跑的程式讀，不信作者另外寫的說明

def permissions(files):
    """每個 iplot.py 頂層的 NET（連去哪、送什麼）、REQUIRES（要裝的套件）、PROVIDES（替別的模組做的事）。只讀不執行。"""
    found = {"net": {}, "requires": [], "provides": [], "unclear": []}
    for rel, data in sorted(files.items()):
        if rel.rpartition("/")[2] != "iplot.py":
            continue
        try:
            body = ast.parse(data).body
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            found["unclear"].append(f"{rel} 看不懂")
            continue
        for node in body:
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            for name in {t.id for t in targets if isinstance(t, ast.Name)} & {"NET", "REQUIRES", "PROVIDES"}:
                _note(found, rel, name, node.value)
    return {k: v if isinstance(v, dict) else sorted(set(v)) for k, v in found.items()}


def _note(found, rel, name, node):
    try:
        value = ast.literal_eval(node)
        if name == "NET":
            found["net"].update({str(k): str(v) for k, v in value.items()})
        else:
            found[name.lower()].extend(str(v) for v in ([value] if isinstance(value, str) else value))
    except (ValueError, TypeError, AttributeError, SyntaxError, RecursionError, MemoryError):
        found["unclear"].append(f"{rel} 的 {name}")


def added(now, before):
    """更新時只說多了什麼；同一個主機換了「送什麼」也算多。"""
    return {"net": {k: v for k, v in now["net"].items() if before["net"].get(k) != v},
            **{k: [v for v in now[k] if v not in before[k]] for k in ("requires", "provides", "unclear")}}
