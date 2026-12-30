"""跟模型伺服器說話（OpenAI 的 chat completions 格式）：設定、排隊、逾時、重試、去掉 <think>。只用標準庫（D202）。

金鑰只從環境變數 KEY_NAME 讀（iplot.py 讀好傳進來），不存檔、不寫進訊息。網址、模型名稱存在模組的 .local/設定.json。"""

import contextlib
import http.client
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

KEY_NAME = "IPLOT_LLM_KEY"
SETTINGS = (".local", "設定.json")
LOCK = (".local", "排隊.lock")
DEFAULTS = {"url": "", "model": "qwen3:32b", "timeout": 300, "context": 32768, "max_tokens": 8192}
NUMBERS = {"timeout": "逾時秒數", "context": "context 上限", "max_tokens": "回答長度上限"}
CONNECT_TIMEOUT = 10  # 連不連得上很快就知道；timeout 是連上之後等回答的時間（第一次要等模型載入）
QUEUE_TIMEOUT = 900  # 前面還有人在問時最多等多久
RETRY_WAITS = (3, 10)  # 失敗後隔幾秒再試；試完就放棄
BUSY = {408, 429, 500, 502, 503, 504}  # 等一下可能就好的；其他的（金鑰、網址、模型不對）再試也一樣
LANGUAGE = "一律用台灣繁體中文回答，用台灣慣用的詞，不要出現簡體字。"
PER_MESSAGE = 8  # 每一則訊息的角色標記大約占幾個 token


class ModelError(Exception):
    """問不到回答；文字是給人看的，寫了下一步怎麼辦。"""


class _Busy(Exception):
    """這一次沒成功，但等一下再試可能就好。"""


