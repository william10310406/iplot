"""模組包：把自己的模組簽名打包成一個檔，用 USB 或任何方式交給別人；別人從檔案安裝，不用伺服器、不用網路。

安裝前會檢查簽章，再告訴你：是誰做的、是不是你裝著的那一版的更新、會連到哪裡、要裝什麼套件（D205）。
簽章同時用後量子的 ML-DSA-65 和傳統的 Ed25519，兩個都對才裝得進去。
第一次要連網裝一個檢查簽章用的套件，裝好之後斷網也能用。"""

import functools
import platform
import subprocess
import sys
import threading
from pathlib import Path

import pkg_format as fmt
import pkg_lineage as lineage
import pkg_sign as sign
import pkg_store as store

ICON = "📦"
NEEDS = ("app.page",)
REQUIRES = ["cryptography>=48"]
NET = {"pypi.org": "按「安裝簽章套件」時查 cryptography 的版本，不送你的資料",
       "files.pythonhosted.org": "按「安裝簽章套件」時下載 cryptography，不送你的資料"}
SCREEN = "一頁三塊：從檔案安裝、打包我的模組、我的作者金鑰"
LIB = Path(__file__).resolve().parent / ".local" / "lib"
ERRORS = (sign.SignError, fmt.PackageError, store.StoreError)
OOPS = "檔案讀不到或存不進去。看一下磁碟還有沒有空間、隨身碟有沒有拔掉，再試一次。"

if LIB.is_dir():
    sys.path.insert(0, str(LIB))


def wanted():
    """釘死版本。Intel 的 Mac 只到 48.0.1，之後的版本沒有給它的檔。"""
    intel_mac = sys.platform == "darwin" and platform.machine() == "x86_64"  # 先看系統：Windows 上問 machine 會另開程序
    return "cryptography==48.0.1" if intel_mac else "cryptography==51.0.1"


def safely(work):
    """頁面按的每一個動作：出錯回一句中文，頁面不會停在那裡沒反應。"""
    @functools.wraps(work)
    def call(self, *args):
        try:
            return {"error": "", **(work(self, *args) or {})}
        except ERRORS as exc:
            return {"error": str(exc)}
        except OSError:
            return {"error": OOPS}
    return call


