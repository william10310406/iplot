"""「模組包」（D205）：後量子簽章、包的格式、更新／分岔／合併的判斷、從檔案安裝、換金鑰。全部不連網路。"""

import base64
import importlib.util
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from conftest import FakeApp

from core.scan import module_info

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "modules" / "模組包"
PASSWORD = "正確的馬、電池、訂書針"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, FOLDER / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sign = _load("pkg_sign", "pkg_sign.py")
fmt = _load("pkg_format", "pkg_format.py")
lineage = _load("pkg_lineage", "pkg_lineage.py")
store = _load("pkg_store", "pkg_store.py")
page = _load("module_package", "iplot.py")


@pytest.fixture(autouse=True)
def cheap_password(monkeypatch):
    monkeypatch.setitem(sign.SCRYPT, "n", 2 ** 4)  # 真的那個值由 test_password_cost 看著


class Person:
    """一個人、一台電腦：自己的 modules/、自己的模組包與紀錄。choose 是他下一次在對話框選的東西。"""

    def __init__(self, base, name):
        self.home, self.name = base / name, name
        self.modules = self.home / "modules"
        folder = self.modules / "模組包"
        folder.mkdir(parents=True)
        (folder / "iplot.py").write_text((FOLDER / "iplot.py").read_text(encoding="utf-8"), encoding="utf-8")
        self.app = FakeApp(self.home)
        self.app.module = module_info(folder, self.modules, 0)
        self.app.top_modules = lambda: tuple(module_info(p.parent, self.modules, 0) for p in self.modules.glob("*/iplot.py"))
        self.app.choose_files = lambda: [self.choose] if self.choose else []
        self.app.choose_folder = lambda: self.choose
        self.choose, self.recovery = None, None
        self.api = page.Api(self.app)

    def become_author(self):
        self.recovery = ok(self.api.create(self.name, PASSWORD))["recovery"]
        ok(self.api.keep(self.recovery[-9:]))
        return self

    def write(self, version, code="def run(app): pass\n", name="小工具", **more):
        folder = self.modules / name
        folder.mkdir(exist_ok=True)
        (folder / "iplot.py").write_text(code, encoding="utf-8", newline="\n")
        (folder / "CHANGELOG.md").write_text(f"# C\n\n## [Unreleased]\n\n## [{version}] - 2026-12-30\n", encoding="utf-8", newline="\n")
        for rel, text in more.items():
            (folder / rel).write_text(text, encoding="utf-8", newline="\n")
        return folder

    def pack(self, usb, name="小工具", merge=None):
        if merge:
            self.choose = merge
            ok(self.api.merge())
        ok(self.api.plan(name))
        self.choose = usb
        ok(self.api.pack(PASSWORD))
        return max(usb.glob("*.iplotpkg"), key=lambda p: p.stat().st_mtime_ns)

    def release(self, usb, version, code=None, merge=None):
        self.write(version, code or f"def run(app): return '{version}'\n")
        out = usb / f"{self.name}-{version}"
        out.mkdir(parents=True)
        return self.pack(out, merge=merge)

    def check(self, file):
        self.choose = file
        return self.api.check()

    def install(self, file, confirmed=False):
        ok(self.check(file))
        return self.api.install(confirmed)


def ok(result):
    assert result["error"] == ""
    return result


def tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def usb(tmp_path):
    (tmp_path / "usb").mkdir()
    return tmp_path / "usb"


@pytest.fixture
def ming(tmp_path):
    return Person(tmp_path, "小明").become_author()


@pytest.fixture
def hua(tmp_path):
    return Person(tmp_path, "小華").become_author()


# 簽章

VECTOR = json.loads((ROOT / "tests/fixtures/composite_mldsa65_ed25519.json").read_text(encoding="utf-8"))
RAW = {k: base64.b64decode(VECTOR[k]) for k in ("m", "pk", "sk", "s", "sWithContext")}
CONTEXT = base64.b64decode(VECTOR["ctx"])


def test_official_vectors():
    assert sign.public_of(RAW["sk"]) == RAW["pk"]
    assert sign.verify(RAW["pk"], RAW["s"], RAW["m"])
    assert sign.verify(RAW["pk"], RAW["sWithContext"], RAW["m"], CONTEXT)
    assert not sign.verify(RAW["pk"], RAW["sWithContext"], RAW["m"])  # 用途不同就不算
    assert sign.verify(RAW["pk"], sign.sign(RAW["sk"], b"x", b"c"), b"x", b"c")


