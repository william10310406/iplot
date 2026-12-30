"""語言模型：問自己架的語言模型（例如學校 H200 上的 qwen3），也讓別的模組透過它問。

網址、模型名稱在頁面的「設定」改；金鑰只從環境變數 IPLOT_LLM_KEY 讀，不存檔。問題一次送一個，其他的排隊（D202）。
這是直接連的版本，只給有金鑰的人自己用；要給別人用，先架一台轉送的伺服器，金鑰留在那台上。"""

import json
import os
import threading
from pathlib import Path

import llm_client

ICON = "🗣️"
MIN_API = 6
PROVIDES = {"llm.ask": "answer"}
ROLE_NAMES = {"llm.ask": "問語言模型"}
NEEDS = ("app.page",)
SCREEN = "頁面裡上面是對話、下面打字，右上角「設定」改網址與模型"


def _key():
    return os.environ.get("IPLOT_LLM_KEY", "").strip()


def _ask(folder, messages):
    """回 {"text", "cut", "error"}；問不到時 text 是空的、error 是給人看的一句。"""
    try:
        got = llm_client.ask(llm_client.load(folder), _key(), messages, Path(folder, *llm_client.LOCK))
    except llm_client.ModelError as exc:
        return {"text": "", "cut": False, "error": str(exc)}
    return {**got, "error": ""}


def answer(app, messages):
    """角色 llm.ask：messages 是 [{"role": "user", "content": "…"}, …]，跟 OpenAI 的一樣；等到有回答才回來。"""
    if not (isinstance(messages, list) and messages and all(
            isinstance(m, dict) and m.get("role") in ("system", "user", "assistant") and isinstance(m.get("content"), str)
            for m in messages) and messages[-1]["role"] == "user"):
        return {"text": "", "cut": False, "error": "問題的格式看不懂：要是一串 role 與 content，最後一則是 user。"}
    return _ask(app.module.folder, messages)


class Api:
    """頁面能按的。問題在背景的執行緒送，頁面用 poll 來問好了沒：關掉視窗，等到一半的就跟著程序結束。"""

    def __init__(self, app):
        self._folder, self._talk, self._result, self._busy = app.module.folder, [], None, False

    def send(self, text):
        if self._busy:
            return {"error": "上一題還沒回答完，等它好了再問。"}
        self._busy, self._result = True, None
        threading.Thread(target=self._work, args=(str(text),), daemon=True).start()
        return {"error": ""}

    def _work(self, text):
        messages = [*self._talk, {"role": "user", "content": text}]
        result = {"text": "", "cut": False, "error": "問到一半出了沒想到的錯，再問一次；還是不行請回報。"}
        try:
            result = _ask(self._folder, messages)
            if not result["error"]:
                self._talk = [*messages, {"role": "assistant", "content": result["text"]}]
        finally:  # 出了沒想到的錯，頁面也不能一直等
            self._result, self._busy = result, False

    def poll(self):
        return {"done": False} if self._busy or self._result is None else {"done": True, **self._result}

    def clear(self):
        if self._busy:
            return {"error": "還在等回答，等它好了再清空。"}
        self._talk = []
        return {"error": ""}

    def settings(self):
        return {**llm_client.load(self._folder), "has_key": bool(_key())}

    def save(self, values):
        try:
            llm_client.save(self._folder, values if isinstance(values, dict) else {})
        except llm_client.ModelError as exc:
            return {"error": str(exc)}
        except OSError:
            return {"error": "設定存不進模組的資料夾。看一下磁碟還有沒有空間、資料夾能不能寫。"}
        return {"error": ""}


def run(app):
    api = Api(app)
    html = Path(__file__).with_name("page.html").read_text(encoding="utf-8")
    state = json.dumps(api.settings(), ensure_ascii=False).replace("</", "<\\/")
    app.page(app.module.title, html.replace("__STATE__", state), api)
