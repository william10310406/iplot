"""tools/simulate/brain.py 的 LocalBrain：API 額度用完時改問本機開源模型，動作照樣解析得出來。"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import brain  # noqa: E402


def _server(replies):
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps({"choices": [{"message": {"content": replies.pop(0)}}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 3}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


SCREEN = {"kind": "panel", "where": [], "modules": [{"name": "車車", "has_children": False}]}


def test_local_brain_asks_the_local_server_and_parses_the_action(monkeypatch):
    srv, seen = _server(['好，先按按看 {"think": "按按看", "do": "press", "module": "車車"}'])
    monkeypatch.setenv("SIM_LOCAL_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    b = brain.make_brain("local", "qwen-test")
    b.start({"id": "p1", "today": "做車車"})
    assert b.decide(SCREEN) == {"think": "按按看", "do": "press", "module": "車車"}
    assert seen[0]["model"] == "qwen-test" and "做車車" in seen[0]["messages"][0]["content"]
    assert b.usage()["calls"] == 1 and b.usage()["model"] == "qwen-test"
    srv.shutdown()


def test_local_brain_retries_once_then_quits_with_the_thought(monkeypatch):
    srv, _ = _server(['{"think": "不知道"}', '{"think": "算了"}'])
    monkeypatch.setenv("SIM_LOCAL_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    b = brain.make_brain("local", "qwen-test")
    b.start({"id": "p1"})
    a = b.decide(SCREEN)
    assert a["do"] == "quit" and a["fallback"] and a["think"] == "算了"
    assert b.usage()["bad_json"] == 2
    srv.shutdown()


def test_claude_brain_caches_rules_separately_without_changing_the_text():
    """RULES 自己一個快取點（跨人物共用），人物設定一個；送出去的字跟以前一樣是 RULES＋人物設定。"""
    b = brain.ClaudeBrain.__new__(brain.ClaudeBrain)
    b.start({"name": "小明", "today": "按按看", "files": ["不送"]})
    assert [blk.get("cache_control") for blk in b.system] == [{"type": "ephemeral"}] * 2
    assert b.system[0]["text"] == brain.RULES
    assert b.system[1]["text"].startswith("你的人物設定：\n") and "不送" not in b.system[1]["text"]


def test_screen_first_caches_the_panel_up_to_logs_and_keeps_the_text():
    """畫面在前：主面板 JSON 在 "logs" 前切開放快取點，兩塊接起來就是畫面＋最近做過的事，一個字不少。"""
    shown = json.dumps({"kind": "panel", "where": [], "modules": [{"name": "車車"}], "logs": ["好"]}, ensure_ascii=False)
    blocks = brain._screen_first(shown, "按了車車")
    assert blocks[0]["cache_control"] == {"type": "ephemeral"} and "cache_control" not in blocks[1]
    assert blocks[0]["text"].endswith('"name": "車車"}]')
    assert "".join(b["text"] for b in blocks) == f"現在的畫面：\n{shown}\n\n你最近做過的事：\n按了車車"
    page = brain._screen_first('{"kind": "page"}', "x")
    assert len(page) == 1 and "cache_control" not in page[0]
    retry = brain._more(blocks, "（再一次）")
    assert retry[-1]["text"].endswith("（再一次）") and blocks[-1]["text"].endswith("按了車車")


class _FakeClient:
    """記下 messages.create 收到的參數，回一個帶 usage 的假回覆（走真的 _ask）。"""

    def __init__(self):
        self.calls = []
        self.messages = self

    def create(self, **kw):
        from types import SimpleNamespace as NS
        self.calls.append(kw)
        return NS(content=[NS(type="text", text='{"do": "quit", "think": "走了"}')], stop_reason="end_turn",
                  usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def test_claude_brain_puts_the_screen_first_by_default(monkeypatch):
    import gen_personas

    fake = _FakeClient()
    monkeypatch.setattr(gen_personas, "make_client", lambda secret=None: fake)
    monkeypatch.setenv("SIM_SCREEN_FIRST", "0")
    assert not brain.ClaudeBrain("m").screen_first
    monkeypatch.delenv("SIM_SCREEN_FIRST")
    b = brain.ClaudeBrain("m")
    b.start({"name": "小明"})
    b.decide({"kind": "panel", "where": [], "modules": [{"name": "車車"}], "logs": []})
    kw = fake.calls[0]
    content = kw["messages"][0]["content"]
    assert len(content) == 2 and content[0]["text"].startswith("現在的畫面：")
    assert content[0]["cache_control"] == {"type": "ephemeral"}
    marks = [x for x in [*kw["system"], *content] if "cache_control" in x]
    assert len(marks) == 3  # system 兩個（RULES、人物）＋模組清單一個，不超過 API 的 4 個
    assert b.usage()["calls"] == 1


def test_local_brain_keeps_string_prompts():
    assert brain.LocalBrain("qwen-test").screen_first is False