@pytest.mark.parametrize("at", [0, sign.ML_SIGNATURE - 1, sign.ML_SIGNATURE, sign.SIGNATURE - 1])
def test_both_signatures_must_hold(at):
    broken = bytearray(RAW["s"])
    broken[at] ^= 1
    assert not sign.verify(RAW["pk"], bytes(broken), RAW["m"])


def test_one_good_half_from_another_key_is_not_enough():
    other = sign.sign(sign.new_secret(), RAW["m"])
    n = sign.ML_SIGNATURE
    assert not sign.verify(RAW["pk"], RAW["s"][:n] + other[n:], RAW["m"])
    assert not sign.verify(RAW["pk"], other[:n] + RAW["s"][n:], RAW["m"])
    assert not sign.verify(RAW["pk"], RAW["s"][:-1], RAW["m"])


def test_password_cost():
    fresh = importlib.util.module_from_spec(importlib.util.spec_from_file_location("pkg_sign_fresh", FOLDER / "pkg_sign.py"))
    fresh.__spec__.loader.exec_module(fresh)
    assert fresh.SCRYPT == {"n": 65536, "r": 8, "p": 1}


def test_locked_key_needs_the_password():
    secret = sign.new_secret()
    box = sign.lock(secret, PASSWORD)
    assert sign.unlock(box, PASSWORD) == secret
    with pytest.raises(sign.SignError, match="密碼不對"):
        sign.unlock(box, PASSWORD + "x")
    with pytest.raises(sign.SignError, match="至少"):
        sign.lock(secret, "short")


def test_recovery_text_catches_a_typo():
    root = sign.new_recovery()
    text = sign.recovery_text(root)
    assert sign.recovery_root(text.lower().replace("-", " ")) == root
    wrong = ("B" if text[0] == "A" else "A") + text[1:]
    for bad in (wrong, text[:-1], "", "一二三"):
        with pytest.raises(sign.SignError, match="抄錯"):
            sign.recovery_root(bad)


def test_without_the_library_nothing_is_installed(ming, hua, usb, monkeypatch):
    file = ming.release(usb, "1.0.0")
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.asymmetric.mldsa", None)
    monkeypatch.delattr("cryptography.hazmat.primitives.asymmetric.mldsa", raising=False)
    assert not hua.api.state()["ready"]
    assert "安裝簽章套件" in hua.check(file)["error"]
    assert "先選一個模組包" in hua.api.install(True)["error"]
    assert not (hua.modules / "小工具").exists()


# 格式

def rezip(file, change):
    """照原樣重做一個 zip，change 改 {檔名: 內容}。"""
    with zipfile.ZipFile(io.BytesIO(file.read_bytes())) as z:
        inside = {n: z.read(n) for n in z.namelist()}
    change(inside)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in inside.items():
            z.writestr(name, data)
    return out.getvalue()


