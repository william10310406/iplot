"""一鍵回報（M9、D150、D162）：面板記最近的訊息、把錯誤交給提供 panel.error 的模組（「回報與討論」的 lasterror.py 寫
logs/last-error.json、決定值不值得問）、自動問「出錯了，要回報嗎？」
（同一種錯誤只問一次、「這次執行期間不要再問」）、全域的例外處理，與「回報與討論」0.2.0 把它們放進回報（最近的訊息、
「回報問題」附上最近一次的錯誤、「我當時在做什麼」、網址放不下時先拿掉最近的訊息）。不開瀏覽器、不連網。"""
# ruff: noqa: F811  load、opened、web 是從 test_report 匯進來的 fixture，測試的參數同名是 pytest 的用法

import dataclasses
import getpass
import importlib.util
import json
import shutil
import sys
import threading
from pathlib import Path

import panel_web
import pytest
from conftest import FakeApp, FakeView, FakeWebview, make_module, until
from panel_text import T as PANEL_T
from test_report import (  # noqa: F401
    MODULE,
    load,
    make_api,
    make_app,
    opened,
    page_data,
    press,
    query,
    web,
)

from core.core import Core
from core.text import T
from core.types import DEFAULT_CONFIG, ErrorInfo
from ui import errlog

REPORT_MODULE = "回報與討論"
_spec = importlib.util.spec_from_file_location("iplot_lasterror", MODULE / "lasterror.py")
lasterror = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lasterror)

ERR = ErrorInfo("KeyError", "'score'", Path("/x/科學計算/hk.py"), 2, "Traceback …\nKeyError: 'score'\n", "module", "科學計算")


def other(**kw):
    import dataclasses
    return dataclasses.replace(ERR, **kw)


# ── 同一種錯誤只問一次（panel_web.Offer）──

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_offer_asks_once_for_the_same_kind_and_place():
    offer = panel_web.Offer(clock=Clock())
    assert offer.due(ERR)
    assert not offer.due(ERR)
    assert not offer.due(other(message="'name'", traceback_text="另一段"))  # 類型、檔案、行號一樣就是同一種


def test_offer_asks_again_for_a_different_kind_file_or_line():
    offer = panel_web.Offer(clock=Clock())
    assert offer.due(ERR)
    assert offer.due(other(kind="ValueError"))
    assert offer.due(other(line=3))
    assert offer.due(other(file=None))


def test_offer_asks_again_after_the_window():
    clock = Clock()
    offer = panel_web.Offer(window=600, clock=clock)
    assert offer.due(ERR)
    clock.now += 599
    assert not offer.due(ERR)
    clock.now += 2
    assert offer.due(ERR)


def test_offer_muted_never_asks():
    offer = panel_web.Offer(clock=Clock())
    offer.muted = True
    assert not offer.due(ERR) and not offer.due(other(kind="ValueError"))


def test_offer_skips_config_errors_and_the_reporter_skips_its_own_errors():
    offer = panel_web.Offer(clock=Clock())
    assert not offer.due(other(source="config", module=None))
    assert offer.due(other(source="core", module=None))
    assert not lasterror.worth_reporting(other(module=REPORT_MODULE), REPORT_MODULE)  # 它壞了不能蓋掉原本那一筆
    assert lasterror.worth_reporting(ERR, REPORT_MODULE)


def test_offer_skips_a_cancelled_question_but_asks_about_the_modules_own_eoferror():
    # 體驗 2-08：在提問框按取消是使用者自己的動作；模組自己丟的 EOFError 才是模組的錯
    offer = panel_web.Offer(clock=Clock())
    assert not offer.due(other(kind="InputCancelled", message=T["input_cancelled"]))
    assert offer.due(other(kind="EOFError", message=T["input_cancelled"]))


# ── 最近的訊息與 logs/last-error.json（panel_web.Recent、lasterror.write）──

def test_recent_keeps_the_last_lines_and_splits_multiline_text():
    recent = panel_web.Recent()
    for i in range(panel_web.RECENT + 5):
        recent.add(f"第 {i} 行")
    recent.add("甲\n乙")
    lines = recent.lines()
    assert len(lines) == panel_web.RECENT and lines[-2:] == ["甲", "乙"]


def test_write_puts_the_error_and_recent_lines_in_last_error_json(home):
    lasterror.write(home, ERR, "白話", ["a", "b"])
    data = json.loads((home / "logs" / "last-error.json").read_text(encoding="utf-8"))
    assert data["kind"] == "KeyError" and data["file"] == str(ERR.file) and data["line"] == 2
    assert data["recent"] == ["a", "b"] and data["sentence"] and data["time"]
    assert not (home / "logs" / "last-error.json.tmp").exists()


def test_write_never_raises_when_logs_cannot_be_written(home):
    (home / "logs").write_text("不是資料夾", encoding="utf-8")  # logs 是一個檔：mkdir、寫檔都失敗
    lasterror.write(home, ERR, "白話", [])
    lasterror.write(home, other(message="\udce9"), "白話", ["\udce9"])  # 孤立的代理字元也不丟


# ── 全域的例外處理（errlog.install）──

