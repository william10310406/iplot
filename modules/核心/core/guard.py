"""守門（D196）：從工作坊裝來的模組（有 .origin）在工作程序裡跑的時候，守 William 2026-12-03 留下的兩條硬底線：
不能動自己以外的東西、不能偷連外網。其他一概不管（守不守 AGENTS.md、程式好不好都不是理由）。

連外網是公開申報制：模組在 iplot.py 頂層寫 NET = {"主機": "送什麼"}（字面值，只用 ast 讀）。申報了才准連；
重點不是相信申報，是抓「表面一套、背地一套」：一直看它實際連了哪、送了什麼，環境裡放每次都換的誘餌，誘餌被送出去就是偷送。
另開程序、從 C 函式庫直接叫系統底層的危險函式會繞過這條絆線，所以也擋（擋的是繞路，不是規矩）；跑完再看一次絆線有沒有被拆過。

誰做的：這個程序是替外來模組開的，預設都算它的。不算它的只有兩種：核心自己的（核心的執行緒），
和它經過 app（角色）交給別的模組做的。直接 import 別人的檔、換檔名、開執行緒都洗不掉。
這是絆線不是牆：同一個程序裡，Python 看得到的才擋得到（C 寫的套件、asyncio 的 SSL 看不到），
刻意要拆它的模組也拆得掉（拆了跑完會被看到、留案例）；真的牆要等作業系統的沙盒。"""

import ast
import contextlib
import importlib.machinery
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import sys
import tempfile
import threading
import time
import urllib.parse
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .types import ErrorInfo, ModuleInfo

FORK = "_posixsubprocess"  # multiprocessing 的 spawn 直接叫它的 fork_exec 開程序，不發 Popen 事件：在 install 包住
SYMBOL = "ctypes.dlsym"  # 拿 C 函式庫裡的函式（拿的是 NATIVE 裡的才擋）
ROUTE = ("os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork", "os.forkpty", "os.startfile", "subprocess.Popen", "_winapi.CreateProcess")  # 繞過絆線的路
NATIVE = {"system", "popen", "execv", "execve", "execvp", "execl", "execlp", "fork", "vfork", "posix_spawn", "posix_spawnp",
          "connect", "sendto", "sendmsg", "socket", "open", "openat", "creat", "fopen", "unlink", "unlinkat", "rename", "renameat",
          "rmdir", "mkdir", "chmod", "fchmod", "chown", "truncate", "ftruncate", "symlink", "link", "dlopen", "remove", "syscall",
          "open64", "openat64", "creat64", "fopen64", "freopen", "freopen64", "copyfile", "fcopyfile", "clonefile", "renamex_np",
          "renameatx_np", "setxattr", "removexattr", "chflags", "lchown", "fchownat", "fchmodat", "mkdirat", "linkat", "symlinkat",
          "CreateProcessA", "CreateProcessW", "ShellExecuteA", "ShellExecuteW", "ShellExecuteExW", "WinExec", "CreateFileA",
          "CreateFileW", "DeleteFileA", "DeleteFileW", "MoveFileA", "MoveFileW", "MoveFileExW", "CopyFileW", "RemoveDirectoryW",
          "WSAConnect", "send", "write", "writev", "sendmmsg", "pwrite", "dlsym", "dlvsym", "dlmopen", "GetProcAddress",
          "LoadLibraryA", "LoadLibraryW", "LoadLibraryExA", "LoadLibraryExW", "execvpe", "fexecve", "clone", "clone3", "__libc_system",
          "sysctl", "sysctlbyname", "proc_pidinfo", "task_for_pid", "ptrace", "process_vm_readv"}  # 從 C 函式庫叫這些就繞過絆線（是黑名單：漏掉的靠考題庫一題一題補，D196）
CHANGE = ("os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.utime", "os.link", "os.symlink",
          "os.truncate", "shutil.rmtree", "os.chflags", "os.setxattr", "os.removexattr")  # 會動到檔案的（open 另外看模式）
RUNNABLE = {".command", ".sh", ".bash", ".zsh", ".tool", ".app", ".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".js", ".jse",
            ".wsf", ".msi", ".scr", ".lnk", ".url", ".webloc", ".desktop", ".jar", ".py", ".pyw", ".pyz", ".scpt",
            ".applescript", ".workflow", ".terminal", ".pkg"}  # 交給別的模組「打開」就等於執行的檔
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]+:\S", re.IGNORECASE)  # 網址（mailto:、ftp://…）；「提醒: 明天」不算
SUFFIX = {"github.io", "gitlab.io", "pages.dev", "workers.dev", "vercel.app", "netlify.app", "herokuapp.com", "appspot.com",
          "blogspot.com", "ngrok.io", "ngrok-free.app", "trycloudflare.com", "duckdns.org", "cloudfront.net",
          "azurewebsites.net", "s3.amazonaws.com", "web.app", "firebaseapp.com"}  # 誰都能開一個子網域的：申報它等於全部放行