def test_one_changed_byte_anywhere_is_refused(ming, usb):
    file = ming.release(usb, "1.0.0")
    fmt.read(file.read_bytes())

    def flip(name):
        def change(inside):
            data = bytearray(inside[name])
            data[len(data) // 2] ^= 1
            inside[name] = bytes(data)
        return change
    for name in ("files/iplot.py", "files/CHANGELOG.md", "manifest.json", "signature.json"):
        with pytest.raises(fmt.PackageError):
            fmt.read(rezip(file, flip(name)))


def test_extra_missing_or_doubled_files_are_refused(ming, usb):
    file = ming.release(usb, "1.0.0")
    with pytest.raises(fmt.PackageError, match="對不上"):
        fmt.read(rezip(file, lambda d: d.update({"files/extra.py": b""})))
    with pytest.raises(fmt.PackageError, match="對不上"):
        fmt.read(rezip(file, lambda d: d.pop("files/iplot.py")))
    out = io.BytesIO(file.read_bytes())
    with zipfile.ZipFile(out, "a") as z, pytest.warns(UserWarning):
        z.writestr("files/iplot.py", b"other")
    with pytest.raises(fmt.PackageError, match="兩次"):
        fmt.read(out.getvalue())


def test_rezipping_keeps_the_same_id(ming, usb):
    file = ming.release(usb, "1.0.0")
    assert fmt.read(rezip(file, lambda d: None)).id == fmt.read(file.read_bytes()).id


def test_only_our_algorithm_is_accepted(ming, usb):
    file = ming.release(usb, "1.0.0")

    def change(inside):
        inside["signature.json"] = inside["signature.json"].replace(sign.ALGORITHM.encode(), b"none")
    with pytest.raises(fmt.PackageError, match="不接受的簽章方式"):
        fmt.read(rezip(file, change))


def signed(content, secret=None, **over):
    """不經過 build 的檢查，直接簽一份想怎麼寫就怎麼寫的清單：壞作者也有自己的金鑰，簽章是對的。"""
    secret = secret or sign.new_secret()
    me = sign.fingerprint(sign.public_of(secret))
    m = {"format": 1, "name": "小工具", "version": "1.0.0", "author": {"name": "壞人", "key": me, "recovery": "a" * 64},
         "parents": [], "history": {}, "credits": [{"name": "壞人", "key": me}],
         "files": {r: {"size": len(d), "sha256": fmt.hashlib.sha256(d).hexdigest()} for r, d in content.items()}, **over}
    raw = sign.canonical(m)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", raw)
        z.writestr("signature.json", sign.canonical({
            "algorithm": sign.ALGORITHM, "key": sign.encode(sign.public_of(secret)), "rotations": [],
            "signature": sign.encode(sign.sign(secret, raw, fmt.MODULE_USE))}))
        for rel, data in content.items():
            z.writestr("files/" + rel, data)
    return out.getvalue()


def test_the_hand_signed_helper_makes_good_packages():
    assert fmt.read(signed({"iplot.py": b""})).name == "小工具"


@pytest.mark.parametrize("path", [
    "../iplot.py", "a/../../b.py", "/etc/x", "C:/x", "a\\b.py", ".origin", "sub/.unconfirmed", ".local/紀錄.json",
    "__pycache__/x.pyc", "con.txt", "a./b", "a /b", "a//b", "設定.json", "x\u202ey.py", "x\x00.py", "e\u0301.py", "IPLOT.py", "iplot.py/x"])
def test_bad_paths_are_refused(path):
    with pytest.raises(fmt.PackageError):
        fmt.read(signed({"iplot.py": b"", path: b"x"}))


@pytest.mark.parametrize("over", [
    {"name": "../x"}, {"name": ".x"}, {"name": 3}, {"version": "1"}, {"version": "1.0.0\n"}, {"author": None}, {"author": []},
    {"parents": ["a" * 64] * 2}, {"parents": ["a" * 64, "b" * 64, "c" * 64]}, {"parents": ["x"]}, {"parents": [["a"]]},
    {"history": {"a" * 64: "b"}}, {"history": []}, {"credits": []}, {"credits": [1]}, {"files": {}}, {"files": {"iplot.py": 1}},
    {"files": {"iplot.py": {"size": True, "sha256": "a" * 64}}}, {"format": 2}])
def test_bad_manifests_are_refused(over):
    with pytest.raises(fmt.PackageError):
        fmt.read(signed({"iplot.py": b""}, **over))


def test_author_in_the_manifest_must_be_the_signer():
    with pytest.raises(fmt.PackageError, match="不是同一個"):
        fmt.read(signed({"iplot.py": b""}, author={"name": "x", "key": "b" * 64, "recovery": "a" * 64}))


def test_limits(monkeypatch):
    with pytest.raises(fmt.PackageError, match="25 MB"):
        fmt.read(b"\0" * (fmt.MAX_PACKED + 1))
    bomb = signed({"iplot.py": b"", "big.txt": b"0" * 5000})
    monkeypatch.setattr(fmt, "MAX_UNPACKED", 4000)
    with pytest.raises(fmt.PackageError, match="100 MB"):
        fmt.read(bomb)
    many = signed({"iplot.py": b"", **{f"{i}.txt": b"" for i in range(9)}})
    monkeypatch.setattr(fmt, "MAX_FILES", 5)
    with pytest.raises(fmt.PackageError, match="太多"):
        fmt.read(many)


def test_a_file_bigger_than_its_listing_stops_early():
    lie = signed({"iplot.py": b"", "big.txt": b"0" * 5000}, files={
        "iplot.py": {"size": 0, "sha256": fmt.hashlib.sha256(b"").hexdigest()}, "big.txt": {"size": 10, "sha256": "a" * 64}})
    with pytest.raises(fmt.PackageError, match="比清單寫的大"):
        fmt.read(lie)


@pytest.mark.parametrize("junk", [b"", b"PK\x03\x04", b"hello" * 100])
def test_junk_is_a_plain_sentence(junk):
    with pytest.raises(fmt.PackageError, match="讀不懂"):
        fmt.read(junk)


def test_same_key_twice_is_refused():
    with pytest.raises(ValueError, match="兩次"):
        sign.parse(b'{"a":1,"a":2}')


# 用 USB 互傳

def test_two_computers_exchange_by_usb(ming, hua, usb):
    first = ming.release(usb, "1.0.0")
    r = ok(hua.check(first))
    assert (r["kind"], r["known"], r["ask"], r["author"]) == ("new", False, False, "小明")
    ok(hua.api.install())
    folder = hua.modules / "小工具"
    assert (folder / "iplot.py").read_bytes() == (ming.modules / "小工具" / "iplot.py").read_bytes()
    assert (folder / ".unconfirmed").exists()
    assert store.read_origin(folder)["version"] == "1.0.0"
    assert hua.app.rescans == 1
    r = ok(hua.check(ming.release(usb, "1.1.0")))
    assert (r["kind"], r["known"], r["ask"]) == ("update", True, False)
    done = ok(hua.api.install())
    assert "return '1.1.0'" in (folder / "iplot.py").read_text(encoding="utf-8")
    saved, = (folder / ".history").glob("*.zip")
    assert saved.name in done["text"]
    assert b"return '1.0.0'" in zipfile.ZipFile(saved).read("iplot.py")
    assert not list(hua.modules.glob(".package-tmp-*"))


def test_core_and_workshop_treat_it_as_an_outside_module(ming, hua, usb, monkeypatch):
    from core import guard
    ok(hua.install(ming.release(usb, "1.0.0")))
    folder = hua.modules / "小工具"
    assert guard.outsider(hua.home, folder)
    spec = importlib.util.spec_from_file_location("workshop_for_package", ROOT / "modules/工作坊/workshop.py")
    workshop = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workshop)
    assert workshop.state({"name": "小工具", "version": "1.0.0", "zip_url": "x", "sha256": "y"}, hua.modules) == "installed"


