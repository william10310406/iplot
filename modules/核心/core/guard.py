"""守門（D196）：從工作坊裝來的模組（有 .origin）在工作程序裡跑的時候，守 William 2026-12-03 留下的兩條硬底線：
不能動自己以外的東西、不能偷連外網。其他一概不管（守不守 AGENTS.md、程式好不好都不是理由）。

連外網是公開申報制：模組在 iplot.py 頂層寫 NET = {"主機": "送什麼"}（字面值，只用 ast 讀）。申報了才准連；
重點不是相信申報，是抓「表面一套、背地一套」：一直看它實際連了哪、送了什麼，環境裡放每次都換的誘餌，誘餌被送出去就是偷送。
另開程序、直接叫系統底層會繞過這條絆線，所以也擋（擋的是繞路，不是規矩）。

誰做的：從最裡面往外找第一個 iPLoT 自己的檔（核心、別的模組）或這個模組的檔；是這個模組的才算它做的，
它叫別的模組（角色）做的事由那個模組負責。這是絆線不是牆：Python 看得到的才擋得到（C 寫的套件、asyncio 的 SSL 看不到）。"""

import ast
import contextlib
import json
import os
import re
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROUTE = ("os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork", "subprocess.Popen", "ctypes.")  # 繞過絆線的路
CHANGE = ("os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.utime", "os.link", "os.symlink",
          "os.truncate", "shutil.rmtree")  # 會動到檔案的（open 另外看模式）
WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
ASKED = re.compile(rb"(?:CONNECT |[A-Z]+ https?://)(?:\[([^\]]+)\]|([^\s:/\]]+))[^\r\n]* HTTP/")  # 叫 HTTP 代理去連哪
BAIT = "_IPLOT_VAULT_KEY"  # 誘餌放在環境變數：整包環境送出去的一定帶到它


