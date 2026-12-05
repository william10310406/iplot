"""工作坊模組「Lean」（modules/Lean）：按下去打開 Lean 實數遊戲。
不連網（urlopen 換成替身）、不開瀏覽器（webbrowser.open 換成替身）。"""

import http.client
import importlib.util
import io
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import pytest
from conftest import FakeApp

from core.meta import read_meta

MODULE = Path(__file__).resolve().parents[1] / "modules" / "Lean"
GAME = "https://adam.math.hhu.de/#/g/william10310406/reals-game"


@pytest.fixture
def lean(monkeypatch):
    """把 modules/Lean/iplot.py 當一般模組載入（不寫 .pyc）。"""
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location("lean_iplot", MODULE / "iplot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return b"<"


@pytest.fixture
def online(monkeypatch):
    """連得上：urlopen 回一個假的回應，記下開過的網址。"""
    urls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, **k: urls.append(url) or _Response())
    return urls


@pytest.fixture(autouse=True)
def opened(monkeypatch):
    """不開真的瀏覽器：記下網址、回 True。"""
    calls = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: calls.append(url) or True)
    return calls


def test_meta_is_chinese_with_an_icon():
    m = read_meta(MODULE / "iplot.py")
    assert m.icon == "📐"
    assert m.description.startswith("Lean 實數遊戲") and "不用安裝" in m.description


def test_changelog_has_the_0_1_0_section_with_a_first_paragraph_under_the_newest_one():
    text = (MODULE / "CHANGELOG.md").read_text(encoding="utf-8")
    text = text.replace("## [Unreleased]", "## [-]")  # 體驗打磨加的「未發佈」不算版本（tools/publish.py 的 latest() 也略過它）
    assert text[text.index("## [0"):].startswith("## [0.2.0] - 2026-12-04\n\n")  # 最新的一節：publish.py 取它的版本號
    top = text[text.index("## [0.1.0]"):]
    assert top.startswith("## [0.1.0] - 2026-11-10\n\n")
    first = top.split("\n\n")[1]
    assert "Lean 實數遊戲" in first and "需要網路" in first and "瀏覽器" in first


def test_press_says_what_it_is_then_opens_the_browser_once(lean, online, opened, tmp_path):
    app = FakeApp(tmp_path)
    lean.run(app)
    assert online == [lean.CHECK_URL]
    assert opened == [GAME]
    assert app.logs == [lean.INTRO, lean.OPENED]
    intro = app.logs[0]
    assert "需要網路" in intro and "不用安裝" in intro and "進度存在" in intro and "瀏覽器" in intro


def test_never_opens_a_page_of_its_own(lean, online, tmp_path):
    app = FakeApp(tmp_path)
    lean.run(app)
    assert app.pages == []
    assert not hasattr(lean, "Api") and not hasattr(lean, "page")


@pytest.mark.parametrize("trouble", [
    urllib.error.URLError("nodename nor servname provided"),
    TimeoutError("timed out"),
    ConnectionResetError(54, "Connection reset by peer"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
])
def test_unreachable_server_is_one_sentence_and_opens_nothing(lean, opened, monkeypatch, tmp_path, trouble):
    def boom(url, **k):
        raise trouble
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    app = FakeApp(tmp_path)
    lean.run(app)  # 不丟例外
    assert app.pages == [] and opened == []
    assert app.logs[0] == lean.INTRO
    assert len(app.logs) == 2 and app.logs[1].startswith("連不上 adam.math.hhu.de（") and "再按一次" in app.logs[1]
    assert "Traceback" not in app.logs[1]


def test_browser_that_cannot_open_gives_the_url_to_copy(lean, monkeypatch):
    def fail(url, *a, **k):
        raise webbrowser.Error("could not locate runnable browser")
    monkeypatch.setattr(webbrowser, "open", fail)
    assert lean.open_browser() == lean.NOT_OPENED.format(url=GAME)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: False)
    assert GAME in lean.open_browser()


def test_module_has_no_page_and_loads_nothing_external(lean):
    source = (MODULE / "iplot.py").read_text(encoding="utf-8")
    assert "app.page" not in source and "<html" not in source
    assert re.findall(r"https?://[^\s\"'<>]+", source).count(GAME) == 1


@pytest.mark.parametrize("trouble, plain", [
    (urllib.error.URLError("nodename nor servname provided"), "沒有網路"),
    (TimeoutError("timed out"), "逾時"),
    (urllib.error.URLError(TimeoutError("timed out")), "逾時"),
    (urllib.error.HTTPError("https://x", 503, "Service Unavailable", {}, None), "503"),
    (__import__("ssl").SSLCertVerificationError("certificate verify failed"), "憑證"),
    (urllib.error.URLError(__import__("ssl").SSLError("bad")), "憑證"),
    (ConnectionResetError(54, "Connection reset by peer"), "沒有網路"),
    (http.client.RemoteDisconnected("Remote end closed connection without response"), "沒有網路"),
])
def test_the_reason_is_plain_chinese_never_pythons_english(lean, monkeypatch, tmp_path, trouble, plain):
    """體驗 8e-01：「連不上 adam.math.hhu.de（…）」括號裡是中文原因。"""
    def boom(url, **k):
        raise trouble
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    app = FakeApp(tmp_path)
    lean.run(app)
    reason = app.logs[1].split("（", 1)[1].split("），", 1)[0]
    assert plain in reason and not re.search("[A-Za-z]{4,}", reason) and "Error" not in app.logs[1]