def test_merge_keeps_both_parents_and_is_never_an_update_from_someone_else(ming, hua, usb):
    first = ming.release(usb, "1.0.0")
    ok(hua.install(first))
    his = ming.release(usb, "1.1.0")
    hers = hua.release(usb, "1.0.1")
    merged = hua.release(usb, "1.2.0", merge=his)
    package = fmt.read(merged.read_bytes())
    ids = [fmt.read(f.read_bytes()).id for f in (hers, his)]
    assert package.manifest["parents"] == ids
    assert [c["name"] for c in package.manifest["credits"]] == ["小明", "小華"]
    r = ok(ming.check(merged))
    assert (r["kind"], r["merge"], r["ask"]) == ("theirs", True, True)
    before = tree(ming.modules / "小工具")
    assert "先勾選" in ming.api.install()["error"]
    assert tree(ming.modules / "小工具") == before
    ok(ming.api.install(True))
    assert ok(ming.check(hua.release(usb, "1.3.0")))["kind"] == "update"


def test_a_merge_by_the_author_i_follow_is_an_update(ming, hua, usb, tmp_path):
    first = ming.release(usb, "1.0.0")
    ok(hua.install(first))
    reader = Person(tmp_path, "讀者")
    ok(reader.install(first))
    merged = ming.release(usb, "1.2.0", merge=hua.release(usb, "1.0.1"))
    assert ok(reader.check(merged))["kind"] == "update"


