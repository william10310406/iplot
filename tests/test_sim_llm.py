"""模擬改用 OpenAI 相容伺服器（H200 的 qwen3）：介面跟 Claude 的一樣、去掉 <think>、排隊重試、金鑰不進子程序環境。"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import daily  # noqa: E402
import gen_personas  # noqa: E402
import llm_compat  # noqa: E402


@pytest.fixture
def server():
    """假的 chat completions：先回 status 清單裡的錯，之後回 reply；記下收到的每個請求。"""
    state = {"status": [], "reply": "好", "replies": [], "seen": []}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["seen"].append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            code = state["status"].pop(0) if state["status"] else 200
            text = state["replies"].pop(0) if state["replies"] else state["reply"]
            out = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 11, "completion_tokens": 7}} if code == 200 else {"error": "忙"}
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_port}/v1"
    yield state
    srv.shutdown()


def _client(server, tmp_path, monkeypatch, **kw):
    monkeypatch.setattr(llm_compat.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    return llm_compat.ChatClient({"llm_url": server["url"], "key": "k-test", "model": "qwen3:32b"}, **kw)


def test_answers_look_like_claude_and_think_is_removed(server, tmp_path, monkeypatch):
    server["reply"] = '<think>\n想很久\n</think>\n{"do": "quit"}'
    c = _client(server, tmp_path, monkeypatch)
    r = c.messages.create(model="claude-haiku-5-5", max_tokens=50, output_config={"effort": "low"},
                          system=[{"type": "text", "text": "規則", "cache_control": {"type": "ephemeral"}}],
                          messages=[{"role": "user", "content": [{"type": "text", "text": "畫面"}]}])
    assert "".join(b.text for b in r.content if b.type == "text") == '{"do": "quit"}'
    assert (r.usage.input_tokens, r.usage.output_tokens, r.stop_reason) == (11, 7, "end_turn")
    sent = server["seen"][0]
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] == "Bearer k-test"
    msgs = sent["body"]["messages"]
    assert sent["body"]["model"] == "qwen3:32b"  # 呼叫端寫 Claude 的名字也一律用設定的模型
    assert msgs[0]["role"] == "system" and "規則" in msgs[0]["content"] and "台灣繁體中文" in msgs[0]["content"]
    assert msgs[1] == {"role": "user", "content": "畫面\n/no_think"}


def test_unclosed_think_is_dropped():
    assert llm_compat.strip_think("<think>寫到一半被截斷") == ""
    assert llm_compat.strip_think("沒有思考") == "沒有思考"


def test_busy_server_is_retried_then_gives_up(server, tmp_path, monkeypatch):
    server["status"] = [503, 429]
    c = _client(server, tmp_path, monkeypatch)
    assert c.messages.create(messages=[{"role": "user", "content": "嗨"}]).content[0].text == "好"
    assert len(server["seen"]) == 3
    server["status"] = [401]  # 金鑰錯不重試
    with pytest.raises(llm_compat.HTTPError) as e:
        c.messages.create(messages=[{"role": "user", "content": "嗨"}])
    assert e.value.status == 401 and len(server["seen"]) == 4


def test_requests_queue_on_slots_across_callers(tmp_path):
    held = open(tmp_path / "0.lock", "a")  # noqa: SIM115  另一個呼叫端正佔著唯一的位子
    assert llm_compat.try_lock(held)
    got = []
    t = threading.Thread(target=lambda: got.append(llm_compat._Slot(1, tmp_path).__enter__()))
    t.start()
    t.join(0.5)
    assert not got  # 還在排隊
    llm_compat.unlock(held)
    held.close()
    t.join(5)
    assert got
    got[0].__exit__(None, None, None)


def test_make_client_switches_to_h200_only_when_configured(monkeypatch):
    monkeypatch.delenv("SIM_LLM_URL", raising=False)
    assert llm_compat.settings() is None
    c = gen_personas.make_client({"llm_url": "https://h200.example:9000/v1", "llm_key": "k", "llm_model": "m"})
    assert isinstance(c, llm_compat.ChatClient) and c.model == "m" and c.key == "k"


def test_h200_key_goes_to_the_private_file_not_the_child_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_LLM_URL", "https://h200.example:9000/v1")
    monkeypatch.setenv("SIM_LLM_KEY", "k-secret")
    monkeypatch.setenv("SIM_LLM_SLOTS", "3")
    env = daily.child_env(tmp_path / "work", tmp_path)
    assert "k-secret" not in env.values() and "SIM_LLM_URL" not in env and "SIM_LLM_KEY" not in env
    assert env["SIM_LLM_SLOTS"] == "3"  # 排隊的位子數不是祕密，人物子程序要讀得到
    got = json.loads(Path(env["SIM_KEY_FILE"]).read_text(encoding="utf-8"))
    assert got["llm_url"] == "https://h200.example:9000/v1" and got["llm_key"] == "k-secret"


def test_free_model_is_priced_at_zero_but_still_needs_a_name():
    assert daily.cost({"model": "random", "input": 5}) == 0.0
    with pytest.raises(ValueError):
        daily.cost({"model": "qwen3:32b", "input": 5})  # 沒設 SIM_LLM_URL 時不認得它：不猜價錢


def test_daily_uses_one_free_model_when_h200_is_set(monkeypatch):
    import subprocess

    code = "import daily; print(daily.WRITER, daily.AUDITOR, daily.cost({'model': daily.WRITER, 'input': 9, 'output': 9}))"
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith("SIM_LLM")}
    env |= {"SIM_LLM_URL": "https://h200.example:9000/v1", "SIM_LLM_MODEL": "qwen3:32b"}
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1] / "tools/simulate", env=env,
                         capture_output=True, text=True, check=True).stdout.split()
    assert out == ["qwen3:32b", "qwen3:32b", "0.0"]


def test_brain_decides_through_h200(server, tmp_path, monkeypatch):
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    server["reply"] = '<think>嗯</think>{"think": "先看看", "do": "press", "name": "行事曆"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1", "name": "小明"})
    act = b.decide({"kind": "panel", "modules": ["行事曆"]})
    assert act["do"] == "press" and act["name"] == "行事曆"
    assert b.usage()["model"] == "qwen3:32b" and b.usage()["calls"] == 1


def test_repeating_the_same_move_gets_one_nudge_per_step(server, tmp_path, monkeypatch):
    """qwen3 試跑時 13% 相鄰兩步一模一樣：連第三次一樣就提醒一次，換了就照新的做；提醒每段最多 3 次。"""
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    same = '{"think": "再按一次", "do": "press", "name": "工作坊"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1", "name": "小明"})
    server["reply"] = same
    for _ in range(2):
        assert b.decide({"kind": "panel"})["do"] == "press"
    assert len(server["seen"]) == 2
    server["replies"] = [same, '{"think": "換看原始碼", "do": "view_code", "name": "工作坊"}']
    act = b.decide({"kind": "panel"})
    assert act["do"] == "view_code" and len(server["seen"]) == 4
    assert "一模一樣" in server["seen"][3]["body"]["messages"][-1]["content"]
    assert b.usage()["repeat_nudge"] == 1
    for _ in range(6):  # 一直回一樣的：提醒最多 3 次，之後照它做
        b.decide({"kind": "panel"})
    assert b.usage()["repeat_nudge"] <= 3


def test_experiment_switches_reach_the_request_and_the_history(server, tmp_path, monkeypatch):
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_HISTORY_OUTCOME", "1")
    monkeypatch.setenv("SIM_NUDGE", "0")
    monkeypatch.setenv("SIM_LLM_THINK", "1")
    monkeypatch.setenv("SIM_LLM_TEMPERATURE", "1.0")
    server["reply"] = '{"think": "按", "do": "press", "name": "A"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1"})
    for _ in range(4):
        b.decide({"kind": "panel", "logs": []})
    body = server["seen"][-1]["body"]
    assert body["temperature"] == 1.0 and body["max_tokens"] >= 6000
    assert not body["messages"][-1]["content"].endswith("/no_think")
    assert "（畫面完全沒變）" in body["messages"][-1]["content"]  # 上一步的結果補進了歷史
    assert len(server["seen"]) == 4 and "repeat_nudge" not in b.usage()  # 提醒關掉了
    assert b.usage()["arm"]["SIM_NUDGE"] == "0"


def test_plain_history_has_no_json_moves_but_repeats_are_still_caught(server, tmp_path, monkeypatch):
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_HISTORY_PLAIN", "1")
    server["reply"] = '{"think": "按", "do": "press", "module": "工作坊"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1"})
    for _ in range(3):
        b.decide({"kind": "panel"})
    sent = server["seen"][-1]["body"]["messages"][-1]["content"]
    assert "做了 press 工作坊" in sent and '"do": "press"' not in sent.split("現在的畫面")[0]
    assert b.usage()["repeat_nudge"] == 1


def test_history_without_thoughts(server, tmp_path, monkeypatch):
    """A8：歷史只留動作（與結果），不放每步的想法。"""
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_HISTORY_THINK", "0")
    monkeypatch.setenv("SIM_NUDGE", "0")
    server["reply"] = '{"think": "今天很忙再按一次", "do": "press", "module": "開工"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1"})
    for _ in range(2):
        b.decide({"kind": "panel"})
    sent = server["seen"][-1]["body"]["messages"][-1]["content"]
    assert "今天很忙再按一次" not in sent and '"module": "開工"' in sent
    assert b.usage()["arm"]["SIM_HISTORY_THINK"] == "0"


def test_history_with_thoughts_only(server, tmp_path, monkeypatch):
    """A9：歷史只留想法，不放動作（A8 反過來）。"""
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_HISTORY_MOVE", "0")
    monkeypatch.setenv("SIM_NUDGE", "0")
    server["reply"] = '{"think": "今天很忙再按一次", "do": "press", "module": "開工"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1"})
    for _ in range(2):
        b.decide({"kind": "panel"})
    sent = server["seen"][-1]["body"]["messages"][-1]["content"]
    assert "今天很忙再按一次" in sent and '"module": "開工"' not in sent.split("現在的畫面")[0]


def test_history_says_done_without_the_move(server, tmp_path, monkeypatch):
    """A10：A9 再每步補一句「這件事已經做了」，不寫動作內容；分辨「不知道做過」和「照抄想法」。"""
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_HISTORY_MOVE", "done")
    monkeypatch.setenv("SIM_NUDGE", "0")
    server["reply"] = '{"think": "今天很忙再按一次", "do": "press", "module": "開工"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1"})
    for _ in range(2):
        b.decide({"kind": "panel"})
    past = server["seen"][-1]["body"]["messages"][-1]["content"]  # 畫面只有 kind，模組名只可能來自歷史
    assert "今天很忙再按一次" in past and brain.DONE_NOTE in past and '"module": "開工"' not in past
    assert b.usage()["arm"]["SIM_HISTORY_MOVE"] == "done"


def test_each_request_has_a_length_cap_and_a_short_timeout(server, tmp_path, monkeypatch):
    """資安專案 12/23：H200 滿載時，每個請求要有回答長度上限和逾時，排隊也預設只送 1 個。"""
    monkeypatch.delenv("SIM_LLM_MAX_TOKENS", raising=False)
    monkeypatch.delenv("SIM_LLM_TIMEOUT", raising=False)
    monkeypatch.delenv("SIM_LLM_SLOTS", raising=False)
    c = _client(server, tmp_path, monkeypatch)
    c.messages.create(max_tokens=16000, messages=[{"role": "user", "content": "嗨"}])
    assert server["seen"][-1]["body"]["max_tokens"] == llm_compat.MAX_TOKENS
    assert c.timeout == llm_compat.TIMEOUT <= 120 and c.slots == 1
    monkeypatch.setenv("SIM_LLM_MAX_TOKENS", "300")
    c.messages.create(max_tokens=2000, messages=[{"role": "user", "content": "嗨"}])
    assert server["seen"][-1]["body"]["max_tokens"] == 300


def test_a_timed_out_request_is_not_sent_again(tmp_path, monkeypatch):
    """逾時代表對方可能還在生：不重送，免得同一題在 H200 上疊好幾份。"""
    c = llm_compat.ChatClient({"llm_url": "http://127.0.0.1:9/v1", "key": "", "model": "m"})
    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(llm_compat.time, "sleep", lambda s: None)
    sent = []

    def slow(body):
        sent.append(body)
        raise TimeoutError("timed out")

    monkeypatch.setattr(c, "_post", slow)
    with pytest.raises(TimeoutError):
        c.messages.create(messages=[{"role": "user", "content": "嗨"}])
    assert len(sent) == 1


def test_goal_is_struck_once_done(server, tmp_path, monkeypatch):
    """A11：today 裡「」的模組在面板上、被按過且 iPLoT 收下，就把目標從提示劃掉（attrs、who、規則那句一起）。"""
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_STRIKE_GOAL", "1")
    monkeypatch.setenv("SIM_NUDGE", "0")
    server["reply"] = '{"think": "按行事曆", "do": "press", "module": "行事曆"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1", "task": 1, "today": "打開「行事曆」排下週", "who": "大二。今天的目的是排行程。",
             "attrs": {"今天的目的": "排行程、看行事曆", "耐心": "中"}})
    panel = {"kind": "panel", "modules": [{"name": "行事曆"}], "logs": []}
    b.decide({**panel, "logs": []})
    b.decide({**panel, "logs": ["（沒有這個動作：press。）"]})  # 被拒絕：不算做完
    assert "goal_struck_at" not in b.tokens
    b.decide({**panel, "logs": ["（沒有這個動作：press。）", "行事曆開好了"]})
    assert b.tokens["goal_struck_at"] == 2
    b.decide(panel)
    sent = server["seen"][-1]["body"]["messages"][0]["content"]
    assert brain.GOAL_DONE in sent and brain.RULES_DONE in sent and brain.RULES_TODAY not in sent
    assert "排行程" not in sent and "打開「行事曆」" not in sent and "大二" in sent and b.usage()["arm"]["SIM_STRIKE_GOAL"] == "1"


def test_goal_is_kept_without_the_switch(server, tmp_path, monkeypatch):
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.delenv("SIM_STRIKE_GOAL", raising=False)
    monkeypatch.setenv("SIM_NUDGE", "0")
    server["reply"] = '{"do": "press", "module": "行事曆"}'
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1", "task": 1, "today": "打開「行事曆」"})
    for _ in range(3):
        b.decide({"kind": "panel", "modules": [{"name": "行事曆"}], "logs": []})
    assert "goal_struck_at" not in b.tokens and brain.RULES_TODAY in server["seen"][-1]["body"]["messages"][0]["content"]


def test_first_segment_needs_code_not_a_press(server, tmp_path, monkeypatch):
    """第 1 段（寫模組）只有 create／edit_code 被收下才算做完；按到 today 裡的模組不算。
    連續兩次一模一樣的拒絕訊息也看得出是拒絕（訊息只看新多出來的，不能只比內容）。"""
    import brain

    monkeypatch.setattr(llm_compat.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SIM_STRIKE_GOAL", "1")
    monkeypatch.setenv("SIM_NUDGE", "0")
    server["replies"] = ['{"do": "press", "module": "整理"}', '{"do": "create", "name": "清理"}',
                         '{"do": "create", "name": "清理"}', '{"do": "quit"}']
    b = brain.make_brain("claude", "qwen3:32b", {"llm_url": server["url"], "llm_key": "k", "llm_model": "qwen3:32b"})
    b.start({"id": "p1", "task": 0, "today": "複製「整理」改名「清理」"})
    panel = {"kind": "panel", "modules": [{"name": "整理"}]}
    no = "（沒有這個動作：create。）"
    b.decide({**panel, "logs": []})
    b.decide({**panel, "logs": ["整理跑完了"]})        # press 被收下，但第 1 段不算
    b.decide({**panel, "logs": ["整理跑完了", no]})    # create 被拒絕
    b.decide({**panel, "logs": ["整理跑完了", no, no]})  # 同一句又被拒絕一次
    assert "goal_struck_at" not in b.tokens
