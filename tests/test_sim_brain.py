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