def test_fork_old_and_stranger(ming, hua, usb, tmp_path):
    first = ming.release(usb, "1.0.0")
    copy = tree(ming.home)
    ok(hua.install(first))
    second = ming.release(usb, "1.1.0")
    ok(hua.install(second))
    r = ok(hua.check(first))
    assert (r["kind"], r["ask"]) == ("older", True)
    other = Person(tmp_path, "另一台")  # 同一位作者，從 1.0.0 分出另一條
    for rel, data in copy.items():
        (other.home / rel).parent.mkdir(parents=True, exist_ok=True)
        (other.home / rel).write_bytes(data)
    r = ok(hua.check(other.release(usb, "1.5.0")))
    assert (r["kind"], r["ask"]) == ("fork", True)
    r = ok(hua.check(Person(tmp_path, "路人").become_author().release(usb, "9.0.0")))
    assert (r["kind"], r["ask"]) == ("stranger", True)


def test_deleting_the_module_does_not_forget_the_newest_version(ming, hua, usb):
    first, second = ming.release(usb, "1.0.0"), ming.release(usb, "1.1.0")
    ok(hua.install(second))
    store.shutil.rmtree(hua.modules / "小工具")
    assert ok(hua.check(first))["kind"] == "older"
    assert ok(hua.check(second))["kind"] == "new"


def test_history_with_a_hole_is_not_an_update():
    a, b, c, d = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)
    who = {"name": "x", "key": "1" * 64, "recovery": "2" * 64}
    authors = {who["key"]: {"name": "x", "recovery": who["recovery"]}}
    head = {"id": a, "newest": "1.0.0", "author": who["key"], "history": {a: []}}

    def judge(history, version="2.0.0"):
        return lineage.judge(head, fmt.Package(d, {"author": who, "version": version, "parents": [c], "history": history}, {}, b""),
                             authors, {})
    assert judge({c: [b], b: [a], a: []}) == "update"
    assert judge({c: [b]}) == "incomplete"
    assert judge({c: [b], b: []}) == "fork"
    assert judge({c: [a], a: []}, "0.9.0") == "older"
    assert judge({c: [b, a], a: []}) == "update"  # 兩個上一版，有一邊接得上


def test_long_history_is_trimmed_not_refused(monkeypatch):
    ids = [f"{i:064x}" for i in range(9)]
    history = {ids[i]: ids[i + 1:i + 2] for i in range(9)}
    monkeypatch.setattr(fmt, "MAX_HISTORY", 4)
    assert list(lineage.trim(history, [ids[0]])) == ids[:4]
    assert not lineage.ancestors(lineage.trim(history, [ids[0]]), ids[0])[1]


# 裝下去會動到什麼

def test_my_own_module_is_not_replaced_without_asking(ming, hua, usb):
    file = ming.release(usb, "1.0.0")
    folder = hua.write("0.1.0", "# 我自己寫的\n")
    r = ok(hua.check(file))
    assert r["ask"] and "你自己寫的" in r["losses"][0]
    assert "先勾選" in hua.api.install()["error"]
    assert (folder / "iplot.py").read_text(encoding="utf-8") == "# 我自己寫的\n"
    ok(hua.api.install(True))
    saved, = (folder / ".history").glob("*.zip")
    assert zipfile.ZipFile(saved).read("iplot.py").decode() == "# 我自己寫的\n"


def test_the_installer_itself_also_refuses_without_confirmation(ming, hua, usb):
    package = fmt.read(ming.release(usb, "1.0.0").read_bytes())
    folder = hua.write("0.1.0", "# 我自己寫的\n")
    with pytest.raises(store.StoreError, match="要先確認"):
        store.install(package, hua.modules)
    assert (folder / "iplot.py").read_text(encoding="utf-8") == "# 我自己寫的\n"


def test_update_keeps_my_data_drops_old_program_and_warns_about_edits(ming, hua, usb):
    ming.write("1.0.0", old_part="x = 1\n")
    ok(hua.install(ming.pack(usb)))
    folder = hua.modules / "小工具"
    (folder / ".local").mkdir()
    (folder / ".local" / "a.json").write_text("我的", encoding="utf-8")
    (folder / "筆記.txt").write_text("我的", encoding="utf-8")
    (ming.modules / "小工具" / "old_part").unlink()
    second = ming.release(usb, "1.1.0")
    assert ok(hua.check(second))["losses"] == []
    ok(hua.api.install())
    assert not (folder / "old_part").exists()
    assert (folder / ".local" / "a.json").read_text(encoding="utf-8") == (folder / "筆記.txt").read_text(encoding="utf-8") == "我的"
    (folder / "iplot.py").write_text("# 改過\n", encoding="utf-8")
    ming.write("1.2.0", **{"筆記.txt": "作者的"})
    r = ok(hua.check(ming.pack(usb)))
    assert r["kind"] == "update" and r["ask"] and len(r["losses"]) == 2
    ok(hua.api.install(True))
    assert (folder / "筆記.txt").read_text(encoding="utf-8") == "作者的"