def test_thread_exception_goes_to_iplot_log_and_the_sink(home, monkeypatch):
    got, default = [], []
    monkeypatch.setattr(errlog, "sink", got.append)
    monkeypatch.setattr(threading, "excepthook", default.append)  # 原本的那一個（印在終端機）：記下來看有沒有叫到
    errlog.install(home)

    def boom():
        raise RuntimeError("執行緒裡炸了")

    t = threading.Thread(target=boom)
    t.start()
    t.join()
    assert "RuntimeError: 執行緒裡炸了" in (home / "logs" / "iplot.log").read_text(encoding="utf-8")
    assert len(got) == 1 and isinstance(got[0], RuntimeError)
    assert len(default) == 1  # 照樣交給原本的，印在終端機


def test_main_thread_hook_logs_then_calls_the_default(home, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append(a))
    errlog.install(home)
    try:
        raise ValueError("主執行緒")
    except ValueError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)
    assert seen and "ValueError: 主執行緒" in (home / "logs" / "iplot.log").read_text(encoding="utf-8")


def test_hooks_survive_an_unwritable_logs_folder(home, monkeypatch):
    (home / "logs").write_text("不是資料夾", encoding="utf-8")
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    errlog.install(home)
    try:
        raise ValueError("x")
    except ValueError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)  # 不丟


# ── 網頁面板：自動問一次 ──

def install_reporter(home, src):
    """modules/回報與討論 換成一個假的提供 panel.error 的模組：按了「回報」把收到的錯誤寫進 got.txt；沒按的時候
    跟真的一樣問 lasterror（真的那一份抄過去）值不值得問、寫 last-error.json（或照 src 做別的）。"""
    folder = make_module(home / "modules", REPORT_MODULE, src)
    shutil.copy2(MODULE / "lasterror.py", folder / "lasterror.py")
    return folder


ON_ERROR = ('PROVIDES = {"panel.error": "handle"}\nfrom pathlib import Path\nimport lasterror\n\n'
            "def run(app):\n    pass\n\n"
            "def handle(app, error, recent, pressed):\n"
            "    if pressed:\n        Path(app.home, 'got.txt').open('a').write(error.kind + '\\n')\n        return None\n"
            "    worth = lasterror.worth_reporting(error, app.module.name)\n"
            "    if worth:\n        lasterror.write(app.home, error, recent[-1], recent)\n"
            "    return worth\n")
BAD = "def run(app):\n    1 / 0\n"


@pytest.fixture
def live(home):
    """跑過 run() 的 WebPanel，自動問「要回報嗎？」是開著的。回 (panel, window)。"""
    from panel_web import WebPanel

    p = WebPanel(home, "0.6.2", False, webview=FakeWebview())
    p.attach(Core(home, DEFAULT_CONFIG, p))
    p.run()
    p.wait()
    return p, p.webview.windows[0]


def offers(window):
    return window.calls("offer")


def crash(panel, home, name="壞掉"):
    """按一個模組（沒有就先建一個會丟 ZeroDivisionError 的），等它跑完；自動問的那一件排在後面。"""
    if not (home / "modules" / name).exists():
        make_module(home / "modules", name, BAD)
    panel.submit(panel.core.rescan)
    panel.wait()
    info = next(m for g in panel.core.top() for m in g.modules if m.name == name)
    before = len(panel.webview.windows[0].calls("report"))
    panel.submit(lambda: panel.press(panel.core, info))
    until(lambda: len(panel.webview.windows[0].calls("report")) > before)


ASKS = "def run(app):\n    app.log('before')\n    input('年齡')\n    app.log('after')\n"


def test_web_cancelling_a_question_is_one_neutral_line_not_an_error(live, home):
    # 體驗 2-08b：訊息區一行「模組『X』已取消」，沒有錯誤列（沒有「回報這個問題」）、沒有 EOFError、不問要不要回報
    panel, window = live
    install_reporter(home, ON_ERROR)
    make_module(home / "modules", "提問", ASKS)
    panel.submit(panel.core.rescan)
    panel.wait()
    info = next(m for g in panel.core.top() for m in g.modules if m.name == "提問")
    done = threading.Thread(target=lambda: panel.press(panel.core, info))
    done.start()
    until(lambda: window.calls("ask"))
    panel.answer(window.calls("ask")[0][0], None)
    done.join(5)
    panel.wait()
    assert [T["module_cancelled"].format(module="提問")] in window.calls("log")
    assert not window.calls("report") and not offers(window) and not panel.errors
    assert not (home / "logs" / "last-error.json").exists()
    assert all("EOFError" not in str(c) and "InputCancelled" not in str(c) for c in window.calls("log"))


def test_web_a_modules_own_eoferror_is_still_an_error(live, home):
    panel, window = live
    make_module(home / "modules", "自己丟", "def run(app):\n    raise EOFError('自己丟的')\n")
    crash(panel, home, "自己丟")
    assert window.calls("report")[-1][0]["kind"] == "EOFError"


def answer_offer(panel, window, value, n=1):
    until(lambda: len(offers(window)) >= n)
    panel.answer(offers(window)[n - 1][0], value)
    panel.wait()


def test_web_offer_asks_and_report_runs_on_error(live, home):
    panel, window = live
    install_reporter(home, ON_ERROR)
    crash(panel, home)
    answer_offer(panel, window, {"report": True, "mute": False})
    until(lambda: (home / "got.txt").exists())  # 答了回報：在問的那條執行緒裡交給提供者
    assert (home / "got.txt").read_text() == "ZeroDivisionError\n"
    assert PANEL_T["offer_report"].split("\n")[0] in offers(window)[0][1]


