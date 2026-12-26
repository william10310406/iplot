"""模擬改用 OpenAI 相容的 chat completions（例如 William 的 H200 上的 qwen3:32b），不花 Claude API 的錢。

ChatClient 長得像 anthropic.Anthropic 用到的那一小塊：client.messages.create(model, max_tokens, system, messages, …)
回一個有 .content（文字區塊）、.usage、.stop_reason 的物件，所以 brain.py、grid.py、audit.py 都不用改。
設定（daily.py 把金鑰寫進只有自己讀得到的檔交給子程序，不放進環境變數）：
  SIM_LLM_URL    https://主機:埠/v1（網址只放本機，不寫進 repo）
  SIM_LLM_KEY    金鑰
  SIM_LLM_MODEL  模型名，預設 qwen3:32b
  SIM_LLM_SLOTS  同一台機器上最多幾個請求同時送（跨程序排隊），預設 1：H200 上還跑著 William 別的專案，不要搶
  SIM_LLM_MAX_TOKENS  每個回答最長幾個 token，預設 2500（12/23 資安專案要求；H200 不理這個值，真正擋的是 relay 邊收邊數。正常回答最長約 2,450，寫模組的程式最長）
  SIM_LLM_TIMEOUT     每個請求最多等幾秒，預設 120；逾時不重送（對方可能還在生，重送會在 H200 上疊好幾份）
"""

import http.client
import json
import os
import re
import ssl
import tempfile
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

THINK = re.compile(r"<think>.*?(</think>|$)", re.S)
LANG = "請一律用台灣繁體中文回答（JSON 的鍵照題目要求的英文）。"
RETRY = (429, 500, 502, 503, 504)

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt


def try_lock(f) -> bool:
    """不等待地鎖住整個檔；別的程序鎖著就回 False。"""
    try:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def unlock(f) -> None:
    if fcntl:
        fcntl.flock(f, fcntl.LOCK_UN)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def strip_think(text: str) -> str:
    """qwen3 會把思考夾在 <think>…</think> 裡；沒收尾（被 max_tokens 截斷）就整段丟掉。"""
    return THINK.sub("", text or "").strip()


def flat(content) -> str:
    """Anthropic 的內容（字串或文字區塊 list，可能帶 cache_control）攤成一段字。"""
    if isinstance(content, str):
        return content
    return "\n\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type", "text") == "text")


def settings(secret: dict | None = None) -> dict | None:
    """有設 H200（OpenAI 相容）就回 {"llm_url", "key", "model"}，沒有回 None（照舊用 Claude）。"""
    secret = secret or {}
    url = secret.get("llm_url") or os.environ.get("SIM_LLM_URL")
    if not url:
        return None
    return {"llm_url": url, "key": secret.get("llm_key") or os.environ.get("SIM_LLM_KEY") or "",
            "model": secret.get("llm_model") or os.environ.get("SIM_LLM_MODEL") or "qwen3:32b"}


class _Slot:
    """跨程序排隊：/tmp 底下 N 個鎖檔，拿到其中一個才送請求（每個人物是一個子程序，執行緒鎖管不到）。"""

    def __init__(self, n: int, folder: Path | None = None):
        self.n = max(1, n)
        self.folder = folder or Path(tempfile.gettempdir()) / "iplot-sim-llm-slots"
        self.folder.mkdir(parents=True, exist_ok=True)

    def __enter__(self):
        while True:
            for i in range(self.n):
                f = open(self.folder / f"{i}.lock", "a")  # noqa: SIM115  鎖要一直開著到 __exit__
                if not try_lock(f):
                    f.close()
                    continue
                self.f = f
                return self
            time.sleep(0.2)

    def __exit__(self, *exc):
        unlock(self.f)
        self.f.close()


MAX_TOKENS = int(os.environ.get("SIM_LLM_MAX_TOKENS", "2500"))
TIMEOUT = float(os.environ.get("SIM_LLM_TIMEOUT", "120"))


class ChatClient:
    def __init__(self, cfg: dict, timeout: float | None = None, tries: int = 4):
        u = urllib.parse.urlsplit(cfg["llm_url"].rstrip("/"))
        if u.scheme not in ("http", "https") or not u.hostname:
            raise SystemExit(f"SIM_LLM_URL 看不懂：要像 https://主機:埠/v1（收到的開頭是 {cfg['llm_url'][:12]}…）")
        self.u, self.key, self.model = u, cfg["key"], cfg["model"]
        self.path = u.path + "/chat/completions"
        self.timeout = timeout or float(os.environ.get("SIM_LLM_TIMEOUT", TIMEOUT))
        self.tries = tries
        self.slots = int(os.environ.get("SIM_LLM_SLOTS", "1"))
        self.messages = SimpleNamespace(create=self.create)

    def _post(self, body: dict) -> dict:
        # 用 http.client 不用 urllib：模擬的沙盒把 urllib 的 POST 擋掉了（人物寫的模組不准往外送）
        if self.u.scheme == "https":
            conn = http.client.HTTPSConnection(self.u.hostname, self.u.port, timeout=self.timeout,
                                               context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(self.u.hostname, self.u.port, timeout=self.timeout)
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        try:
            conn.request("POST", self.path, body=json.dumps(body).encode(), headers=headers)
            r = conn.getresponse()
            raw = r.read()
        finally:
            conn.close()
        if r.status != 200:
            raise HTTPError(r.status, raw[:300].decode("utf-8", "replace"))
        return json.loads(raw)

    def create(self, model=None, max_tokens=2000, system=None, messages=(), **_):
        """model 參數不管：一律用設定的模型（呼叫端寫的是 Claude 的名字）。output_config 之類也略過。"""
        sys_text = "\n\n".join(x for x in (flat(system) if system else "", LANG) if x)
        msgs = [{"role": "system", "content": sys_text}]
        msgs += [{"role": m["role"], "content": flat(m["content"])} for m in messages]
        think = os.environ.get("SIM_LLM_THINK") == "1"  # 實驗：開 qwen3 的思考（慢很多，max_tokens 要留給思考）
        if not think:
            msgs[-1]["content"] += "\n/no_think"  # qwen3：不要長篇思考，55 token/秒很寶貴
        temp = float(os.environ.get("SIM_LLM_TEMPERATURE", "0.8"))
        cap = int(os.environ.get("SIM_LLM_MAX_TOKENS", MAX_TOKENS))
        body = {"model": self.model, "max_tokens": max(max_tokens, 6000) if think else min(max_tokens, cap), "temperature": temp,
                "messages": msgs}
        out, wait = None, 5.0
        for i in range(self.tries):
            try:
                with _Slot(self.slots):
                    out = self._post(body)
                break
            except HTTPError as e:
                if e.status not in RETRY or i == self.tries - 1:
                    raise
            except TimeoutError:
                raise  # 逾時不重送：對方可能還在生，重送會在 H200 上疊好幾份
            except (OSError, http.client.HTTPException, json.JSONDecodeError):
                if i == self.tries - 1:
                    raise
            time.sleep(wait)
            wait *= 2
        choice = out["choices"][0]
        text = strip_think(choice["message"].get("content") or "")
        u = out.get("usage") or {}
        usage = SimpleNamespace(input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0),
                                cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=usage,
                               stop_reason="max_tokens" if choice.get("finish_reason") == "length" else "end_turn",
                               model=self.model)


class HTTPError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"H200 回 {status}：{text}")
        self.status = status