@pytest.mark.parametrize("fails_at", [1, 2, 3])
def test_a_failed_swap_leaves_the_old_one_whole(ming, hua, usb, monkeypatch, fails_at):
    ok(hua.install(ming.release(usb, "1.0.0")))
    folder = hua.modules / "小工具"
    before = tree(folder)
    ok(hua.check(ming.release(usb, "1.1.0")))
    real, calls = os.rename, []

    def rename(a, b):
        calls.append(a)
        if len(calls) == fails_at:
            raise PermissionError("開著")
        real(a, b)
    monkeypatch.setattr(store.os, "rename", rename)
    assert "原本的模組沒有動" in hua.api.install()["error"]
    after = {k: v for k, v in tree(folder).items() if not k.startswith(".history/")}
    assert after == before
    assert not list(hua.modules.glob(".package-tmp-*"))


def test_if_it_cannot_be_put_back_the_old_one_is_kept_and_named(ming, hua, usb, monkeypatch):
    ok(hua.install(ming.release(usb, "1.0.0")))
    ok(hua.check(ming.release(usb, "1.1.0")))
    real, calls = os.rename, []

    def rename(a, b):
        calls.append(a)
        if len(calls) > 1:
            raise PermissionError("開著")
        real(a, b)
    monkeypatch.setattr(store.os, "rename", rename)
    said = hua.api.install()["error"]
    kept, = hua.modules.glob(".package-tmp-*/old")
    assert str(kept) in said and (kept / "iplot.py").exists()


@pytest.mark.parametrize("name", ["工作坊", "核心", "模組包"])
def test_bundled_modules_cannot_be_replaced(hua, usb, name):
    file = usb / "x.iplotpkg"
    file.write_bytes(signed({"iplot.py": b""}, name=name))
    assert "不能用模組包換掉" in hua.check(file)["error"]


def test_bundled_list_matches_the_core():
    hashes = json.loads((ROOT / "modules/核心/core/bundled_hashes.json").read_text(encoding="utf-8"))
    assert {k for k in hashes if not k.startswith(".")} <= set(store.BUNDLED)


def test_a_symlinked_module_folder_is_not_followed(hua, usb, tmp_path):
    file, outside = usb / "x.iplotpkg", tmp_path / "outside"
    file.write_bytes(signed({"iplot.py": b""}))
    outside.mkdir()
    (hua.modules / "小工具").symlink_to(outside, target_is_directory=True)
    assert "捷徑" in hua.check(file)["error"]
    assert list(outside.iterdir()) == []


# 權限

def test_permissions_are_read_from_the_program_and_updates_show_only_what_is_new(ming, hua, usb):
    ok(hua.install(ming.release(usb, "1.0.0", 'NET = {"a.example": "名字"}\nREQUIRES = ["numpy"]\n')))
    r = ok(hua.check(ming.release(usb, "1.1.0", 'NET: dict = {"a.example": "名字", "b.example": "檔案"}\n'
                                                'REQUIRES = ["numpy"]\nPROVIDES = {"menu.module": "x"}\n')))
    assert r["only_new"]
    assert r["permissions"] == {"net": {"b.example": "檔案"}, "requires": [], "provides": ["menu.module"], "unclear": []}


def test_unreadable_permissions_are_said_not_hidden():
    got = fmt.permissions({"iplot.py": b"NET = make()\nREQUIRES = 3\n", "sub/iplot.py": b"def (", "x.py": b"NET = {'c': 'd'}"})
    assert got["unclear"] == ["iplot.py 的 NET", "iplot.py 的 REQUIRES", "sub/iplot.py 看不懂"]
    assert got["net"] == {}


# 金鑰