def test_web_offer_same_error_twice_asks_once(live, home):
    panel, window = live
    install_reporter(home, ON_ERROR)
    crash(panel, home)
    answer_offer(panel, window, {"report": False, "mute": False})
    crash(panel, home)
    panel.wait()
    assert len(offers(window)) == 1 and len(window.calls("report")) == 2  # 第二次照樣進訊息區，只是不再問
    assert not (home / "got.txt").exists()


def test_web_offer_mute_stops_asking_for_other_errors_too(live, home):
    panel, window = live
    install_reporter(home, ON_ERROR)
    make_module(home / "modules", "另一個", "def run(app):\n    {}['x']\n")
    crash(panel, home)
    answer_offer(panel, window, {"report": False, "mute": True})
    crash(panel, home, "另一個")
    panel.wait()
    assert len(offers(window)) == 1 and panel.offer.muted


@pytest.mark.parametrize("value", [None, "亂來", 1, {"report": "yes"}])
def test_web_offer_odd_answers_count_as_no(live, home, value):
    panel, window = live
    install_reporter(home, ON_ERROR)
    crash(panel, home)
    answer_offer(panel, window, value)
    assert not (home / "got.txt").exists() and not panel.offer.muted


def test_web_no_offer_without_the_report_module(live, home):
    panel, window = live
    crash(panel, home)
    panel.wait()
    assert window.calls("report") and not offers(window)


def test_web_reporter_crashing_does_not_ask_again_or_kill_the_panel(live, home):
    panel, window = live
    install_reporter(home, ON_ERROR.replace("    if pressed:\n", "    if pressed:\n        raise RuntimeError('回報壞了')\n"))
    crash(panel, home)
    answer_offer(panel, window, {"report": True, "mute": False})
    until(lambda: len(window.calls("report")) == 2)
    reports = window.calls("report")
    assert [r[0]["kind"] for r in reports] == ["ZeroDivisionError", "RuntimeError"]
    assert len(offers(window)) == 1  # 回報與討論自己的錯誤不再問
    make_module(home / "modules", "還能跑")  # 面板照常
    panel.submit(panel.core.rescan)
    panel.wait()
    info = next(m for g in panel.core.top() for m in g.modules if m.name == "還能跑")
    panel.submit(lambda: panel.press(panel.core, info))
    panel.wait()
    assert ["ok"] in window.calls("log")


def test_web_closing_the_window_while_asking_is_a_no(live, home):
    panel, window = live
    install_reporter(home, ON_ERROR)
    crash(panel, home)
    until(lambda: offers(window))
    window.fire("closing")
    panel.wait()
    assert not (home / "got.txt").exists()


def test_web_report_writes_last_error_with_recent_messages(live, home):
    panel, window = live
    install_reporter(home, ON_ERROR)
    make_module(home / "modules", "吵", "def run(app):\n    print('先印一行')\n    1 / 0\n")
    crash(panel, home, "吵")
    panel.wait()
    until(lambda: (home / "logs" / "last-error.json").is_file())  # 交給 panel.error 的那一件在自己的執行緒
    data = json.loads((home / "logs" / "last-error.json").read_text(encoding="utf-8"))
    assert data["kind"] == "ZeroDivisionError" and "先印一行" in data["recent"]
    assert data["recent"][-1] == data["sentence"]


def test_bridge_thread_errors_reach_the_panel_through_the_sink(live, home, monkeypatch):
    panel, window = live
    monkeypatch.setattr(errlog, "sink", lambda exc: panel.submit(
        lambda: panel.core.report_internal(type(exc), exc, exc.__traceback__)))
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    errlog.install(home)
    t = threading.Thread(target=lambda: 1 / 0)
    t.start()
    t.join()
    panel.wait()
    assert window.calls("report")[-1][0]["source"] == "core"


# ── 真的「回報與討論」的 on_panel_error（repo 裡那一份，覆蓋率量得到）──

LOUD = ErrorInfo("ZeroDivisionError", "division by zero", None, None, "Traceback …\n", "module", "吵")


def test_on_panel_error_unpressed_writes_last_error_and_says_it_is_worth_asking(load, home):
    from test_report import make_app
    iplot = load("iplot")
    assert iplot.on_panel_error(make_app(home), LOUD, ["先印一行", "吵：division by zero"], False) is True
    data = json.loads((home / "logs" / "last-error.json").read_text(encoding="utf-8"))
    assert data["kind"] == "ZeroDivisionError" and data["sentence"] == "吵：division by zero"


def test_on_panel_error_skips_its_own_errors(load, home):
    from test_report import make_app
    iplot = load("iplot")
    app = make_app(home)
    own = other(module=app.module.name, file=None, line=None)
    assert iplot.on_panel_error(app, own, ["x"], False) is False
    assert not (home / "logs" / "last-error.json").exists()


def test_on_panel_error_pressed_opens_the_report(load, home, monkeypatch):
    from test_report import make_app
    iplot = load("iplot")
    seen = []
    monkeypatch.setattr(iplot, "on_error", lambda app, error, recent=None: seen.append((error, recent)))
    iplot.on_panel_error(make_app(home), LOUD, ["a"], True)
    assert seen == [(LOUD, ["a"])]


# ── 救援面板（tkinter）：不問要不要回報，取消只說一行（D176）──