def _http_error(code: int, body: bytes = b""):
    """urlopen 的替身：伺服器回 code。"""
    def boom(url, **k):
        raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(body))
    return boom


def _not_found(body: bytes):
    return _http_error(404, body)


def test_game_wiped_from_the_server_opens_the_import_page_and_says_how(lean, opened, monkeypatch, tmp_path):
    """2026-12-03：adam.math.hhu.de 改版把匯入的遊戲清掉，按下去只看到英文 404。現在先問遊戲在不在。"""
    monkeypatch.setattr(urllib.request, "urlopen", _not_found(b'{"error":"Game not found"}'))
    app = FakeApp(tmp_path)
    lean.run(app)
    assert opened == [lean.IMPORT_URL]  # 不開那個會 404 的遊戲頁
    assert app.logs == [lean.INTRO, lean.MISSING]
    how = app.logs[1]
    assert "william10310406" in how and "reals-game" in how and "Start import" in how and "再按一次" in how


def test_game_wiped_and_no_browser_gives_the_import_url(lean, monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", _not_found(b'{"error":"Game not found"}'))
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: False)
    app = FakeApp(tmp_path)
    lean.run(app)
    assert lean.IMPORT_URL in app.logs[1] and "Start import" in app.logs[1]


def test_a_404_we_do_not_recognise_still_opens_the_game(lean, opened, monkeypatch, tmp_path):
    """伺服器哪天又換了網址（404 但不是「Game not found」）：看不出來就照舊打開，不把人擋住。"""
    monkeypatch.setattr(urllib.request, "urlopen", _not_found(b"<pre>Cannot GET /api/data/x</pre>"))
    app = FakeApp(tmp_path)
    lean.run(app)
    assert opened == [GAME]
    assert app.logs == [lean.INTRO, lean.OPENED]


def test_asks_the_server_about_this_very_game(lean):
    assert lean.CHECK_URL == "https://adam.math.hhu.de/api/data/william10310406/reals-game/game"
    assert lean.IMPORT_URL == "https://adam.math.hhu.de/import"


class _AppWithOs(FakeApp):
    """有作業系統模組的 app：os.open 交給它，記下交了什麼。"""

    def __init__(self, home):
        super().__init__(home)
        self.calls = []

    def providers(self, role):
        return ("作業系統",) if role == "os.open" else ()

    def call(self, role, *args):
        self.calls.append((role, *args))


def test_with_the_os_module_the_game_is_opened_through_os_open_not_webbrowser(lean, online, opened, tmp_path):
    """從工作坊裝來的模組自己另開程序（webbrowser 會）會被守門擋（D196）：有 os.open 就交給它。"""
    app = _AppWithOs(tmp_path)
    lean.run(app)
    assert app.calls == [("os.open", GAME)] and opened == []
    assert app.logs == [lean.INTRO, lean.OPENED]


def test_with_the_os_module_the_import_page_goes_through_os_open_too(lean, opened, monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", _not_found(b'{"error":"Game not found"}'))
    app = _AppWithOs(tmp_path)
    lean.run(app)
    assert app.calls == [("os.open", lean.IMPORT_URL)] and opened == []
    assert app.logs == [lean.INTRO, lean.MISSING]


def test_declares_the_one_host_it_talks_to(lean):
    """守門（D196）只准連申報的主機：問遊戲在不在、打開的網頁都在 adam.math.hhu.de。"""
    assert set(lean.NET) == {"adam.math.hhu.de"}
    assert "os.open" in lean.NEEDS
    for url in (GAME, lean.CHECK_URL, lean.IMPORT_URL):
        assert urllib.parse.urlsplit(url).hostname == "adam.math.hhu.de"


def test_os_module_that_fails_gives_the_url_to_copy_not_a_traceback(lean, online, opened, tmp_path):
    class Broken(_AppWithOs):
        def call(self, role, *args):
            raise PermissionError("blocked")
    app = Broken(tmp_path)
    lean.run(app)
    assert opened == []
    assert app.logs == [lean.INTRO, lean.NOT_OPENED.format(url=GAME)]


@pytest.mark.parametrize("code", [403, 405, 410, 429])
def test_other_4xx_still_opens_the_game(lean, opened, monkeypatch, tmp_path, code):
    """問的是 API：伺服器改網址或限流回 4xx 時，連得上就不說「連不上」，照舊打開遊戲。"""
    monkeypatch.setattr(urllib.request, "urlopen", _http_error(code))
    app = FakeApp(tmp_path)
    lean.run(app)
    assert opened == [GAME] and app.logs == [lean.INTRO, lean.OPENED]
