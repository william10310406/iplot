"""Lean 實數遊戲：只用 Lean，從自然數一路蓋到實數，再證不等式與極限。遊戲在網路上，不用安裝。"""
import http.client
import os
import socket
import ssl
import urllib.error
import urllib.request
import webbrowser

ICON = "📐"
NEEDS = ("os.open",)  # 有作業系統模組就交給它開網頁（從工作坊裝來的不能自己另開程序，D196）；沒有就用標準庫的 webbrowser
NET = {"adam.math.hhu.de": "只問 reals-game 這個遊戲還在不在、打開遊戲與匯入頁；不送任何你的資料"}
GAME_URL = "https://adam.math.hhu.de/#/g/william10310406/reals-game"
CHECK_URL = "https://adam.math.hhu.de/api/data/william10310406/reals-game/game"  # 伺服器上有沒有這個遊戲
IMPORT_URL = "https://adam.math.hhu.de/import"  # 伺服器把遊戲清掉時，在這裡重新匯入
TIMEOUT = 8
NETWORK = (OSError, http.client.HTTPException)  # 連不上、逾時、憑證不對、連到一半斷掉、伺服器沒回話
BROWSER_FAILS = (webbrowser.Error, OSError, ValueError)

INTRO = ("Lean 實數遊戲：只用 Lean，從自然數一路蓋到整數、有理數、實數，再證不等式與極限；遊戲內容是英文。"
         "需要網路，不用安裝任何東西：遊戲跑在 adam.math.hhu.de 的公開伺服器上，用瀏覽器玩。"
         "進度存在你用的那個瀏覽器裡，換瀏覽器或清掉網站資料就不見。")
OFFLINE = "連不上 adam.math.hhu.de（{reason}），遊戲沒有打開。確認網路連得上之後再按一次。"
OPENED = "已經用瀏覽器打開遊戲。"
NOT_OPENED = "瀏覽器打不開。把這個網址複製到瀏覽器的網址列：{url}"
_MISSING = ("遊戲伺服器上找不到 reals-game 這個遊戲，所以沒有打開（多半是伺服器改版，把之前匯入的遊戲清掉了）。"
            "重新匯入一次就好：{where}，Github User 填 william10310406、Repository 填 reals-game，"
            "按 Start import，等出現 Done!（約半分鐘）再按一次 Lean。")
MISSING = _MISSING.format(where="在打開的匯入頁")
MISSING_NO_BROWSER = _MISSING.format(where=f"到 {IMPORT_URL}")


def _context():
    """驗證 https 憑證用的設定（跟「工作坊」一樣）：python.org 的 macOS Python 憑證庫是空的時候，改用 macOS 自己的那一份。"""
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"] and os.path.exists("/etc/ssl/cert.pem"):
        context.load_verify_locations("/etc/ssl/cert.pem")
    return context


def plain(exc: BaseException) -> str:
    """連不上的原因：一句中文，不貼 Python 的英文原文與例外名稱（體驗 8e-01）。"""
    reason = getattr(exc, "reason", exc)
    if isinstance(exc, urllib.error.HTTPError):
        return f"網站回了錯誤 {exc.code}"
    if isinstance(exc, ssl.SSLError) or isinstance(reason, ssl.SSLError):
        return "網站的憑證驗證不過，看一下電腦的日期與時間對不對"
    if isinstance(exc, (TimeoutError, socket.timeout)) or isinstance(reason, (TimeoutError, socket.timeout)):
        return "連線逾時"
    return "連不到那個網站，可能沒有網路"


MISSING_MARK = b"Game not found"  # 伺服器說「沒有這個遊戲」時，404 的內容裡有這句
GONE = object()  # check() 的「遊戲被清掉」：跟給人看的原因文字分開，用 is 比


def check(url: str = CHECK_URL, timeout: float = TIMEOUT) -> object:
    """問伺服器遊戲在不在：在（或看不出來）回 None；遊戲被清掉回 GONE；連不上回一句原因（給人看的，不是 traceback）。

    只有 404 而且內容是伺服器的「Game not found」才算被清掉。伺服器哪天又改了網址、回別的東西，
    看不出來就照舊打開遊戲，不要因為這裡猜錯把人擋在門外。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=_context()) as response:
            response.read(1)
    except urllib.error.HTTPError as exc:
        with exc:  # 讀完就關掉底下的連線
            if exc.code >= 500:  # 伺服器自己出問題：說一句原因
                return plain(exc)
            if exc.code != 404:  # 其他 4xx（伺服器又改了網址、限流）：看不出遊戲在不在，照舊打開
                return None
            try:
                body = exc.read(2000)
            except NETWORK:
                body = b""
        return GONE if MISSING_MARK in body else None
    except NETWORK as exc:
        return plain(exc)
    return None


def _open(url: str, app=None) -> bool:
    """有作業系統模組（角色 os.open）就交給它開；從工作坊裝來的模組自己另開程序會被守門擋（D196）。
    沒有（舊版 iPLoT）才用標準庫的 webbrowser。"""
    if app is not None and hasattr(app, "providers") and app.providers("os.open"):
        try:
            app.call("os.open", url)
        except (OSError, RuntimeError, ValueError, TypeError, LookupError):  # 作業系統模組開不了（守門擋是 PermissionError）：說打不開、給網址，不丟 traceback（規則 10）
            return False
        return True
    try:
        return bool(webbrowser.open(url))
    except BROWSER_FAILS:
        return False


def open_browser(app=None) -> str:
    """用瀏覽器開遊戲，回一句結果。"""
    return OPENED if _open(GAME_URL, app) else NOT_OPENED.format(url=GAME_URL)


def open_import(app=None) -> str:
    """遊戲被清掉：打開匯入頁，說怎麼重新匯入。"""
    return MISSING if _open(IMPORT_URL, app) else MISSING_NO_BROWSER


def run(app):
    app.log(INTRO)
    result = check()
    if result is GONE:
        app.log(open_import(app))
        return
    if result:
        app.log(OFFLINE.format(reason=result))
        return
    app.log(open_browser(app))
