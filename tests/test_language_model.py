"""「語言模型」把問題送到自己架的模型伺服器（OpenAI 的 chat completions 格式）。伺服器在測試裡是真的開一台在 127.0.0.1（D202）。"""

import importlib.util
import json
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parent.parent / "modules" / "語言模型"
KEY = "test-key-123"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, FOLDER / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


client = _load("llm_client", "llm_client.py")
mod = _load("language_model", "iplot.py")


def reply(text, finish="stop"):
    return 200, {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}]}


class Server:
    """照 answers 一個一個回；用完就一直回最後一個。記下收到的標頭與內容，和同時在處理幾個。"""

    def __init__(self):
        self.answers, self.seen, self.delay, self.busy, self.most = [reply("好")], [], 0, 0, 0
        lock, outer = threading.Lock(), self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with lock:
                    outer.seen.append((self.path, self.headers, body))
                    outer.busy += 1
                    outer.most = max(outer.most, outer.busy)
                    status, data = outer.answers.pop(0) if len(outer.answers) > 1 else outer.answers[0]
                time.sleep(outer.delay)
                with lock:
                    outer.busy -= 1
                raw = data.encode() if isinstance(data, str) else json.dumps(data).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Location", "/elsewhere")
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    self.close_connection = True  # 那一頭逾時先走了

            def log_message(self, *args):
                return

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/api/chat/completions"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.http.shutdown()
    s.http.server_close()


@pytest.fixture
def ask(server, tmp_path):
    waits = []

    def go(messages="你好", key=KEY, **settings):
        messages = [{"role": "user", "content": messages}] if isinstance(messages, str) else messages
        return client.ask({**client.DEFAULTS, "url": server.url, **settings}, key, messages, tmp_path / "lock", sleep=waits.append)

    go.waits = waits
    return go


def test_sends_the_key_the_model_and_asks_for_taiwan_chinese(server, ask):
    assert ask(model="別的:7b") == {"text": "好", "cut": False}
    path, headers, body = server.seen[0]
    assert path == "/api/chat/completions" and headers["Authorization"] == f"Bearer {KEY}"
    assert body["model"] == "別的:7b" and body["stream"] is False
    assert body["messages"][0]["role"] == "system" and "台灣繁體中文" in body["messages"][0]["content"]
    assert body["messages"][1] == {"role": "user", "content": "你好"}