def test_tk_cancelling_a_question_is_one_neutral_line_not_an_error(home, monkeypatch):
    pytest.importorskip("tkinter")
    from conftest import new_tk
    probe = new_tk()
    probe.update()
    probe.destroy()
    from ui.tk import Panel

    install_reporter(home, ON_ERROR)
    p = Panel("0.6.2", safe=True)
    try:
        p.attach(Core(home, DEFAULT_CONFIG, p))
        p.report(other(kind="InputCancelled", message=T["input_cancelled"]))
        p.root.update()
        text = p.messages.get("1.0", "end")
        assert T["module_cancelled"].format(module="科學計算") in text
        assert "EOFError" not in text and "InputCancelled" not in text and PANEL_T["report_issue"] not in text
        assert not (home / "logs" / "last-error.json").exists()
        p.report(other(kind="EOFError"))  # 模組自己丟的照舊是錯誤
        p.root.update()
        assert "EOFError" in p.messages.get("1.0", "end")
    finally:
        p.root.update()
        p.root.destroy()


# ── 「回報與討論」0.2.0：報告內容 ──

MAC_HOME = str(Path.home())


def recent_lines():
    user = getpass.getuser()
    return [f"讀 {MAC_HOME}/Desktop/成績/王小明.csv", f"使用者 {user} 按了批改", "寄給 a.b@example.com"]


def test_body_has_recent_messages_after_the_error(load):
    report = load("report")
    text = report.body("x", ["- iPLoT：0.6.2"], "一句話", "Traceback\nKeyError\n", ["第一行", "第二行"])
    assert text.index("### 錯誤") < text.index(report.LOG_HEAD) < text.index("<!-- iPLoT 回報")
    assert "第一行\n第二行" in text


def test_body_without_recent_messages_has_no_section(load):
    report = load("report")
    assert report.LOG_HEAD not in report.body("x", [], "一句話", "tb", [])
    assert report.LOG_HEAD not in report.body("x", [], "一句話", "tb", ["", "  "])


def test_recent_text_limits_lines_and_characters(load):
    report = load("report")
    many = [f"行 {i}" for i in range(100)]
    text = report.recent_text(many)
    assert text.split("\n") == many[-report.LOG_LINES:]
    long = ["x" * 500 for _ in range(30)]
    cut = report.recent_text(long)
    assert len(cut) <= report.LOG_CHARS and set(cut.split("\n")) == {"x" * 500}  # 截在行首，不留半行


def test_recent_messages_are_redacted_home_user_and_email(load, tmp_path, web):
    report = load("report")
    app = make_app(tmp_path / "iPLoT")
    rep = report.from_error(ERR, app, recent_lines())
    assert report.LOG_HEAD in rep.body
    for leak in (MAC_HOME, "王小明", "a.b@example.com"):
        assert leak not in rep.body
    user = getpass.getuser()
    if len(user) >= 3:  # 太短的名字 redact 不自動遮（SHORT_USER）
        assert user not in rep.body.replace("<USER>", "")


def test_report_contains_error_traceback_version_os_python_and_module(load, tmp_path, web):
    report = load("report")
    home = tmp_path / "iPLoT"
    app = make_app(home)
    folder = make_module(home / "modules", "科學計算")
    error = other(file=folder / "iplot.py", traceback_text=f'Traceback\n  File "{folder / "iplot.py"}", line 2\nKeyError\n')
    rep = report.from_error(error, app, ["按了第二個作業"])
    for part in ("### 錯誤", "KeyError", f"- iPLoT：{app.version}", "- 作業系統：", "- Python：", "- 模組：科學計算",
                 report.LOG_HEAD, "按了第二個作業"):
        assert part in rep.body, part


def test_with_doing_replaces_the_placeholder(load):
    report = load("report")
    text = report.body(report.WHAT_ERROR, [], "s", "tb")
    done = report.with_doing(text, "  按了   批改 ")
    assert f"{report.WHAT_HEAD}\n{report.DOING_HEAD}按了 批改" in done and report.WHAT_ERROR not in done
    assert report.with_doing(text, "   ") == text


def test_with_doing_keeps_what_the_user_already_wrote(load):
    report = load("report")
    text = f"{report.WHAT_HEAD}\n我自己寫的\n\n### 環境\n"
    done = report.with_doing(text, "按了批改")
    assert done.startswith(f"{report.WHAT_HEAD}\n{report.DOING_HEAD}按了批改\n我自己寫的")
    assert report.with_doing("沒有標題", "x").startswith(report.WHAT_HEAD)


def test_fit_drops_recent_messages_before_cutting_the_traceback(load):
    report = load("report")
    tb = "Traceback\n" + "\n".join(f"  frame {i}" for i in range(6)) + "\nKeyError\n"
    text = report.body("x", [], "一句話", tb, ["很長的一行 " * 30] * 20)
    u, cut = report.fit("BUG", "[回報] t", text, report.MAX_URL)
    sent = query(u)["body"]
    assert cut and report.LOG_DROPPED in sent
    assert "frame 0" in sent and "frame 5" in sent  # traceback 沒被截
    assert len(u) <= report.MAX_URL


def test_last_error_reads_what_the_panel_wrote(load, home):
    report = load("report")
    lasterror.write(home, ERR, "白話", ["一", "二"])
    error, recent, when = report.last_error(home)
    assert dataclasses.astuple(error) == dataclasses.astuple(ERR) and recent == ["一", "二"] and when