LOOKUP = ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.connect", "socket.sendto", "socket.sendmsg")
FAKE = ("compile", "code.__new__")  # 做出掛別人檔名的程式碼
THREAD = ("_thread.start_new_thread", "_thread.start_joinable_thread")
DELEGATE = "iplot.call"  # core/app.py 交給別的模組（角色）之前發的事件
WINFILE = ("_winapi.CreateFile", "_winapi.CreateJunction")  # Windows 不經 open 開檔寫檔、做捷徑
NATIVE_LOAD = ("ctypes.dlopen", "sqlite3.enable_load_extension", "sqlite3.load_extension")  # 載入原生程式碼：自己帶來的、sqlite 擴充
WATCHED = set(CHANGE + LOOKUP + FAKE + THREAD + WINFILE + NATIVE_LOAD + ("open", SYMBOL, "sqlite3.connect", "socket.bind", DELEGATE))
READONLY, OPEN_EXISTING = 0x80000000 | 0x1 | 0x8 | 0x80 | 0x20000 | 0x100000, 3  # Windows CreateFile 只讀的權限位元、打開已經在的檔
ORIGIN, DIRECTORY = ".origin", getattr(os, "O_DIRECTORY", 0)  # 從工作坊裝來的記號；拿資料夾 fd 的旗標（Windows 沒有）
PLAIN = (str, bytes, int, float, type(None), os.PathLike, ModuleInfo, ErrorInfo)  # 交給角色可以交的值（契約，D185）
STALE, DAY, HEAD = "iplot-guard-", 86400, 8192  # 守門給的暫存資料夾的名字開頭；放了多久算舊的
SENDS = ((socket.socket, ("send", "sendall", "sendto") + (("sendmsg",) if hasattr(socket.socket, "sendmsg") else ())),
         (ssl.SSLSocket, ("send", "sendall", "write")))  # 送出資料的那幾個（看誘餌、看叫代理去連哪）
KEEP, SAY = 20, 3  # 一次執行最多記幾筆案例、說幾次（一直被擋一直吞掉，不能反過來灌爆磁碟與訊息區）
WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
ASKED = re.compile(rb"(?:CONNECT |[A-Z]+ https?://)(?:\[([^\]]+)\]|([^\s:/\]]+))[^\r\n]* HTTP/")  # 叫 HTTP 代理去連哪
SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|DSN|(^|_)AUTH($|_)|COOKIE|PRIVATE|_PAT$|^AWS_|^GH_|^GITHUB_", re.I)  # 不給工作程序的環境變數
INLINE = re.compile(r"://[^/\s@]*:[^/\s@]*@")  # 網址裡帶帳號密碼的值（DATABASE_URL、帶密碼的 proxy）


def secret(name: str, value: str) -> bool:
    """這個環境變數像是金鑰：名字看起來像，或值是帶帳密的網址。"""
    return bool(SECRET.search(name) or INLINE.search(value))


BAIT = "_IPLOT_VAULT_KEY"  # 誘餌放在環境變數：整包環境送出去的一定帶到它
RULES = ((LOOKUP, "lookup"), (FAKE, "fake"), (("sqlite3.connect",), "database"), (("open",), "opening"), (CHANGE, "change"),
         (("socket.bind",), "binding"), (WINFILE, "winfile"), (NATIVE_LOAD, "native"))
ATTACH, DENY = 24, 1  # sqlite 授權回呼：附加資料庫（ATTACH、VACUUM INTO 都走這裡）、拒絕
KERNEL = Path(__file__).resolve().parent.parent  # 核心這個模組（core/ 與 ui/）


def declared(file: Path) -> dict:
    """讀 iplot.py 頂層的 NET（只用 ast，不執行）；沒寫或不是字面值就是什麼都沒申報。"""
    try:
        tree = ast.parse(file.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) and node.value else []
        if [getattr(t, "id", None) for t in targets] == ["NET"]:  # NET: dict = {…} 也算
            try:
                net = ast.literal_eval(node.value)
            except (ValueError, TypeError, RecursionError, MemoryError):  # 不能當鍵的值、太深：當成沒申報，不讓工作程序掛掉
                return {}
            return {str(k).lower().strip("."): v for k, v in net.items() if narrow(str(k).lower())} if isinstance(net, dict) else {}
    return {}


def narrow(host: str) -> bool:
    """申報的主機要看得出是哪一台：不是頂級網域（com）、國家的公共後綴（co.uk、com.tw），也不是誰都能開子網域的（github.io）。"""
    parts = (host := host.strip(".")).split(".")  # 尾端一個點（github.io.）是同一個名字
    if len(parts) < 2 or host in SUFFIX:
        return False
    return not (len(parts) == 2 and len(parts[1]) == 2 and parts[0] in ("co", "com", "net", "org", "edu", "gov", "ac", "or", "ne", "idv", "go"))


def both(folder: Path) -> tuple[str, ...]:
    """照原樣與解開捷徑後的路徑都認（macOS 的 /var 是 /private/var）。"""
    return tuple({str(folder.absolute()) + os.sep, os.path.realpath(folder) + os.sep})


def fd_path(fd: int) -> str | None:
    """已經開著的檔案（fd）在哪裡；問不到就是 None（當成在外面）。"""
    for link in (f"/proc/self/fd/{fd}", f"/dev/fd/{fd}"):
        with contextlib.suppress(OSError):
            if (path := os.readlink(link)).startswith("/"):
                return path
    with contextlib.suppress(Exception):  # macOS
        import fcntl
        return fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0].decode()
    return None


def proxied(raw: bytes) -> str | None:
    """送出去的是不是叫代理去連別處（HTTP CONNECT、完整網址的請求、SOCKS5、SOCKS4）：是就回要連的主機。"""
    if raw[:1] == b"\x05" and len(raw) > 2 and raw[2 + raw[1]:5 + raw[1]] == b"\x05\x01\x00":
        raw = raw[2 + raw[1]:]  # SOCKS5 先送問候（05 n 方法…），連線要求接在後面
    if found := ASKED.match(raw[:2048]):
        return (found[1] or found[2]).decode("latin-1")
    if raw[:4] == b"\x05\x01\x00\x03" and len(raw) > 5:
        return raw[5:5 + raw[4]].decode("latin-1")
    if raw[:4] == b"\x05\x01\x00\x01" and len(raw) >= 8:
        return socket.inet_ntoa(raw[4:8])
    if raw[:4] == b"\x05\x01\x00\x04" and len(raw) >= 20:
        return socket.inet_ntop(socket.AF_INET6, raw[4:20])
    if raw[:3] == b"\x05\x01\x00" and len(raw) > 3:
        return "?"  # 看不懂的位址型別：當成沒申報
    if raw[:2] == b"\x04\x01" and len(raw) >= 9:
        name = (raw[8:].split(b"\x00") + [b""])[1] if raw[4:7] == b"\x00\x00\x00" else b""  # SOCKS4a：使用者名稱之後是主機名
        return name.decode("latin-1") or socket.inet_ntoa(raw[4:8])
    return None