def test_the_callers_own_system_message_is_kept_after_the_language_rule(server, ask):
    ask([{"role": "system", "content": "你是助教"}, {"role": "user", "content": "嗨"}])
    messages = server.seen[0][2]["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert "台灣繁體中文" in messages[0]["content"] and "你是助教" in messages[0]["content"]


@pytest.mark.parametrize("raw, shown", [
    ("<think>想\n想</think>\n\n答案", "答案"),
    ("<think></think>答案", "答案"),
    ("開頭的標籤不見了</think>答案", "答案"),
    ("<think>一</think>甲<think>二</think>乙", "甲乙"),
    ("答案<think>還沒想完", "答案"),
    ("a < b，沒有想法", "a < b，沒有想法"),
])
def test_thinking_is_removed(raw, shown):
    assert client.clean(raw) == shown


def test_only_thinking_and_no_answer_is_said_out_loud(server, ask):
    server.answers = [reply("<think>想到一半", "length")]
    with pytest.raises(client.ModelError, match="回答長度"):
        ask()


def test_an_answer_cut_off_by_the_limit_is_marked(server, ask):
    server.answers = [reply("寫到一", "length")]
    assert ask() == {"text": "寫到一", "cut": True}


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_busy_server_is_tried_again(server, ask, status):
    server.answers = [(status, "busy"), (status, "busy"), reply("好了")]
    assert ask()["text"] == "好了"
    assert len(server.seen) == 3 and ask.waits == list(client.RETRY_WAITS)


def test_it_gives_up_after_the_last_retry(server, ask):
    server.answers = [(503, "busy")]
    with pytest.raises(client.ModelError, match="503"):
        ask()
    assert len(server.seen) == 1 + len(client.RETRY_WAITS)


@pytest.mark.parametrize("status, words", [(401, "金鑰"), (403, "金鑰"), (404, "網址"), (400, "模型"), (302, "網址")])
def test_a_mistake_in_the_settings_is_not_retried(server, ask, status, words):
    """302 也不跟過去：跟過去就把金鑰送到別的地方。"""
    server.answers = [(status, "no")]
    with pytest.raises(client.ModelError, match=words):
        ask()
    assert len(server.seen) == 1


def test_a_server_that_echoes_the_key_does_not_get_it_shown(server, ask):
    server.answers = [(400, f"bad {KEY}")]
    with pytest.raises(client.ModelError) as error:
        ask()
    assert "bad" in str(error.value) and KEY not in str(error.value)


def test_a_slow_answer_times_out_and_is_not_sent_again(server, ask):
    """逾時的那一次伺服器可能還在算，再送一次只會讓共用的機器更忙。"""
    server.delay = 1.5
    with pytest.raises(client.ModelError, match="秒"):
        ask(timeout=0.3)
    assert len(server.seen) == 1


def test_a_closed_port_is_retried_then_points_at_the_address(server, ask):
    server.http.shutdown()
    server.http.server_close()
    with pytest.raises(client.ModelError, match="port"):
        ask()
    assert ask.waits == list(client.RETRY_WAITS)


@pytest.mark.parametrize("answer", [(200, "<html>登入</html>"), (200, {"error": "x"}), (200, {"choices": []}), (200, [])])
def test_an_answer_in_another_format_is_explained(server, ask, answer):
    server.answers = [answer]
    with pytest.raises(client.ModelError, match="格式"):
        ask()


@pytest.mark.parametrize("key", ["", "  ", "有中文", "a\nb"])
def test_without_a_usable_key_nothing_is_sent(server, ask, key):
    with pytest.raises(client.ModelError, match=client.KEY_NAME):
        ask(key=key)
    assert not server.seen


def test_requests_from_several_places_go_one_at_a_time(server, ask):
    server.delay = 0.2
    threads = [threading.Thread(target=ask) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(server.seen) == 4 and server.most == 1


def test_another_process_holding_the_queue_makes_us_wait_then_say_so(tmp_path):
    """每按一次另開一個程序（D161），所以排隊要跨程序。"""
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import llm_client\n"
            "with llm_client.turn(sys.argv[2], 5):\n    print('in', flush=True); time.sleep(30)")
    other = subprocess.Popen([sys.executable, "-c", code, str(FOLDER), str(tmp_path / "lock")], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "in"
        with pytest.raises(client.ModelError, match="排隊"), client.turn(tmp_path / "lock", 0.3):
            pytest.fail("別的程序拿著，不該輪到我")
    finally:
        other.kill()
        other.communicate()
    with client.turn(tmp_path / "lock", 5):  # 那個程序不在了，鎖就放掉
        assert (tmp_path / "lock").exists()


def test_old_turns_are_dropped_to_stay_inside_the_context(server, ask):
    talk = [{"role": r, "content": f"{i}" + "字" * 400} for i, r in enumerate(["user", "assistant"] * 5)]
    ask([*talk, {"role": "user", "content": "最後一題"}], context=2000, max_tokens=500)
    sent = server.seen[0][2]["messages"]
    assert sent[0]["role"] == "system" and sent[1]["role"] == "user" and sent[-1]["content"] == "最後一題"
    assert 2 < len(sent) < len(talk)
    assert sum(client.tokens(m["content"]) for m in sent) + 500 <= 2000


def test_one_question_that_is_too_long_is_refused_not_cut(server, ask):
    with pytest.raises(client.ModelError, match="太長"):
        ask("字" * 5000, context=2000, max_tokens=500)
    assert not server.seen


def test_settings_are_saved_locally_and_never_hold_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv(client.KEY_NAME, KEY)
    assert client.load(tmp_path) == client.DEFAULTS and client.DEFAULTS["url"] == ""
    client.save(tmp_path, {"url": " https://example.test/v1 ", "model": "m", "timeout": "60", "key": KEY})
    assert client.load(tmp_path) == {**client.DEFAULTS, "url": "https://example.test/v1", "model": "m", "timeout": 60}
    assert KEY not in (tmp_path / ".local" / "設定.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", [{"url": "ftp://x/y"}, {"url": "example.test"}, {"url": "http://a:b@x/y"}, {"url": "http://x:99999/"},
                                 {"model": " "}, {"timeout": "很久"}, {"timeout": 0}, {"context": 100, "max_tokens": 100}])
def test_settings_that_cannot_work_are_refused(tmp_path, bad):
    with pytest.raises(client.ModelError):
        client.save(tmp_path, {"url": "https://example.test/v1", **bad})
    assert not (tmp_path / ".local").exists()


def test_a_broken_settings_file_falls_back_to_the_defaults(tmp_path):
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local" / "設定.json").write_text('{"url": 3, "model": "m", "timeout": "x"}', encoding="utf-8")
    assert client.load(tmp_path) == {**client.DEFAULTS, "model": "m"}


@pytest.fixture
def app(server, tmp_path, monkeypatch):
    monkeypatch.setenv(client.KEY_NAME, KEY)
    client.save(tmp_path, {"url": server.url})
    return types.SimpleNamespace(module=types.SimpleNamespace(folder=tmp_path, title="語言模型"), pages=[],
                                 page=lambda title, html, api: app_pages.append((title, html, api)))


app_pages = []


def test_other_modules_ask_through_the_role(server, app):
    server.answers = [reply("<think>x</think>四")]
    messages = [{"role": "user", "content": "二加二"}]
    assert mod.answer(app, messages) == {"text": "四", "cut": False, "error": ""}
    server.answers = [(401, "no")]
    failed = mod.answer(app, messages)
    assert failed["text"] == "" and "金鑰" in failed["error"]
    assert "看不懂" in mod.answer(app, "不是清單")["error"]


def wait(api):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if (state := api.poll())["done"]:
            return state
        time.sleep(0.02)
    raise AssertionError("等不到回答")


def test_the_page_remembers_the_talk_until_cleared(server, app):
    app_pages.clear()
    mod.run(app)
    title, html, api = app_pages[0]
    assert title == "語言模型" and KEY not in html
    assert api.send("第一題") == {"error": ""} and wait(api)["text"] == "好"
    api.send("第二題")
    wait(api)
    assert [m["content"] for m in server.seen[1][2]["messages"][1:]] == ["第一題", "好", "第二題"]
    api.clear()
    api.send("第三題")
    wait(api)
    assert [m["content"] for m in server.seen[2][2]["messages"][1:]] == ["第三題"]


def test_a_failed_question_is_not_kept_in_the_talk(server, app):
    api = mod.Api(app)
    server.answers = [(401, "no"), reply("好")]
    api.send("壞的")
    assert "金鑰" in wait(api)["error"]
    api.send("好的")
    wait(api)
    assert [m["content"] for m in server.seen[1][2]["messages"][1:]] == ["好的"]


def test_the_page_takes_one_question_at_a_time(server, app):
    server.delay = 0.3
    api = mod.Api(app)
    api.send("一")
    assert api.send("二")["error"] and api.clear()["error"]
    wait(api)
    assert len(server.seen) == 1


def test_the_page_changes_the_settings_and_says_if_the_key_is_there(app, monkeypatch):
    api = mod.Api(app)
    assert api.settings()["has_key"] is True and KEY not in json.dumps(api.settings())
    assert "http" in api.save({"url": "亂寫"})["error"]
    assert api.save({"url": "https://example.test/v1", "model": "新的"})["error"] == ""
    assert api.settings()["model"] == "新的"
    monkeypatch.delenv(client.KEY_NAME)
    assert api.settings()["has_key"] is False