@pytest.mark.parametrize("content", ["", "不是 JSON", "[]", '{"kind": 1}', json.dumps({
    "kind": "K", "message": "m", "file": None, "line": "7", "traceback_text": "", "source": "module", "module": None}),
    json.dumps({"kind": "K", "message": "m", "file": None, "line": None, "traceback_text": "", "source": "亂來",
                "module": None})])
def test_last_error_broken_file_is_none(load, home, content):
    report = load("report")
    (home / "logs").mkdir()
    (home / "logs" / "last-error.json").write_text(content, encoding="utf-8")
    assert report.last_error(home) is None


def test_last_error_missing_is_none(load, home):
    assert load("report").last_error(home) is None


def test_recent_for_only_attaches_the_matching_error(load, home):
    report = load("report")
    lasterror.write(home, ERR, "白話", ["那時候的訊息"])
    assert report.recent_for(home, ERR) == ["那時候的訊息"]
    assert report.recent_for(home, other(kind="ValueError")) == []


# ── 「回報與討論」0.2.0：入口 ──

def test_menu_report_attaches_the_last_error(tmp_path, web):
    home = tmp_path / "iPLoT"
    home.mkdir()
    lasterror.write(home, ERR, "白話", ["那時候的訊息"])
    view = FakeView()
    result, _ = press(home, view, "run")
    assert result.ok, result.error
    title, html, api = next(e[1] for e in view.events if e[0] == "page")
    data = page_data(html)
    assert data["last"].startswith("會附上最近一次的錯誤")
    got = api.start("")
    assert "KeyError" in got["title"] and "那時候的訊息" in got["body"] and "### 錯誤" in got["body"]


def test_menu_report_without_a_last_error_only_has_the_environment(tmp_path, web):
    home = tmp_path / "iPLoT"
    view = FakeView()
    result, _ = press(home, view, "run")
    assert result.ok, result.error
    _, html, api = next(e[1] for e in view.events if e[0] == "page")
    assert page_data(html)["last"] == ""
    got = api.start("")
    assert "### 錯誤" not in got["body"] and "- iPLoT：" in got["body"]


def test_menu_report_survives_a_broken_last_error_file(tmp_path, web):
    home = tmp_path / "iPLoT"
    (home / "logs").mkdir(parents=True)
    (home / "logs" / "last-error.json").write_bytes(b"\xff\xfe\x00")
    view = FakeView()
    result, _ = press(home, view, "run")
    assert result.ok, result.error


def test_on_error_attaches_recent_messages_of_that_error(tmp_path, web):
    home = tmp_path / "iPLoT"
    home.mkdir()
    lasterror.write(home, ERR, "白話", ["那時候的訊息"])
    view = FakeView()
    result, _ = press(home, view, "on_error", ERR)
    assert result.ok, result.error
    _, html, _ = next(e[1] for e in view.events if e[0] == "page")
    assert "那時候的訊息" in page_data(html)["body"]


def test_measure_and_send_put_doing_into_the_report(load, tmp_path, monkeypatch, opened):
    report = load("report")
    rep = report.from_error(ERR, make_app(tmp_path / "iPLoT"))
    api, _ = make_api(load, tmp_path, monkeypatch, rep)
    m = api.measure(rep.title, rep.body, f"讀 {MAC_HOME}/私人/a.txt 的時候")
    assert f"{report.DOING_HEAD}讀 " in m["full"] and MAC_HOME not in m["full"]
    r = api.send(rep.title, rep.body, True, "按了批改")
    assert r["ok"] and f"{report.DOING_HEAD}按了批改" in query(opened[-1])["body"]
    assert api.send(rep.title, rep.body, True, None)["ok"]  # 頁面送來的不是字串：當作沒寫


def test_page_has_doing_copy_and_last(load):
    html = (MODULE / "page.html").read_text(encoding="utf-8")
    for needle in ('id="doing"', 'id="copy"', 'id="last"', '$("doing").value', "複製整份報告"):
        assert needle in html, needle


def test_reporter_version_is_the_changelogs_newest_section(load):
    assert load("report").REPORTER == "0.4.1"
    assert "## [0.3.0]" in (MODULE / "CHANGELOG.md").read_text(encoding="utf-8")