def test_a_new_key_proved_by_the_recovery_key_continues_the_line(ming, hua, usb):
    first = ming.release(usb, "1.0.0")
    ok(hua.install(first))
    stolen = Person(usb.parent, "偷金鑰的人")
    for rel, data in tree(ming.home).items():
        (stolen.home / rel).parent.mkdir(parents=True, exist_ok=True)
        (stolen.home / rel).write_bytes(data)
    old = ming.recovery
    new = ok(ming.api.rotate(old, PASSWORD))["recovery"]
    ok(ming.api.keep(new[-9:]))
    r = ok(hua.check(ming.release(usb, "1.1.0")))
    assert (r["kind"], r["changed_key"], r["alike"]) == ("update", True, [])
    ok(hua.api.install())
    r = ok(hua.check(stolen.release(usb, "1.2.0")))
    assert (r["kind"], r["blocked"]) == ("revoked", True)
    assert "作廢" in hua.api.install(True)["error"]
    assert "不是這位作者現在的復原金鑰" in ming.api.rotate(old, PASSWORD)["error"]


def test_stolen_signing_key_cannot_change_the_recovery_key(ming, hua, usb):
    ok(hua.install(ming.release(usb, "1.0.0")))
    book = store.Book(ming.app.module.folder)
    book.data["me"]["recovery"] = "f" * 64
    book.save()
    r = ok(hua.check(ming.release(usb, "1.1.0")))
    assert (r["kind"], r["blocked"]) == ("recovery", True)


def test_a_forged_rotation_is_refused_or_ignored(ming, hua, usb):
    ok(hua.install(ming.release(usb, "1.0.0")))
    victim = store.Book(ming.app.module.folder).data["me"]["key"]
    thief, fake = sign.new_secret(), sign.recovery_secret(sign.new_recovery())
    mine, mark = sign.fingerprint(sign.public_of(thief)), sign.fingerprint(sign.public_of(fake))
    proof = fmt.rotation(victim, sign.public_of(thief), mark, fake)  # 自己做的復原金鑰，不是小明的
    manifest = {"name": "小工具", "version": "2.0.0", "author": {"name": "小明", "key": mine, "recovery": mark},
                "parents": [], "history": {}, "credits": [{"name": "小明", "key": mine}]}
    file = usb / "forged.iplotpkg"
    file.write_bytes(fmt.build(manifest, {"iplot.py": b""}, thief, [proof]))
    r = ok(hua.check(file))
    assert (r["kind"], r["changed_key"], r["alike"]) == ("stranger", False, ["小明"])
    broken = {**proof, "statement": proof["statement"].replace(mark, "e" * 64)}
    with pytest.raises(fmt.PackageError):
        fmt.build(manifest, {"iplot.py": b""}, thief, [broken])


def test_new_computer_continues_with_an_old_package_and_the_paper(ming, hua, usb, tmp_path):
    ok(hua.install(ming.release(usb, "1.0.0")))
    second = ming.release(usb, "1.1.0")
    fresh = Person(tmp_path, "新電腦")
    assert "以前打包的檔" in fresh.api.rotate(ming.recovery, PASSWORD)["error"]
    ok(fresh.install(second))
    ok(fresh.check(second))
    text = ok(fresh.api.rotate(ming.recovery, PASSWORD))["recovery"]
    ok(fresh.api.keep(text[-9:]))
    assert ok(hua.check(fresh.release(usb, "1.2.0")))["kind"] == "update"


def test_key_is_saved_only_after_the_recovery_key_is_copied(tmp_path):
    p = Person(tmp_path, "新人")
    text = ok(p.api.create("新人", PASSWORD))["recovery"]
    assert "不一樣" in p.api.keep("AAAA-AAAA")["error"]
    assert ok(p.api.state())["me"] is None
    ok(p.api.keep(text[-9:].lower()))
    saved = store.Book(p.app.module.folder).path
    assert text not in saved.read_text(encoding="utf-8")
    if os.name == "posix":
        assert saved.stat().st_mode & 0o077 == 0
    assert "已經有" in p.api.create("新人", PASSWORD)["error"]


def test_a_broken_book_stops_instead_of_starting_over(ming):
    path = store.Book(ming.app.module.folder).path
    path.write_text("{", encoding="utf-8")
    assert "備份" in ming.api.state()["error"]
    assert path.read_text(encoding="utf-8") == "{"


# 打包