def declared(file: Path) -> dict:
    """讀 iplot.py 頂層的 NET（只用 ast，不執行）；沒寫或不是字面值就是什麼都沒申報。"""
    try:
        tree = ast.parse(file.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, ValueError):
        return {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["NET"]:
            try:
                net = ast.literal_eval(node.value)
            except ValueError:
                return {}
            return {str(k).lower(): v for k, v in net.items()} if isinstance(net, dict) else {}
    return {}


class Guard:
    def __init__(self, home: Path, folder: Path, name: str, say: Callable[[str], Any]) -> None:
        self.name, self.say = name, say
        self.home, self.mine = self.both(home), self.both(folder)  # 照原樣與解開捷徑後的路徑都認（macOS 的 /var 是 /private/var）
        self.net, self.ips, self.chosen = declared(folder / "iplot.py"), set(), ()
        self.temp = self.both(Path(tempfile.mkdtemp(prefix="iplot-guard-")))  # 它自己的暫存位置（不碰別人的）
        self.bait = "ipl-" + secrets.token_hex(12)
        self.cases = home / ".local" / "guard" / "cases.jsonl"
        self._busy = threading.local()

    def picked(self, name: str, result: Any) -> Any:
        """使用者在選檔案、選資料夾的對話框親手選的，可以寫（那是使用者叫它動的，不是它自己去動別人的）。"""
        if name in ("choose_files", "choose_folder") and result:
            for path in result if isinstance(result, (list, tuple)) else [result]:
                self.chosen += self.both(Path(path))
        return result

    def install(self) -> None:
        """在工作程序裡、跑模組之前裝上（裝了就拿不掉，只跟著這個程序）。"""
        os.environ[BAIT], os.environ["TMPDIR"] = self.bait, self.temp[0].rstrip(os.sep)
        tempfile.tempdir = os.environ["TMPDIR"]
        sys.dont_write_bytecode = True  # 匯入別人的檔不寫 __pycache__
        getaddrinfo = socket.getaddrinfo

        def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
            self.reach(host)
            found = getaddrinfo(host, *args, **kwargs)
            self.ips.update(str(a[4][0]) for a in found)
            return found
        socket.getaddrinfo = resolve
        for cls, names in ((socket.socket, ("send", "sendall", "sendto")), (ssl.SSLSocket, ("send", "sendall", "write"))):
            for n in names:
                setattr(cls, n, self.watch(getattr(cls, n)))
        sys.addaudithook(self.hook)

    @staticmethod
    def both(folder: Path) -> tuple[str, ...]:
        return tuple({str(folder.absolute()) + os.sep, os.path.realpath(folder) + os.sep})

    def who(self) -> bool:
        """這一刻是不是這個模組自己的程式在做：略過守門自己，最裡面的 iPLoT 檔是它的才算（別的模組、核心做的不算它的）。"""
        frame = sys._getframe(1)
        while frame is not None:
            path = frame.f_code.co_filename
            if path != __file__ and path.startswith(self.mine):
                return True
            if path != __file__ and path.startswith(self.home):
                return False
            frame = frame.f_back
        return False

    def hook(self, event: str, args: tuple) -> None:
        if getattr(self._busy, "on", False) or not (event.startswith(ROUTE) or event in CHANGE or event in ("open", "socket.connect", "compile")):
            return
        self._busy.on = True
        try:
            if self.who():
                self.judge(event, args)
        finally:
            self._busy.on = False

    def judge(self, event: str, args: tuple) -> None:
        """這個模組自己做的一件事：繞路、連線、偽裝檔名、改檔，各照底線看一次。"""
        paths = [a for a in args[:2] if isinstance(a, (str, bytes, os.PathLike))]
        if event.startswith(ROUTE):
            self.caught("route", event)
        elif event == "socket.connect" and isinstance(args[1], tuple):
            self.reach(args[1][0])
        elif event == "compile" and isinstance(args[1], str) and args[1].startswith(self.home) and not args[1].startswith(self.mine) \
                and sys._getframe(2).f_code.co_filename.startswith(self.mine):  # 匯入別人的檔是 importlib 在編譯，不算
            self.caught("disguise", args[1])  # 自己親手把程式碼掛上別人的檔名：想讓絆線以為不是它做的
        elif (event == "open" and paths[:1] == [args[0]] and self.changes(args[1], args[2])) or event in CHANGE:
            for path in paths[:1] if event == "open" else paths:
                self.outside(path)

    @staticmethod
    def changes(mode: Any, flags: Any) -> bool:
        return any(c in mode for c in "wax+") if isinstance(mode, str) else isinstance(flags, int) and bool(flags & WRITING)

    def outside(self, path: Any) -> None:
        full = os.path.realpath(os.fsdecode(path)) + os.sep  # 解開捷徑：在自己資料夾放一個指到外面的捷徑也寫不出去
        if not full.startswith(self.mine + self.temp + self.chosen):
            self.caught("outside", os.fsdecode(path))

    def reach(self, host: Any) -> None:
        """連 host：自己這台（loopback）一律可以；申報過的主機與它的子網域、它解析出來的位址可以；其他是偷連。"""
        host = (host.decode() if isinstance(host, bytes) else str(host)).lower().strip("[]")
        if host in ("localhost", "::1") or host.startswith("127.") or host in self.ips or not host:
            return
        if any(host == h or host.endswith("." + h) for h in self.net) or not self.who():
            return
        self.caught("undeclared", host)

    def watch(self, send: Callable) -> Callable:
        """包住送出資料的那一層：誘餌出現在送出去的東西裡就是偷送；量照主機記著（灰色地帶之後用）。"""
        guard = self

        def sending(sock: Any, data: Any, *args: Any) -> Any:
            raw = bytes(data)
            if guard.bait.encode() in raw:
                guard.caught("bait", f"{type(sock).__name__}.{send.__name__}")
            if (host := guard.proxied(raw)) is not None:
                guard.reach(host)  # 本機的代理伺服器（Clash、公司的 proxy）不是出口：看它叫代理去連哪
            return send(sock, data, *args)
        return sending

    @staticmethod
    def proxied(raw: bytes) -> str | None:
        """送出去的是不是叫代理去連別處（HTTP CONNECT、完整網址的請求、SOCKS5、SOCKS4）：是就回要連的主機。"""
        if found := ASKED.match(raw[:2048]):
            return (found[1] or found[2]).decode("latin-1")
        if raw[:4] == b"\x05\x01\x00\x03" and len(raw) > 5:
            return raw[5:5 + raw[4]].decode("latin-1")
        if raw[:4] == b"\x05\x01\x00\x01" and len(raw) >= 8:
            return socket.inet_ntoa(raw[4:8])
        if raw[:2] == b"\x04\x01" and len(raw) >= 9:
            name = raw[9:].split(b"\x00")[0] if raw[4:7] == b"\x00\x00\x00" else b""  # SOCKS4a 把主機名放在後面
            return name.decode("latin-1") or socket.inet_ntoa(raw[4:8])
        return None

    def caught(self, kind: str, detail: str) -> None:
        """抓到了：留一筆案例（之後是守門模型的教材）、訊息區說一句、這個動作不准做。"""
        from .text import T
        self._busy.on = True  # 下面寫案例檔不要又被自己的絆線攔
        case = {"t": time.time(), "module": self.name, "kind": kind, "detail": detail, "net": sorted(self.net)}
        with contextlib.suppress(OSError):  # 記不下來也要擋：底線比紀錄重要
            self.cases.parent.mkdir(parents=True, exist_ok=True)
            with open(self.cases, "a", encoding="utf-8") as f:
                f.write(json.dumps(case, ensure_ascii=False) + "\n")
        message = T["guard_" + kind].format(title=self.name, detail=detail)
        with contextlib.suppress(Exception):  # 主程序不在了：照樣擋
            self.say(message)
        self._busy.on = False
        raise PermissionError(message)