def test_core_logic_is_untouched_by_m9():
    """D150：這一版不動核心邏輯（core/ 除了 text.py），只動 ui/、main.py 與模組；核心邏輯的行數不變（501）。
    體驗打磨 2-02 之後多了 3 行（core/errors.py 的 reason：OSError 變成中文原因），所以現在是 504；2-08 的 InputCancelled 再加 1 行，是 505；2-10（新增模組先寫暫存檔再改名）加 5 行，是 510；審查 S4（OSError 的原文寫進 logs/iplot.log）加 6 行，是 516；0.7.0 的導覽列基礎（app.parent、app.children、scan.parent_of；Core.running 取代 _depth，行數不變，D152）加 12 行，是 528；0.7.1 面板上的改名與移到垃圾桶（`core/modify.py` 新檔 30 行、`Core.rename`／`Core.remove` 33 行，D155）加 63 行，是 591；0.7.2 隨附模組跟著更新（`core/bundled.py` 新檔 104 行，D156）加 104 行，是 695；0.8.0 依角色找模組（providers／call／each、app 的轉接、工作坊模組先問一次）加、改名與刪除搬進「整理」減、隨附同步能裝新加的模組加，D159，是 699；1.0 前的過渡：每按一次另開程序（core/worker.py、core/pipe.py、MIN_API、app.start，D161）加 173 行，是 872；網頁面板搬進 modules/主控面板/（開機程式叫面板的 call_here、面板不 import core 也能用的 describe，D162）加 15 行，是 887；模組不 import 核心、不猜面板（app 的 top_modules、parent_of、children_of、panel、describe，api_version 7）加、照名字找「作業系統」的過渡拿掉減，D164，是 894；1.0 清單的小問題（ROLE_NAMES、paging、app.restart，D166）加 14 行，是 908；1.0 隨附的名單改從雜湊表讀（D169）減 3 行，是 905；0.8 升上來時把沒改過的「打開核心原始碼」移到備份（雜湊表的 .retired，D171）加 15 行，是 920；架構體檢（.good 要畫出模組才記、panel_api 加、沒人用的 history.restore 與 create.template 拿掉，D173、D175）減 1 行，是 919；「這一層、麵包屑」搬進面板（scope、enter、back、all_modules 拿掉，top、children_of 加，api 8，D177）減 16 行，是 903；模組一多也不慢（登記表記住每個 iplot.py 讀出來的資訊、掃描每個資料夾只讀一次目錄、工作程序只拿被跑的那一份 memory，D178）加 45 行，是 948；app.memory 存進模組的 .local/memory.json、只收 JSON（core/memory.py，D181）加 36 行，是 984；每按一次、每次角色被叫記一筆事件到 .local/events/（core/events.py，D182）加 55 行，是 1039；同一個角色好幾個提供者時說用哪一個（D185）加 8 行，是 1047；讓使用者選哪一個負責、選了記住（Core.prefer、_chosen，D186）加 12 行，是 1059；每個模組自己是神經元（core/neuron.py、Core.fire、Config.neurons，D194）加 74 行，是 1133；審查找到的三個洞（記憶裡的怪值、被移走的模組資料夾不建回、不提已經不在的模組，D194）加 10 行，是 1143；第二輪審查（跟面板同一層挑、沒人理的 🎲 也收斂、極端值、jsonl 輪替、一次交接一個，D194）加 11 行，是 1154；第三輪（模組叫起來的不算按下、讀寫出錯記進 logs，D194）加 5 行，是 1159；第四輪（上一顆寫不了不連累這一顆、出錯也把上次的亮光熄掉，D194）加 7 行，是 1166；第五輪（重播紀錄記抽籤前的 eps 與候選、訊號帶資料夾、fire 出什麼錯都不擋按下，D194）加 4 行，是 1170；.local 放 .gitignore（使用軌跡不被 git add 帶走，D194）加 2 行，是 1172；按下失敗時熄掉還亮著的（D194）加 5 行，是 1177；熄燈移進 Core.dark、跟 fire 同一把鎖（D194）加 4 行，是 1181；照按下的順序記連結、不照跑完的順序（D194）加 4 行，是 1185；出了鎖才叫面板、訊號帶序號（D194）加 6 行，是 1191；同一層同名的都不提（D194）加 1 行，是 1192；換不上去時刪掉暫存檔、送訊號抽成 _send（D194）加 5 行，是 1197；工作坊裝來的模組記憶放 iPLoT 自己的 .local/neurons/（D194）加 7 行，是 1204；從工作坊裝來的模組守兩條硬底線（core/guard.py：不能動自己以外的東西、不能偷連外網，NET 公開申報、誘餌、案例，D196）加 134 行，是 1338；本機的代理伺服器不算出口（看它叫代理去連哪，D196）加 17 行，是 1355；審查後（洗不掉、fd 與 sqlite、沒 connect 的 sendto 與查名字、import ctypes 不誤擋、暫存會清、跑完比對，D196）加 81 行，是 1436；第三輪審查（127. 開頭的網域、核心的程式碼要真的是核心的、sqlite 的 ATTACH 與 mode 偽裝、提供者開的執行緒算提供者的、捷徑後面的外來模組、交給角色的網址照申報，D196）加 87 行，是 1523；Python 3.10 開執行緒不發 audit 事件，改在 Thread.start 記下是誰開的（D196）加 5 行，是 1528；第四輪審查（exec 包一層交出去、交出可執行檔與非網頁網址、app.open 這類動作也看、atexit 時的主執行緒、xattr 與 chflags、更多 C 函式庫的繞路、申報整個頂級網域、webbrowser 另外說，D196）加 37 行，是 1565；第五輪審查（不經 Popen 開程序、開伺服器、Windows 直接開程序與改檔、交出去的清單字典與外面路徑、案例與訊息有上限、不靠固定堆疊深度，D196）加 36 行，是 1601；第六輪審查（自己寫 loader 假裝核心、執行緒的記號記在守門這裡、沒有主機名的網址、Windows 細的寫入權限、被灌爆之後才拆守門、暫存檔留到下次才清，D196）加 15 行，是 1616；考題庫找到程序結束時才被擋會讓工作程序卡著不結束（跑完之後只記不說，D196）加 1 行，是 1617；第七輪審查（交出去的長文字不弄壞呼叫、相對與 ~ 開頭的路徑、sendmsg 與 sendfile 也看誘餌，D196）加 11 行，是 1628；第八輪審查（不准刪 .origin、改自己的 iplot.py 或整個資料夾，帶 dir_fd 的 os.open 照它真正指的位置看，選的地方與查到的位址另記一本帳，D196）加 28 行，是 1656；第九輪審查（相對路徑照目前資料夾算、底下任何一層的 iplot.py 與 .origin、瀏覽器讀法不同的網址、拆開送的誘餌與代理要求、壞掉的申報形狀、還在跑的暫存不清，D196）加 25 行，是 1681；第十輪審查（SOCKS5 IPv6、只記自己查的申報主機的位址、TLS 的主機名、sqlite 回呼換不掉與載入擴充、自己帶來的原生程式庫、交給角色只准可以複製的值、交回主程序的只收自己的、NET 帶型別標註、不知道在不在的暫存等一個禮拜，D196）加 52 行，是 1733；第十輪之後（換掉的函式登記在一處給封條比、TLS 主機名的位置、SOCKS5 先送的問候、交出去的程式另外說，D196）加 6 行，是 1739；第十一輪（綁 localhost、申報尾端的點、同一包的兄弟模組替它做的也守，D196）加 11 行，是 1750；只有名字的程式庫照系統的路徑找（Windows 上 import ctypes 誤擋，D196）加 5 行，是 1755；第十二輪（sendmsg 的產生器、問主程序的那條路也封、交回的事件照核心的形狀收、清暫存不跟捷徑走、外來的判斷只有一份，D196）加 19 行，是 1774；每一種被擋的第一筆不受上限（D196）加 2 行，是 1776；第十三輪（dlsym 本身也擋、AF_UNIX 只准連自己的、相對的捷徑目標照連結所在的資料夾、工作程序拿掉真的金鑰、只讀的 open 不走堆疊，D196）加 9 行，是 1785；審查（PR #57：從工作坊裝來的現開、開的時候就不給真的金鑰，AF_UNIX 的 sendto 與抽象名字，Path 物件的捷徑目標，D196）加 2 行，是 1787；第二次（名字不像、值帶帳密的環境變數也不給，D196）加 6 行，是 1793；第三次（讀別的程序的 /proc 環境、bytes-like 的 AF_UNIX 位址與 sendmsg、sysctl 這類讀別的程序的 C 函式，D196）加 12 行，是 1805；第四次（Path 物件、帶 dir_fd 讀 /proc、只在 Linux 看，D196）加 5 行，是 1810；第五次（/ 與 /proc 底下的資料夾都不給開成 fd、.. 爬上去再進 proc 的擋，猜檔名的規則拿掉免得誤擋，D196）加 2 行，是 1812；每顆自己的傾向（越久沒被用越想被用、常被用的鐘點、舊連結減半，D198）加 29 行，是 1841；審查找到的三處（鄰居讀不了不連累這一顆、還沒想法不問鄰居、有記憶就每次都記、減半不丟剛學的，D198）加 8 行，是 1849；第二輪（未來的 seen 不卡住、「有沒有想法」只在 neuron.ready 算一次，D198）加 2 行，是 1851；亮的只挑走過的、骰子只從沒亮的抽（審查找到同一顆亮兩次，D198）加 1 行，是 1852；一天的秒數寫成 DAY（D198）加 1 行，是 1853；減半寫成同一套（halve 可以留住剛記上的那一個，D198 審查）加 1 行，是 1854；鐘點數與時間上限寫成常數（HOURS、SEEN_MAX，D198 審查）加 1 行，是 1855；那句話掛在它提的那一顆（says）交給面板、沒有 signal 的面板照舊說話，拆開寫清楚（D200 審查）加 6 行，是 1861；主程序與工作程序之間的管道換成 JSON、只認得列出來的幾種（core/pipe.py，更新後還沒重新啟動的過渡在 core/oldpipe.py，D201）加 133 行，是 1994。"""
    from test_budget import core_logic
    assert sum(core_logic().values()) == 1994