class Api:
    """頁面能按的。檢查過的那一包留在這裡，安裝的就是檢查過的那一份，不再回去讀檔。"""

    def __init__(self, app):
        self._app, self._folder, self._modules = app, app.module.folder, app.module.folder.parent
        self._package = self._merged = self._plan = self._pending = None
        self._setup = {"busy": False, "text": ""}

    # 狀態

    @safely
    def state(self):
        me = store.Book(self._folder).data["me"]
        mine = [m.folder.name for m in self._app.top_modules() if not store.bundled(m.folder.name, m.folder.parent)]
        return {"ready": sign.ready(), "modules": sorted(set(mine)),
                "me": me and {"name": me["name"], "mark": sign.short(me["key"])}}

    @safely
    def setup(self):
        if not self._setup["busy"]:
            self._setup = {"busy": True, "text": ""}
            threading.Thread(target=self._install_library, daemon=True).start()

    def setup_state(self):
        return {**self._setup, "error": ""}

    def _install_library(self):
        text = "沒有裝成。確認網路之後再按一次。"
        try:
            done = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--target", str(LIB), "--upgrade", "--no-input",
                 "--only-binary", ":all:", "--disable-pip-version-check", wanted()],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=900)
            if done.returncode == 0:
                text = "裝好了。關掉這個視窗，再打開一次「模組包」。"
            else:
                self._app.log("模組包：" + (done.stderr.strip() or done.stdout.strip())[-1500:])
                text += "詳細原因寫在面板的訊息區。"
        except subprocess.TimeoutExpired:
            text = "等太久了，沒有裝成。換個網路再按一次。"
        except OSError:
            text = OOPS
        finally:
            self._setup = {"busy": False, "text": text}

    # 安裝

    def _pick(self):
        """讓使用者選一個模組包，檢查過才回；沒選回 None。"""
        chosen = self._app.choose_files()
        if not chosen:
            return None
        if len(chosen) > 1:
            raise store.StoreError("一次選一個模組包就好。")
        with open(chosen[0], "rb") as f:
            return fmt.read(f.read(fmt.MAX_PACKED + 1))

    @safely
    def check(self):
        self._package = None
        package = self._pick()
        if package is None:
            return {"none": True}
        report = self._report(package)
        self._package = package
        return report

    def _report(self, package):
        book, folder = store.Book(self._folder), store.target(package, self._modules)
        kind, before = book.judge(package, folder), {}
        if folder.exists() and store.read_origin(folder):
            before = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("iplot.py") if p.is_file()}
        now, known = fmt.permissions(package.files), package.author in book.data["authors"]
        return {"name": package.name, "version": package.version, "author": package.manifest["author"]["name"],
                "mark": sign.short(package.author), "known": known, "kind": kind, "say": lineage.SAY[kind],
                "blocked": kind in lineage.BLOCKED, "losses": store.losses(package, folder),
                "ask": kind not in lineage.PLAIN or bool(store.losses(package, folder)),
                "changed_key": bool(lineage.replaced(book.data["authors"], package)),
                "merge": len(package.manifest["parents"]) == 2, "alike": lineage.lookalikes(package, book.data["authors"]),
                "credits": [c["name"] for c in package.manifest["credits"]],
                "permissions": fmt.added(now, fmt.permissions(before)) if before else now, "only_new": bool(before)}

    @safely
    def install(self, confirmed=False):
        package = self._package
        if package is None:
            raise store.StoreError("先選一個模組包。")
        report = self._report(package)  # 看完報告到按下安裝之間，資料夾可能變了：重看一次
        if report["blocked"]:
            raise store.StoreError(report["say"])
        if report["ask"] and confirmed is not True:
            raise store.StoreError("這一版要先勾選「我看過了」才能裝。")
        saved = store.install(package, self._modules, confirmed=confirmed is True)
        self._package = None
        store.Book(self._folder).remember(package)
        self._app.rescan()
        return {"text": f"「{package.name}」{package.version} 裝好了。第一次執行前，iPLoT 會再問你一次。"
                        + (f"換下來的舊版存在模組資料夾的 .history/{saved.name}。" if saved else "")}

    # 打包

    def _module(self, name):
        for info in self._app.top_modules():
            if info.folder.name == name and not store.bundled(name, info.folder.parent):
                return info.folder
        raise store.StoreError("找不到這個模組。關掉這一頁再打開一次。")

    @safely
    def merge(self):
        """選要合進來的那一版。程式要先自己合好，這裡只記下「這一版也接在那一版後面」。"""
        self._merged = self._pick()
        got = self._merged
        return {"text": f"會記下：合進 {got.manifest['author']['name']} 的「{got.name}」{got.version}。" if got else ""}

    @safely
    def plan(self, name):
        self._plan = None
        folder, book = self._module(name), store.Book(self._folder)
        me = book.data["me"]
        if not me:
            raise store.StoreError("還沒有作者金鑰。先在最下面「我的作者金鑰」做一把。")
        author = {k: me[k] for k in ("name", "key", "recovery")}
        if self._merged and self._merged.name != name:
            raise store.StoreError(f"要合進來的是「{self._merged.name}」，跟現在選的模組不同名。")
        files = store.collect(folder)
        manifest = store.draft(name, folder, author, book.head(name, folder), self._merged)
        self._plan = (manifest, files, me)
        return {"version": manifest["version"], "files": sorted(files), "parents": len(manifest["parents"]),
                "credits": [c["name"] for c in manifest["credits"]], "permissions": fmt.permissions(files)}

    @safely
    def pack(self, password):
        if self._plan is None:
            raise store.StoreError("先按「看看會包進什麼」。")
        manifest, files, me = self._plan
        secret = sign.unlock(me["box"], str(password))
        data = fmt.build(manifest, files, secret, me["rotations"])
        where = self._app.choose_folder()
        if where is None:
            return {"none": True}
        path = Path(where) / f"{manifest['name']}-{manifest['version']}{fmt.SUFFIX}"
        try:
            with open(path, "xb") as f:
                f.write(data)
        except FileExistsError:
            raise store.StoreError(f"那裡已經有「{path.name}」了。換個資料夾，或先把舊的移開。") from None
        store.Book(self._folder).remember(fmt.read(data), made=True)
        self._plan = self._merged = None
        return {"text": f"做好了：{path}。把這個檔交給對方，請他用「從檔案安裝」打開。"}

    # 作者金鑰

    @safely
    def create(self, name, password):
        if store.Book(self._folder).data["me"]:
            raise store.StoreError("這台電腦已經有作者金鑰了。")
        name = str(name).strip()
        if not name or len(name) > 60:
            raise store.StoreError("作者名稱要有 1 到 60 個字。")
        return self._new_key(name, str(password), [], None)

    @safely
    def rotate(self, recovery, password):
        """金鑰被偷、忘記密碼、換電腦：用復原金鑰換一把新的。新電腦沒有紀錄時，先在上面選自己以前的模組包。"""
        me = store.Book(self._folder).data["me"]
        if me is None and self._package:
            p = self._package
            me = {**p.manifest["author"], "rotations": list(p.proofs)}
        if me is None:
            raise store.StoreError("這台電腦沒有你的紀錄。先用「從檔案安裝」選一個你以前打包的檔，再回來換金鑰。")
        old = sign.recovery_secret(sign.recovery_root(str(recovery)))
        if sign.fingerprint(sign.public_of(old)) != me["recovery"]:
            raise store.StoreError("這不是這位作者現在的復原金鑰。如果換過金鑰，要用最近一次拿到的那一份。")
        if len(me["rotations"]) >= fmt.MAX_ROTATIONS:
            raise store.StoreError(f"最多只能換 {fmt.MAX_ROTATIONS} 次金鑰。")
        return self._new_key(me["name"], str(password), me["rotations"], (me["key"], old))

    def _new_key(self, name, password, rotations, replacing):
        secret, root = sign.new_secret(), sign.new_recovery()
        public = sign.public_of(secret)
        recovery = sign.fingerprint(sign.public_of(sign.recovery_secret(root)))
        if replacing:
            rotations = [*rotations, fmt.rotation(replacing[0], public, recovery, replacing[1])]
        me = {"name": name, "key": sign.fingerprint(public), "recovery": recovery, "rotations": rotations,
              "box": sign.lock(secret, password)}
        text = sign.recovery_text(root)
        self._pending = (me, text)
        return {"recovery": text}

    @safely
    def keep(self, typed):
        """抄好了才存：把最後兩組打一次。沒存之前，舊的金鑰照用。"""
        if not self._pending:
            raise store.StoreError("沒有等著存的金鑰。")
        me, text = self._pending
        if "".join(c for c in str(typed).upper() if c.isalnum()) != text[-9:].replace("-", ""):
            raise store.StoreError("跟復原金鑰的最後兩組不一樣。看著你抄下來的那一份再打一次。")
        book = store.Book(self._folder)
        book.data["me"] = me
        book.save()
        self._pending = self._plan = None
        return {"text": "存好了。這台電腦不會留著復原金鑰，請把抄下來的那一份收好。"}


def run(app):
    html = Path(__file__).with_name("page.html").read_text(encoding="utf-8")
    app.page(app.module.title, html, Api(app))
