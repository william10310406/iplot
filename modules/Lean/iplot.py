"""Lean 實數遊戲：只用 Lean，從自然數一路蓋到實數，再證不等式與極限。遊戲在網路上，不用安裝。"""
import http.client
import os
import socket
import ssl
import urllib.error
import urllib.request
import webbrowser

ICON = "📐"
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
MISSING = ("遊戲伺服器上找不到 reals-game 這個遊戲，所以沒有打開（多半是伺服器改版，把之前匯入的遊戲清掉了）。"
           "重新匯入一次就好：在打開的匯入頁，Github User 填 william10310406、Repository 填 reals-game，"
           "按 Start import，等出現 Done!（約半分鐘）再按一次 Lean。")
MISSING_NO_BROWSER = MISSING.replace("在打開的匯入頁", "到 {url}")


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


def check(url: str = CHECK_URL, timeout: float = TIMEOUT) -> str | None:
    """問伺服器遊戲在不在：在（或看不出來）回 None；遊戲被清掉回 "missing"；連不上回一句原因（給人看的，不是 traceback）。

    只有 404 而且內容是伺服器的「Game not found」才算被清掉。伺服器哪天又改了網址、回別的東西，
    看不出來就照舊打開遊戲，不要因為這裡猜錯把人擋在門外。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=_context()) as response:
            response.read(1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            try:
                body = exc.read(2000)
            except NETWORK:
                body = b""
            return "missing" if MISSING_MARK in body else None
        return plain(exc)
    except NETWORK as exc:
        return plain(exc)
    return None


def _open(url: str) -> bool:
    try:
        return bool(webbrowser.open(url))
    except BROWSER_FAILS:
        return False


def open_browser() -> str:
    """用瀏覽器開遊戲，回一句結果。"""
    return OPENED if _open(GAME_URL) else NOT_OPENED.format(url=GAME_URL)


def open_import() -> str:
    """遊戲被清掉：打開匯入頁，說怎麼重新匯入。"""
    return MISSING if _open(IMPORT_URL) else MISSING_NO_BROWSER.format(url=IMPORT_URL)


def run(app):
    app.log(INTRO)
    result = check()
    if result == "missing":
        app.log(open_import())
        return
    if result:
        app.log(OFFLINE.format(reason=result))
        return
    app.log(open_browser())