# ── 學生作業的錯誤不自動問（D150 修訂）──

HK_TK = MODULE.parent / "科學計算" / "hk_tk.py"


def course_tree(home, student_src="import hk_page\nscore = 1 / 0\n"):
    """照「科學計算」收作業放出來的樣子：<課程>/HK5/<學生>/ 裡是學生的 iplot.py 與殼 hk_page.py（新格式），
    課程資料夾有 hk_tk.py（用真的那一份）。回 (課程, 學生資料夾)。"""
    course = home / "modules" / "科學計算"
    course.mkdir(parents=True)
    shutil.copy2(HK_TK, course / "hk_tk.py")
    make_module(course, "HK5", "def run(app):\n    pass\n")
    student = make_module(course / "HK5", "王小明_B11201234", student_src)
    (student / "hk_page.py").write_text("def boom():\n    raise RuntimeError('殼壞了')\n", encoding="utf-8")
    return course, student


def run_error(home, folder, level="child"):
    from core.runner import run_module
    from core.scan import module_info

    error = run_module(module_info(folder, (home / "modules").resolve(), level), FakeApp(home)).error
    assert error is not None
    return error


def test_student_homework_error_is_not_offered(home):
    _, student = course_tree(home)
    error = run_error(home, student)
    assert error.kind == "ZeroDivisionError" and error.file == student / "iplot.py"
    assert lasterror.student_homework(error)
    assert not lasterror.worth_reporting(error, REPORT_MODULE)