def test_private_files_stay_home(ming, usb):
    folder = ming.write("1.0.0", **{"設定.json": "{}", ".env": "秘密", "run.pid": "1"})
    (folder / ".local").mkdir()
    (folder / ".local" / "key").write_text("秘密", encoding="utf-8")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.pyc").write_bytes(b"")
    assert ok(ming.api.plan("小工具"))["files"] == ["CHANGELOG.md", "iplot.py"]


def test_a_symlink_is_not_packed(ming, tmp_path):
    folder = ming.write("1.0.0")
    (folder / "x.txt").symlink_to(tmp_path / "secret")
    assert "捷徑" in ming.api.plan("小工具")["error"]


def test_a_folder_that_leads_outside_is_not_packed(ming, tmp_path, monkeypatch):
    """Windows 的 junction 不算 symlink：看它實際指到哪裡。"""
    folder, outside = ming.write("1.0.0"), tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("秘密", encoding="utf-8")
    (folder / "sub").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(store.Path, "is_symlink", lambda self: False)
    assert "捷徑" in ming.api.plan("小工具")["error"]


def test_version_must_go_up_and_be_readable(ming, usb):
    folder = ming.write("1.0.0")
    ming.pack(usb)
    assert "要比 1.0.0 大" in ming.api.plan("小工具")["error"]
    (folder / "CHANGELOG.md").unlink()
    assert "讀不到版本號" in ming.api.plan("小工具")["error"]


def test_what_was_shown_is_what_is_signed(ming, usb):
    folder = ming.write("1.0.0", "# 看過的\n")
    ok(ming.api.plan("小工具"))
    (folder / "iplot.py").write_text("# 後來改的\n", encoding="utf-8")
    ming.choose = usb
    assert "密碼不對" in ming.api.pack("x" * 12)["error"]
    ok(ming.api.pack(PASSWORD))
    file, = usb.glob("*.iplotpkg")
    assert file.name == "小工具-1.0.0.iplotpkg"
    assert fmt.read(file.read_bytes()).files["iplot.py"].decode() == "# 看過的\n"


def test_an_existing_file_is_not_overwritten(ming, usb):
    ming.write("1.0.0")
    ok(ming.api.plan("小工具"))
    ming.choose = usb
    (usb / "小工具-1.0.0.iplotpkg").write_bytes(b"other")
    assert "已經有" in ming.api.pack(PASSWORD)["error"]
    assert (usb / "小工具-1.0.0.iplotpkg").read_bytes() == b"other"


def test_merging_what_is_already_there_is_refused(ming, usb):
    first = ming.release(usb, "1.0.0")
    ming.write("1.1.0")
    ming.choose = first
    ok(ming.api.merge())
    assert "早就在你的版本裡" in ming.api.plan("小工具")["error"]


# 裝套件

@pytest.mark.parametrize("code, says", [(0, "裝好了"), (1, "沒有裝成")])
def test_setup_installs_a_pinned_wheel_into_its_own_folder(hua, monkeypatch, code, says):
    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, code, "", "ERROR: 沒有網路")
    monkeypatch.setattr(page.subprocess, "run", run)
    hua.api._install_library()
    argv, = seen
    assert argv[argv.index("--target") + 1] == str(page.LIB) and argv[-1].startswith("cryptography==") and ":all:" in argv
    state = hua.api.setup_state()
    assert not state["busy"] and says in state["text"]
    assert bool(hua.app.logs) == bool(code)


@pytest.mark.parametrize("system, machine, version", [
    ("darwin", "x86_64", "48.0.1"), ("darwin", "arm64", "51.0.1"), ("win32", "AMD64", "51.0.1"), ("linux", "x86_64", "51.0.1")])
def test_only_intel_macs_get_the_older_library(monkeypatch, system, machine, version):
    monkeypatch.setattr(page.sys, "platform", system)
    monkeypatch.setattr(page.platform, "machine", lambda: machine)
    assert page.wanted() == f"cryptography=={version}"


def test_the_page_never_puts_package_text_in_as_html(hua):
    page.run(hua.app)
    (_, html, api), = hua.app.pages
    assert isinstance(api, page.Api)
    for risky in ("innerHTML", "insertAdjacentHTML", "document.write", "outerHTML"):
        assert risky not in html