def load(folder: Path) -> dict:
    """設定檔裡看得懂的蓋在預設值上；檔案不在或壞了就是預設值。"""
    try:
        found = json.loads(Path(folder, *SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        found = {}
    found = found if isinstance(found, dict) else {}
    return {k: found[k] if type(found.get(k)) is type(v) else v for k, v in DEFAULTS.items()}


def save(folder: Path, values: dict) -> dict:
    """檢查過才存；只存 DEFAULTS 有的那幾項。沒有這一項的保持原樣。"""
    new = {**load(folder), **{k: v for k, v in values.items() if k in DEFAULTS}}
    new["url"], new["model"] = str(new["url"]).strip(), str(new["model"]).strip()
    _split(new["url"])
    if not new["model"]:
        raise ModelError("模型名稱是空的，請填伺服器上的模型名稱，例如 qwen3:32b。")
    for name, label in NUMBERS.items():
        try:
            new[name] = int(new[name])
        except (TypeError, ValueError):
            new[name] = 0
        if new[name] <= 0:
            raise ModelError(f"{label}要填大於 0 的整數。")
    if new["max_tokens"] >= new["context"]:
        raise ModelError("回答長度上限要比 context 上限小，不然沒有地方放問題。")
    path = Path(folder, *SETTINGS)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return new


def _split(url: str) -> urllib.parse.SplitResult:
    try:
        parts = urllib.parse.urlsplit(url)
        good = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:  # port 不是數字、超出範圍
        good = False
    if not good or "@" in parts.netloc or not url.isascii() or re.search(r"\s", url):
        raise ModelError("網址看不懂。請填完整的 API 網址：http 或 https 開頭，結尾通常是 /chat/completions。")
    return parts


def tokens(text: str) -> int:
    """大約幾個 token，寧可多估：中文一個字算 1.2 個，英文數字兩個字元算 1 個。"""
    ascii_count = sum(c.isascii() for c in text)
    return int((len(text) - ascii_count) * 1.2 + ascii_count * 0.5) + 1


def clean(text: str) -> str:
    """去掉模型的思考：成對的 <think>、開頭標籤不見的、被截斷而沒收尾的。"""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = text.rsplit("</think>", 1)[-1]
    return text.split("<think>", 1)[0].strip()


def fit(messages: list, settings: dict) -> list:
    """最前面放語言規定；太長就從最舊的一輪開始丟，最後一則（這次的問題）一定留著，放不下就說太長。"""
    rules = [LANGUAGE] + [m["content"] for m in messages if m["role"] == "system"]
    system = {"role": "system", "content": "\n".join(rules)}
    talk = [m for m in messages if m["role"] != "system"]
    room = settings["context"] - settings["max_tokens"]

    def size():
        return sum(tokens(m["content"]) + PER_MESSAGE for m in [system, *talk])

    while len(talk) > 1 and (size() > room or talk[0]["role"] != "user"):
        talk.pop(0)
    if size() > room:
        raise ModelError(f"問題太長，模型一次放不下（大約 {size()} 個 token，最多 {room}）。請分成幾段問。")
    return [system, *talk]


@contextlib.contextmanager
def turn(path: Path, timeout: float):
    """排隊：這台電腦上的 iPLoT 一次只送一個。每按一次另開一個程序（D161），所以用系統的檔案鎖，程序不在了會自己放掉。"""
    path = Path(path)
    path.parent.mkdir(exist_ok=True)
    end = time.monotonic() + timeout
    with open(path, "a+b") as f:
        while not _try_lock(f):
            if time.monotonic() > end:
                raise ModelError("前面的問題還沒問完，排隊等太久了。等它結束再問一次。")
            time.sleep(0.1)
        yield  # 關檔就放掉鎖


def _try_lock(f) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def ask(settings: dict, key: str, messages: list, lock: Path, sleep=time.sleep) -> dict:
    """問一次，回 {"text": 去掉思考的回答, "cut": 是不是寫到長度上限被截斷}。問不到丟 ModelError。"""
    key = key.strip()
    if not key or not key.isascii() or not key.isprintable():
        raise ModelError(f"找不到能用的金鑰。請在終端機設定環境變數 {KEY_NAME}，再從同一個終端機打開 iPLoT。")
    if not settings["url"]:
        raise ModelError("還沒設定模型伺服器的網址。請打開「語言模型」，在「設定」裡填。")
    parts = _split(settings["url"])
    body = json.dumps({"model": settings["model"], "messages": fit(messages, settings), "stream": False,
                       "max_tokens": settings["max_tokens"]}).encode()
    with turn(lock, QUEUE_TIMEOUT):
        for wait in (*RETRY_WAITS, None):
            try:
                return _read(_post(parts, key, body, settings["timeout"]))
            except _Busy as exc:
                if wait is None:
                    raise ModelError(f"{exc}試了 {len(RETRY_WAITS) + 1} 次都沒成功。") from exc
                sleep(wait)
    raise AssertionError("最後一次不是回傳就是丟例外")


def _post(parts: urllib.parse.SplitResult, key: str, body: bytes, timeout: float) -> bytes:
    """送一次。不用 urllib.request：它會跟著轉址走，連金鑰一起送到別的地方。"""
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    link = kind(parts.hostname, parts.port, timeout=CONNECT_TIMEOUT)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        try:
            link.connect()
        except OSError as exc:
            raise _Busy("連不上模型伺服器。看一下網路通不通；伺服器重建過的話 port 會變，要在「設定」改網址。") from exc
        link.sock.settimeout(timeout)
        try:
            link.request("POST", path, body, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            answer = link.getresponse()
            data = answer.read()
        except TimeoutError as exc:  # 不再送：那一次伺服器可能還在算
            raise ModelError(f"等了 {timeout} 秒沒有回答。伺服器可能在忙或還在載入模型，等一下再問；常常這樣就把「設定」的逾時秒數調大。") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise _Busy("跟模型伺服器的連線斷了。") from exc
    finally:
        link.close()
    if answer.status == 200:
        return data
    said = " ".join(data[:4000].decode("utf-8", "replace").replace(key, "＊＊＊").split())[:200]
    raise _refused(answer.status, f"（伺服器說：{said}）" if said else "")


def _refused(status: int, said: str) -> Exception:
    if status in BUSY:
        return _Busy(f"模型伺服器現在沒辦法回答（錯誤 {status}）{said}。")
    if status in (401, 403):
        return ModelError(f"模型伺服器不接受這把金鑰（錯誤 {status}）。檢查環境變數 {KEY_NAME}，改了要重新打開 iPLoT。{said}")
    if status == 404 or 300 <= status < 400:
        return ModelError(f"這個網址上沒有模型的 API（錯誤 {status}）。檢查「設定」的網址與模型名稱。{said}")
    return ModelError(f"模型伺服器不收這個問題（錯誤 {status}）。檢查「設定」的模型名稱與長度上限。{said}")


def _read(data: bytes) -> dict:
    try:
        choice = json.loads(data)["choices"][0]
        text, cut = choice["message"]["content"] or "", choice.get("finish_reason") == "length"
        text = clean(text)
    except (ValueError, LookupError, TypeError, AttributeError) as exc:
        raise ModelError("伺服器回的不是 chat completions 的格式。檢查「設定」的網址是不是完整的 API 網址。") from exc
    if not text:
        raise ModelError("模型只想了一下，沒有寫出回答。再問一次；常常這樣就把「設定」的回答長度上限調大。")
    return {"text": text, "cut": cut}