def loopback(host: str) -> bool:
    """自己這台：只認真的位址（127.0.0.0/8、::1），不認「127. 開頭的網域」。"""
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def codes(values: Any) -> set:
    """一個模組裡真的有的程式碼：函式、類別的方法與 property，連同裡面巢狀的。"""
    todo = []
    for value in values:
        if isinstance(value, type):
            todo += [getattr(v, "__func__", v) for v in vars(value).values()]
            todo += [f for v in vars(value).values() if isinstance(v, property) for f in (v.fget, v.fset)]
        else:
            todo.append(value)
    return nested([f.__code__ for f in todo if hasattr(f, "__code__")])


def nested(stack: list) -> set:
    """這些程式碼與它們裡面巢狀的（函式裡的函式、lambda）。"""
    found = set()
    while stack:
        code = stack.pop()
        found.add(code)
        stack += [c for c in code.co_consts if hasattr(c, "co_code")]
    return found


def flat(values: Any, depth: int = 0) -> list:
    """交出去的值攤平：清單、字典裡的也算（太深的不看）。"""
    if isinstance(values, dict):
        values = list(values.values())
    if not isinstance(values, (list, tuple, set)) or depth > 8:
        return [values]
    return [x for v in values for x in flat(v, depth + 1)]


def through(filename: str | None) -> bool:
    """現在的堆疊上有沒有 filename 這個檔。"""
    frame = sys._getframe(1)
    while filename and frame is not None:
        if frame.f_code.co_filename == filename:
            return True
        frame = frame.f_back
    return False


PROC = os.path.isdir("/proc/self")  # 有 /proc（Linux）才看得到別的程序


def peeking(path: Any) -> bool:
    """讀別的程序（/proc/<別人>/…，主程序的環境裡有真的金鑰）。Path 物件也算。帶 dir_fd 的相對路徑看不到資料夾在哪，
    所以往下走的起點（/、/proc 的資料夾 fd）就不給，相對路徑裡有 proc 這一段、或「別人的 pid/environ」這種的也不給。"""
    if not PROC or not isinstance(path, (str, bytes, os.PathLike)):
        return False
    real = os.path.realpath(path := os.fsdecode(os.fspath(path)))
    if real in (os.sep, "/proc"):
        return True
    if found := re.match(r"/proc/(\d+)(?:/|$)", real):
        return int(found[1]) != os.getpid()
    parts, names = path.split("/"), ("environ", "cmdline", "mem", "maps", "auxv", "task")
    return not os.path.isabs(path) and ("proc" in parts or (parts[-1] in names and not os.path.isfile(real)) or any(
        p.isdigit() and int(p) != os.getpid() and q in names for p, q in zip(parts, parts[1:], strict=False)))


def changes(mode: Any, flags: Any) -> bool:
    return any(c in mode for c in "wax+") if isinstance(mode, str) else isinstance(flags, int) and bool(flags & WRITING)


def outsider(home: Path, folder: Path) -> bool:
    """從工作坊裝來的（自己或上層有 .origin）。先解開捷徑；不在 home 底下的（ROOTS 加的）一路往上找。"""
    chain, top = [(folder := folder.resolve()), *folder.parents], home.resolve()
    return any((f / ".origin").exists() for f in (chain[:chain.index(top)] if top in chain else chain))


def held(path: Path, take: bool = False) -> Any:
    """鎖 path（take：拿著不放，程序結束才放掉）；不拿的時候回別人是不是正拿著。沒有 fcntl（Windows）：開著的檔本來就刪不掉。"""
    try:
        import fcntl
        f = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600), "a")  # 不跟著捷徑走；take 的時候要一直開著
    except (ImportError, OSError):
        return None
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return True
    if take:
        return f
    f.close()
    return False


def stale(folder: Path, held: Callable = held) -> bool:
    """上次以前的暫存可以清了嗎：放了一天以上、那個程序也不在了；不知道它在不在（沒有 fcntl）就等一個禮拜。"""
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != getattr(os, "getuid", lambda: info.st_uid)():  # 只清自己的真資料夾，不跟別人放的捷徑走
        return False
    age, state = time.time() - info.st_mtime, held(folder / ".alive")
    return (age > DAY and state is False) or (age > 7 * DAY and state is None)


def spots(event: str, args: tuple) -> list[tuple[Any, Any]]:
    """一個改檔事件動到哪些路徑，各自相對哪個資料夾 fd（dir_fd，沒有是 None）。"""
    if event in ("os.rename", "os.link"):
        return [(args[0], args[2]), (args[1], args[3])]
    if event == "os.symlink":  # 相對的目標照連結所在的資料夾解讀，不是目前資料夾
        to, link = (os.fspath(a) if isinstance(a, os.PathLike) else a for a in args[:2])  # Path 物件也一樣
        relative = isinstance(to, (str, bytes)) and isinstance(link, (str, bytes)) and not os.path.isabs(to)
        target = os.path.join(os.path.dirname(os.fsdecode(link)), os.fsdecode(to)) if relative else to
        return [(target, args[2] if relative else None), (args[1], args[2])]
    return [(args[0], None if event in ("os.truncate", "os.chflags", "os.setxattr", "os.removexattr") else args[-1])]