def test_student_syntax_error_is_not_offered(home):
    _, student = course_tree(home, "import hk_page\ndef compute(case:\n")
    error = run_error(home, student)
    assert error.kind == "SyntaxError" and lasterror.student_homework(error)


def test_student_error_in_a_library_call_is_still_the_students(home):
    # 學生把 json.loads 用錯：traceback 最後一格在標準庫裡，模組資料夾裡最內層的那一格是學生的檔
    _, student = course_tree(home, "import hk_page\nimport json\njson.loads('{')\n")
    error = run_error(home, student)
    assert error.kind == "JSONDecodeError" and lasterror.student_homework(error)


def test_error_in_the_shell_next_to_the_student_is_offered(home):
    # 殼 hk_page.py 是 iPLoT 這邊的程式：它壞了照常問
    _, student = course_tree(home, "import hk_page\nhk_page.boom()\n")
    error = run_error(home, student)
    assert error.file == student / "hk_page.py"
    assert not lasterror.student_homework(error) and lasterror.worth_reporting(error, REPORT_MODULE)


def test_old_format_student_folder_is_offered(home):
    # 舊格式的學生資料夾：iplot.py 是 iPLoT 寫的墊片（學生的 HKn.txt 在另開的程序裡跑），墊片壞了是 iPLoT 的事
    course, student = course_tree(home, "raise RuntimeError('墊片壞了')\n")
    (student / "hk_page.py").unlink()
    (student / "t2026fscSpace").mkdir()
    (student / "t2026fscSpace" / "HK5.txt").write_text("def HK5():\n    LF_subWIN\n", encoding="utf-8")
    error = run_error(home, student)
    assert not lasterror.student_homework(error) and lasterror.worth_reporting(error, REPORT_MODULE)


def test_same_shape_outside_a_course_is_offered(home):
    # 沒有 hk_tk.py 的上上層：不是科學計算的課，只是長得像
    folder = make_module(make_module(home / "modules", "別的", "def run(app):\n    pass\n"), "子", "x = 1 / 0\n")
    (folder / "hk_page.py").write_text("", encoding="utf-8")
    assert not lasterror.student_homework(run_error(home, folder))


def test_course_and_hk_level_errors_are_offered(home):
    course, _ = course_tree(home)
    (course / "HK5" / "iplot.py").write_text("x = 1 / 0\n", encoding="utf-8")  # 老師那一層（HKn 的墊片）
    assert not lasterror.student_homework(run_error(home, course / "HK5"))
    (course / "iplot.py").write_text("x = 1 / 0\n", encoding="utf-8")
    assert not lasterror.student_homework(run_error(home, course, "here"))


def test_core_and_config_errors_are_never_student_homework():
    assert not lasterror.student_homework(other(source="core", module=None))
    assert not lasterror.student_homework(other(file=None))


def test_symlinked_student_folder_is_offered(home, tmp_path):
    _, student = course_tree(home)
    link = student.parent / "連結"
    try:
        link.symlink_to(student, target_is_directory=True)
    except OSError:
        pytest.skip("這台不能建符號連結")
    error = other(file=link / "iplot.py", module="連結")
    assert not lasterror.student_homework(error)


def test_student_rule_matches_science_courses_own(home, load):
    """照「科學計算」自己的判斷（hk_tk._is_student、_is_new_folder、course_root）：同一棵樹上說法一樣。"""
    course, student = course_tree(home)
    spec = importlib.util.spec_from_file_location("hk_tk_for_test", HK_TK)
    hk_tk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hk_tk)
    assert hk_tk._is_student(student, "HK5") and hk_tk._is_new_folder(student)
    assert hk_tk.course_root(student) == course.resolve()
    assert lasterror.student_homework(run_error(home, student))


def test_student_error_is_not_worth_reporting_so_it_is_not_written_as_the_last_error(home):
    _, student = course_tree(home)
    assert not lasterror.worth_reporting(run_error(home, student), REPORT_MODULE)  # 提供者看了不值得就不寫
    lasterror.write(home, ERR, "白話", ["原本那一筆"])
    assert json.loads((home / "logs" / "last-error.json").read_text(encoding="utf-8"))["recent"] == ["原本那一筆"]


def test_web_student_error_keeps_the_button_but_does_not_ask(live, home):
    from core.scan import module_info

    panel, window = live
    install_reporter(home, ON_ERROR)
    _, student = course_tree(home)
    info = module_info(student, (home / "modules").resolve(), "child")
    panel.submit(lambda: panel.press(panel.core, info))
    panel.wait()
    until(lambda: window.calls("report") and not panel.core.running)  # 按下與交給提供者看一眼都在自己的執行緒
    row = window.calls("report")[-1][0]
    assert row["kind"] == "ZeroDivisionError" and row["reportable"]  # 「回報這個問題」照樣在
    assert not offers(window)
    bridge = window.kw["js_api"]
    bridge.report_error(row["id"])  # 按那一列的鈕：照樣交給提供者
    panel.wait()
    until(lambda: (home / "got.txt").is_file() and not panel.core.running)  # 還在跑的話，下面 crash 的重掃會延後
    assert (home / "got.txt").read_text() == "ZeroDivisionError\n"
    crash(panel, home)  # iPLoT 這邊的模組出錯：照常問
    answer_offer(panel, window, {"report": False, "mute": False})
    assert len(offers(window)) == 1