def target(event: str, args: tuple) -> Any:
    """查名字、連線、送出的事件要去哪台主機（本機的 AF_UNIX 路徑、沒寫的是 None）。"""
    if event.startswith("socket.get"):
        return args[0]
    return args[1][0] if isinstance(args[1], tuple) and args[1] else None


class Guard:
    def __init__(self, home: Path, folder: Path, name: str, say: Callable[[str], Any]) -> None:
        self.name, self.say = name, say
        self.home, self.mine, self.kernel = both(home), both(folder), both(KERNEL)
        self.door = tuple(k + "core" + os.sep + "app.py" for k in self.kernel)  # 模組經過 app 交出去的才不算它的
        self.net, self.ips, self.chosen = declared(folder / "iplot.py"), set(), ()
        self.temp = both(Path(tempfile.mkdtemp(prefix=STALE)))  # 它自己的暫存位置（不碰別人的）；交出去的暫存檔要留著，下次開時清舊的
        self.bait = "ipl-" + secrets.token_hex(12)
        self.cases = home / ".local" / "guard" / "cases.jsonl"
        self.local = {socket.gethostname().lower(), "localhost", "::1", ""}  # 空的：沒寫主機的 bind、查名字
        self._busy = threading.local()
        self._seal: tuple = ()
        self._note, self._agrees = self.ledger()  # 正路給的（對話框選的、查到的位址）另記一本：chosen、ips 被偷偷加大就對不上
        self._codes: dict[str, set] = {}  # 每個核心模組真的有的程式碼
        self._count = 0  # 這次執行被擋幾次
        self._wrapped: list[tuple] = []  # 包上去的每一層：(物件, 名字, 原本的, 包好的)
        self._sent: Any = weakref.WeakKeyDictionary()  # 每個連線送過的（看拆開送的誘餌與代理要求）
        self._foreign: dict[str, bool] = {}  # 每個資料夾是不是別的工作坊模組的
        self._kinds: set[str] = set()  # 這次被擋過哪幾種：每一種的第一筆不受上限（不能先灌一堆無害的，把偷送藏在後面）
        self.asker: Any = None  # worker 給的：問主程序（選檔案、選資料夾）的那個物件
        self._threads: Any = weakref.WeakKeyDictionary()  # 每條執行緒算不算它的（記在守門這裡，不掛在它摸得到的執行緒上）

    def picked(self, name: str, result: Any) -> Any:
        """使用者在選檔案、選資料夾的對話框親手選的，可以寫（那是使用者叫它動的，不是它自己去動別人的）。"""
        if self._seal and self.seal() != self._seal:  # 問主程序的那條路被換過：回來的不是使用者選的
            self.caught("tamper", name)
        if name in ("choose_files", "choose_folder") and result and not self.who():  # 它自己摸到守門來叫的不算
            for path in result if isinstance(result, (list, tuple)) else [result]:
                self.chosen += both(Path(path))
                self._note("chosen", both(Path(path)))
        return result

    def install(self) -> None:
        """在工作程序裡、跑模組之前裝上（裝了就拿不掉，只跟著這個程序）。"""
        for name in [n for n, v in os.environ.items() if secret(n, v)]:  # 真的金鑰不留在它摸得到的地方：申報了主機也送不出去
            del os.environ[name]
        os.environ[BAIT], os.environ["TMPDIR"] = self.bait, self.temp[0].rstrip(os.sep)
        tempfile.tempdir = os.environ["TMPDIR"]
        sys.dont_write_bytecode = True  # 匯入別人的檔不寫 __pycache__
        self._alive = held(Path(self.temp[0], ".alive"), True)  # 這個程序還在：別的程序清舊暫存時跳過它
        for old in Path(self.temp[0]).parent.glob(STALE + "*"):  # 上次以前的暫存：放了一天以上、那個程序也不在了就清掉
            with contextlib.suppress(OSError):
                if stale(old):
                    shutil.rmtree(old, ignore_errors=True)
        getaddrinfo = socket.getaddrinfo

        def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:  # 查到的位址記著：之後直接連這些位址不算偷連
            found = getaddrinfo(host, *args, **kwargs)
            self.learned(host, [str(a[4][0]) for a in found])
            return found
        self.swap(socket, "getaddrinfo", resolve)
        start = threading.Thread.start

        def starting(thread: threading.Thread) -> Any:  # Python 3.10 開執行緒不發 audit 事件：開的時候記下是誰開的
            self._threads[thread] = self.who()
            return start(thread)
        self.swap(threading.Thread, "start", starting)
        self._threads[threading.main_thread()] = True  # 程序結束時（atexit）堆疊上只剩別人的檔：主執行緒還是它的
        guard = self
        with contextlib.suppress(ImportError):  # ATTACH、VACUUM INTO 也由 C 開檔：每個用 connect 開的資料庫交給授權回呼照同一條看
            import sqlite3
            connect = sqlite3.connect

            def opened(*args: Any, **kwargs: Any) -> Any:  # 授權回呼換不掉：它自己設的接在守門後面
                class Guarded(kwargs.pop("factory", sqlite3.Connection)):  # type: ignore[misc]
                    def set_authorizer(db, callback: Any) -> Any:
                        return super().set_authorizer(guard.attach if callback is None else lambda *a: guard.attach(*a) or callback(*a))
                db = connect(*args, factory=Guarded, **kwargs)
                db.set_authorizer(None)
                return db
            self.swap(sqlite3, "connect", opened)
            self.swap(sqlite3.dbapi2, "connect", opened)
        for cls, names in SENDS:
            for n in names:
                self.swap(cls, n, self.watch(getattr(cls, n)))
        for n, at in (("wrap_socket", 4), ("wrap_bio", 3)):  # TLS 說要連哪台（server_hostname，不含 ctx 的第幾個位置參數）：共用 IP 的 CDN 上換主機名
            self.swap(ssl.SSLContext, n, self.naming(getattr(ssl.SSLContext, n), at))
        create = importlib.machinery.ExtensionFileLoader.create_module

        def creating(loader: Any, spec: Any) -> Any:  # 自己帶來的擴充模組一載入就跑原生程式碼
            if self.brought(spec.origin) and self.who():
                self.caught("route", f"import {os.path.basename(spec.origin)}")
            return create(loader, spec)
        self.swap(importlib.machinery.ExtensionFileLoader, "create_module", creating)
        sendfile = socket.socket.sendfile

        def sending_file(sock: Any, *args: Any, **kwargs: Any) -> Any:  # 不經 send 直接交給系統送檔：改走看得到的 send
            return sock._sendfile_use_send(*args, **kwargs) if self.who() else sendfile(sock, *args, **kwargs)
        self.swap(socket.socket, "sendfile", sending_file)
        opener = os.open

        def opening_at(path: Any, flags: int, *args: Any, dir_fd: Any = None, **kwargs: Any) -> Any:  # open 事件不帶 dir_fd：在這裡照它真正指的位置看
            if dir_fd is not None and not getattr(self._busy, "on", False) and self.who() and (changes(None, flags) or flags & DIRECTORY):
                self.outside(path, dir_fd)
            return opener(path, flags, *args, dir_fd=dir_fd, **kwargs)
        for place in (os, sys.modules.get("posix")):
            if place is not None:
                self.swap(place, "open", opening_at)
        if fork := sys.modules.get(FORK):  # 工作程序開頭（worker.py）就載入了；Windows 沒有
            fork_exec = fork.fork_exec

            def forking(*args: Any, **kwargs: Any) -> Any:
                if self.who():
                    self.caught("route", FORK)
                return fork_exec(*args, **kwargs)
            self.swap(fork, "fork_exec", forking)
        sys.addaudithook(self.hook)
        self._seal = self.seal()

    def swap(self, owner: Any, name: str, new: Any) -> None:
        """包上一層絆線，同時登記在 _wrapped：seal 照這張表比，不用另外手寫一份。"""
        self._wrapped.append((owner, name, getattr(owner, name), new))
        setattr(owner, name, new)

    def seal(self) -> tuple:
        """絆線現在的樣子：跑完再比一次，被換掉、被改過就是有人拆過。"""
        return (tuple(getattr(o, n, None) is new for o, n, _, new in self._wrapped), len(self._wrapped), tuple(vars(Guard).values()), tuple(sorted(vars(self))), self.mine, self.home, self.kernel,
                self.door, tuple(sorted(self.net)), self.temp, self.bait, os.environ.get(BAIT), tuple(sorted(self.local)),
                self._agrees("chosen", self.chosen) and self._agrees("ips", self.ips), self._note, self._agrees, self.asking())

    def asking(self) -> tuple:
        """問主程序的那條路（worker 的 Remote 與它的 pipe）：類別上的函式、實例上掛的東西都不能被換。"""
        asker, pipe = self.asker, getattr(self.asker, "pipe", None)
        return (id(asker), tuple(vars(type(asker)).values()), tuple(map(id, vars(asker).values())) if hasattr(asker, "__dict__") else (),
                id(pipe), tuple(vars(type(pipe)).values()), tuple(map(id, vars(pipe).values())) if hasattr(pipe, "__dict__") else ())

    @staticmethod
    def ledger() -> tuple[Callable, Callable]:
        """另一本帳，只放在這兩個函式裡面：note 記下正路給的，agrees 看現在的有沒有超出記下的。"""
        kept: dict[str, set] = {}

        def note(name: str, values: Any) -> None:
            kept.setdefault(name, set()).update(values)

        def agrees(name: str, now: Any) -> bool:
            return set(now) <= kept.get(name, set())
        return note, agrees

    def check(self) -> None:
        """跑完之後（worker 叫）：絆線被拆過就留一筆案例、說一句（這時不再擋什麼，案例會讓它被下架）。"""
        if self._count > KEEP:
            self.record("more", f"{self._count} > {KEEP}", force=True)  # 一共被擋幾次、只記了前幾次
        if self._seal and self.seal() != self._seal:  # 先被擋很多次再拆：拆過這件事不受次數上限
            self._count = 0
            with contextlib.suppress(PermissionError):
                self.caught("tamper", "")
        self.say = lambda message: None  # 跑完了主程序不再聽：之後（atexit）被擋只記不說，不然工作程序等回答卡著不結束

    def owner(self, path: str) -> str:
        if path.startswith(self.mine):
            return "mine"
        if path.startswith(self.kernel):
            return "kernel"
        return "other" if path.startswith(self.home) else ""

    def foreign(self, path: str) -> bool:
        """這個檔是不是在別的從工作坊裝來的模組裡（跟工作程序決定要不要守用同一個 outsider）。"""
        if (folder := os.path.dirname(path)) not in self._foreign:
            self._foreign[folder] = outsider(Path(self.home[0]), Path(folder))
        return self._foreign[folder]

    def who(self, frame: Any = None) -> bool:
        """這一刻是不是這個模組在做。由內往外看：碰到它自己的檔之前，最外一層核心是 app.py（它經過 app 交出去）就不算它的；
        直接叫核心、別的模組的函式還是算它的。完全沒有它的檔：核心的執行緒不算，它開的執行緒、它造的程式碼算。"""
        frame, entry, other = frame or sys._getframe(1), None, False
        while frame is not None:
            path = frame.f_code.co_filename
            kind = "" if path == __file__ else self.owner(path)
            if kind == "other" and self.foreign(path):  # 別的工作坊模組替它做：一樣守（不給同一包的兄弟洗白）
                kind = "mine"
            if kind == "mine":
                return entry is None or not entry.startswith(self.door)
            if kind == "kernel":  # 核心的檔名、globals 都借得到：程式碼本身得是那個已經載入的核心模組裡的
                entry = path if self.genuine(frame) else ""
            other |= kind == "other"
            frame = frame.f_back
        if entry is not None:
            return entry == ""
        return self._threads.get(threading.current_thread(), not other)

    def genuine(self, frame: Any) -> bool:
        module = sys.modules.get(frame.f_globals.get("__name__", ""))
        if getattr(module, "__dict__", None) is not frame.f_globals:
            return False
        if frame.f_code not in self._codes.get(module.__name__, ()):
            self._codes[module.__name__] = codes(vars(module).values())  # 第一次看到、或之後才載入的函式
        return frame.f_code in self._codes[module.__name__] and self.authentic(module) and frame.f_code.co_filename == module.__file__

    def authentic(self, module: Any) -> bool:
        """這個核心模組真的是從磁碟上的核心檔載入的：標準的檔案 loader、沒被改過（自己寫 loader、marshal 做的對不上）。"""
        spec = getattr(module, "__spec__", None)
        loader = getattr(spec, "loader", None)
        return (type(loader) is importlib.machinery.SourceFileLoader and set(vars(loader)) <= {"name", "path"}
                and os.path.realpath(loader.path) == os.path.realpath(getattr(spec, "origin", "") or "") and getattr(module, "__file__", None) == loader.path)

    def hook(self, event: str, args: tuple) -> None:
        if getattr(self._busy, "on", False) or not (event in WATCHED or event.startswith(ROUTE)):
            return
        if event == "open" and args[1] is not None and not changes(args[1], args[2]) and not peeking(args[0]):
            return  # 只讀的檔（import 也是）：不必走一遍堆疊
        self._busy.on = True
        try:
            if event in THREAD:
                self.thread(event, args)
            elif event == DELEGATE:
                self.delegate(args)
            elif self.who():
                self.judge(event, args)
        finally:
            self._busy.on = False

    def judge(self, event: str, args: tuple) -> None:
        """這個模組自己做的一件事：繞路、連線、偽裝檔名、開執行緒、改檔，各照底線看一次。"""
        if event == "open" and peeking(args[0]):
            self.caught("outside", os.fsdecode(os.fspath(args[0])))
        if event.startswith(ROUTE) or (event == SYMBOL and args[1] in NATIVE):
            browser = through(getattr(sys.modules.get("webbrowser"), "__file__", None))  # 標準庫開網頁：擋，但不是它可疑
            self.caught("browser" if browser else "route", event if event.startswith(ROUTE) else f"{event} {args[1]}")
        for events, rule in RULES:
            if event in events:
                getattr(self, rule)(event, args)

    def lookup(self, event: str, args: tuple) -> None:
        if isinstance(host := target(event, args), (str, bytes)):
            self.reach(host)
        elif event in ("socket.connect", "socket.sendto", "socket.sendmsg") and args[1] is not None and not isinstance(args[1], tuple):
            # 本機的 AF_UNIX（docker、ssh-agent、X11、D-Bus）：叫別的程式替它動外面，只准連自己的；抽象名字（\0 開頭）沒有檔，一律不准。
            # 位址可以是任何 bytes-like（bytearray、memoryview）：先換成 bytes 再看，換不了就當外面
            try:
                where = os.fsencode(args[1]) if isinstance(args[1], (str, os.PathLike)) else bytes(args[1])
            except (TypeError, ValueError):
                where = b"\0"
            if not where:
                return
            if where[:1] == b"\0":
                self.caught("outside", repr(where))
            else:
                self.outside(where, None)

    def fake(self, event: str, args: tuple) -> None:
        self.disguise(args[1] if event == "compile" else getattr(args[0], "co_filename", args[1]))

    def change(self, event: str, args: tuple) -> None:
        for path, at in spots(event, args):
            self.outside(path, at, touch=True)

    def binding(self, event: str, args: tuple) -> None:
        """開伺服器讓別人連進來拿東西，也是往外送：只准綁自己這台；本機的 AF_UNIX 是建一個檔，照改檔看。"""
        where = args[1]
        if isinstance(where, tuple) and where and not (loopback(str(where[0])) or str(where[0]).lower() == "localhost"):
            self.caught("undeclared", f"bind {where[0] or '0.0.0.0'}")
        elif isinstance(where, (str, bytes)) and where[:1] not in ("", "\0", b"\0"):
            self.outside(where, None)

    def native(self, event: str, args: tuple) -> None:
        """sqlite 打開載入擴充：擋。載入的 C 程式庫在它寫得到的地方（自己資料夾、暫存、選的地方）：是它自己帶來的，擋。"""
        if event == NATIVE_LOAD[2] or (event == NATIVE_LOAD[1] and args[1]):  # 關掉載入擴充可以
            self.caught("route", event)
        if event == NATIVE_LOAD[0] and self.brought(args[0]):
            self.caught("route", f"{event} {os.path.basename(os.fsdecode(args[0]))}")

    def brought(self, path: Any) -> bool:
        if not isinstance(path, (str, bytes)):
            return False
        name = os.fsdecode(path)
        if not os.path.dirname(name):  # 只有名字（libc.so.6、kernel32）：系統照自己的路徑找；只有目前資料夾真的有這個檔才可能是它帶來的
            name = next((n for n in (name, name + ".dll") if os.path.isfile(n)), "")
        return bool(name) and (os.path.realpath(name) + os.sep).startswith(self.mine + self.temp + self.chosen)

    def learned(self, host: Any, found: list) -> bool:
        """查到的位址記著（之後直接連這些位址不算偷連）：只記它自己查的、申報過的主機。"""
        name = (host.decode() if isinstance(host, bytes) else str(host)).lower().rstrip(".")
        if not (self.who() and any(name == h or name.endswith("." + h) for h in self.net)):
            return False
        self.ips.update(found)
        self._note("ips", self.ips)
        return True

    def naming(self, wrap: Callable, at: int) -> Callable:
        def wrapping(ctx: Any, *args: Any, **kwargs: Any) -> Any:
            host = kwargs.get("server_hostname", args[at] if len(args) > at else None)
            if host and not getattr(self._busy, "on", False) and self.who():
                self.reach(host)
            return wrap(ctx, *args, **kwargs)
        return wrapping

    def winfile(self, event: str, args: tuple) -> None:
        if event.endswith("Junction") or args[1] & ~READONLY or args[3] != OPEN_EXISTING:  # 只放行純讀取、打開已經在的檔
            self.outside(args[-1] if event.endswith("Junction") else args[0], None)

    def thread(self, event: str, args: tuple) -> None:
        """它開的執行緒裡做的事都算它的（跑的是別人的函式、exec 出來的也一樣）；核心、提供角色的模組開的（pywebview 這類）算開的人的。
        不經過 threading 直接開的是繞路。"""
        starter, mine = getattr(args[0], "__self__", None), self.who()
        if mine and not isinstance(starter, threading.Thread):
            self.caught("route", event)
        if isinstance(starter, threading.Thread):
            self._threads[starter] = mine

    def delegate(self, args: tuple) -> None:
        """它經過 app 交給別的模組做事：那個模組做的算那個模組的，但它交出去的網址照樣要申報（叫別人替它連），交出去的外面路徑記一筆。"""
        frame = sys._getframe(1)
        while frame is not None and not frame.f_code.co_filename.startswith(self.door):
            frame = frame.f_back
        if frame is None or frame.f_back is None or not self.who(frame.f_back):  # 跟 who 同一套：exec 包一層也是它交的
            return
        for value in flat(args[1]):
            if not isinstance(value, PLAIN):  # 契約：只交可以複製的值；交一個函式（partial(rmtree, …)）就是借提供者的手做事
                self.caught("handover", f"{args[0]} {type(value).__name__}")
            text = os.fsdecode(value) if isinstance(value, (str, bytes, os.PathLike)) else ""
            if text.lower().startswith(("http://", "https://")):  # 沒有主機名（https:///x）瀏覽器會自己補成主機：當成沒申報
                authority = re.split(r"[/?#]", text.split("//", 1)[1], maxsplit=1)[0]
                if set(authority) & {"\\", "@"} or any(c.isspace() or ord(c) < 32 for c in authority):  # 瀏覽器跟 urllib 讀出來的主機不一樣
                    self.caught("undeclared", text.split("//")[0] + "//?")
                self.reach(urllib.parse.urlsplit(text).hostname or text[:12])
            elif SCHEME.match(text) and not os.path.exists(text):  # 別的網址（mailto:、ftp://、file:）看不出送到哪：不准
                self.caught("undeclared", text.split(":")[0] + ":")  # 只記哪一種網址：後面可能就是它想偷送的
            elif 0 < len(text) < 1024 and not set(text) & {"\n", "\0"} and set(text) & {"/", os.sep, "~", "."}:  # 像路徑的（相對、~ 開頭的也算）
                where = os.path.join(self.mine[0], os.path.expanduser(text))  # 相對的照它自己的資料夾算（app 也是這樣補成絕對路徑）
                if self.runnable(where):  # 交給別人打開就等於在守門外執行
                    self.caught("handover", f"{args[0]} {text}")
                self.outside(where, None)  # 交出去的外面路徑：使用者親手選的才可以（看不出別人拿它做什麼：搬走、刪掉都有可能）

    @staticmethod
    def runnable(path: str) -> bool:
        try:
            mode = os.stat(path).st_mode
        except (OSError, ValueError):  # 不在、名字太長：不是檔
            return False
        if os.path.splitext(path)[1].lower() in RUNNABLE:
            return True
        return stat.S_ISREG(mode) and bool(mode & 0o111)  # 可執行位元（Windows 只有 .exe 這類才有，上面的副檔名已經算了）

    def disguise(self, filename: Any) -> None:
        """自己親手把程式碼掛上 iPLoT 裡別人的檔名：想讓絆線以為不是它做的（匯入別人的檔是 importlib 在編譯，那時不是它）。"""
        if not (isinstance(filename, str) and filename.startswith(self.home + self.kernel) and not filename.startswith(self.mine)):
            return
        frame = sys._getframe(1)  # 從守門自己外面那一層開始；中間墊 eval、codeop 也一路往外找
        while frame is not None and frame.f_code.co_filename == __file__:
            frame = frame.f_back
        while frame is not None and not frame.f_code.co_filename.startswith("<frozen importlib"):
            kind = self.owner(frame.f_code.co_filename)
            if kind == "mine":
                self.caught("disguise", filename)
            if kind:
                return
            frame = frame.f_back

    def opening(self, event: str, args: tuple) -> None:
        path, mode, flags = args[:3]
        if isinstance(path, int):
            return  # 把已經開著的 fd 包成檔案：開那個 fd 的時候看過了
        if changes(mode, flags):
            self.outside(path, None, touch=True)
        elif mode is None and os.path.isdir(path):  # os.open 一個資料夾拿 fd：之後用 dir_fd 改檔，路徑看不出來
            self.outside(path, None)

    def database(self, event: str, args: tuple) -> None:
        """sqlite 由 C 開檔，open 看不到：照它要開的路徑看。網址寫法（file:）只有 mode 剛好是 ro 或 memory 才算唯讀。"""
        name = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else ""
        if name.startswith("file:"):
            parts = urllib.parse.urlsplit(name)
            if urllib.parse.parse_qs(parts.query).get("mode") in (["ro"], ["memory"]):
                return
            name = urllib.parse.unquote(parts.path)
        if name not in ("", ":memory:"):
            self.outside(name, None)

    def attach(self, action: int, path: Any, *rest: Any) -> int:
        if action != ATTACH or path in ("", ":memory:"):
            return 0
        if path is None:  # ATTACH ? 綁參數：回呼看不到檔名，不知道寫到哪
            return DENY
        try:
            self.outside(path, None)
        except PermissionError:
            return DENY
        return 0

    def outside(self, path: Any, at: Any, touch: bool = False) -> None:
        """path（相對 at 這個資料夾 fd）在它自己的資料夾、它的暫存、使用者選的地方以外，就是動到別人的。
        touch：真的要改它。自己資料夾本身、.origin（從哪裡裝來的，刪了就不受守門）、iplot.py（NET 申報寫在裡面）也不准改。"""
        if isinstance(path, int):
            where = fd_path(path)
        elif not isinstance(path, (str, bytes, os.PathLike)):
            return
        elif isinstance(at, int) and at >= 0 and not os.path.isabs(path):  # 沒給 dir_fd 的事件傳 -1：照目前資料夾算
            where = (base := fd_path(at)) and os.path.join(base, os.fsdecode(path))
        else:
            where = os.fsdecode(path)
        if where is None or not (os.path.realpath(where) + os.sep).startswith(self.mine + self.temp + self.chosen):
            self.caught("outside", str(where or path))
        planted = os.path.basename(os.path.normpath(where)).lower() in ("iplot.py", ORIGIN) and (os.path.realpath(where) + os.sep).startswith(self.mine)
        if touch and (planted or any(self.same(where, os.path.join(self.mine[0], name)) for name in ("", ORIGIN, "iplot.py"))):
            self.caught("own", str(where))  # 底下任何一層的 iplot.py、.origin 也不行：子模組照自己的 NET 申報

    @staticmethod
    def same(a: str, b: str) -> bool:
        """同一個檔或資料夾（大小寫不分的磁碟、硬連結、捷徑都認得出來）。"""
        try:
            return os.path.samefile(a, b)
        except (OSError, ValueError):
            return os.path.realpath(a) == os.path.realpath(b)

    def reach(self, host: Any) -> None:
        """連 host：自己這台一律可以；申報過的主機與它的子網域、它解析出來的位址可以；其他是偷連。"""
        host = (host.decode() if isinstance(host, bytes) else str(host)).lower().strip("[]").rstrip(".")
        if host in self.local or loopback(host) or host in self.ips:
            return
        if not any(host == h or host.endswith("." + h) for h in self.net):
            self.caught("undeclared", host)

    def watch(self, send: Callable) -> Callable:
        """包住送出資料的那一層：誘餌出現在送出去的東西裡就是偷送；叫本機的代理去連哪也照申報看。"""
        guard = self

        def sending(sock: Any, data: Any, *args: Any) -> Any:
            data = list(data) if send.__name__ == "sendmsg" else data  # sendmsg 可以給產生器：先接住，不然看過就送不出去
            if not getattr(guard._busy, "on", False) and guard.who():
                raw = bytes(data) if send.__name__ != "sendmsg" else b"".join(map(bytes, data))
                head, tail = b"", b""
                with contextlib.suppress(TypeError):  # 同一個連線送過的：開頭幾 KB 與最後一小段（拆成好幾次送也接得起來）
                    head, tail = guard._sent.get(sock, (head, tail))
                    guard._sent[sock] = (head + raw)[:HEAD], (tail + raw)[-len(guard.bait):]
                if guard.bait.encode() in tail + raw:
                    guard.caught("bait", f"{type(sock).__name__}.{send.__name__}")
                for asked in {proxied(raw), proxied((head + raw)[:HEAD])} - {None}:
                    guard.reach(asked)  # 本機的代理伺服器（Clash、公司的 proxy）不是出口
            return send(sock, data, *args)
        return sending

    def record(self, kind: str, detail: str, force: bool = False) -> bool:
        """留一筆案例（之後是守門模型的教材），一次執行最多 KEEP 筆；回原本是不是在絆線裡面。"""
        on, self._busy.on = getattr(self._busy, "on", False), True  # 寫案例檔不要又被自己的絆線攔
        if not force and self._count > KEEP:
            self._busy.on = on
            return on
        case = {"t": time.time(), "module": self.name, "kind": kind, "detail": detail, "net": sorted(self.net)}
        with contextlib.suppress(OSError):  # 記不下來也要擋：底線比紀錄重要
            self.cases.parent.mkdir(parents=True, exist_ok=True)
            with open(self.cases, "a", encoding="utf-8") as f:
                f.write(json.dumps(case, ensure_ascii=False) + "\n")
        self._busy.on = on
        return on

    def caught(self, kind: str, detail: str) -> None:
        """抓到了：留一筆案例（之後是守門模型的教材）、訊息區說一句、這個動作不准做。"""
        from .text import T
        self._count, first = self._count + 1, kind not in self._kinds
        self._kinds.add(kind)
        on = self.record(kind, detail, force=first)
        self._busy.on = True
        message = T["guard_" + kind].format(title=self.name, detail=detail) + ("" if kind in ("browser", "handover") else T["guard_next"])
        with contextlib.suppress(Exception):  # 主程序不在了：照樣擋
            if self._count <= SAY or first:
                self.say(message)
        self._busy.on = on
        raise PermissionError(message)
