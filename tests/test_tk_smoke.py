"""有顯示器才跑：真的建 Panel，按按鈕，看訊息區。"""

import dataclasses
import gc
import os
import shutil
import sys
from pathlib import Path

import pytest
from conftest import make_module, new_tk

tkinter = pytest.importorskip("tkinter")
_probe = new_tk(module_level=True)  # 只有 Linux 沒有顯示器才整個檔跳過；其他 TclError 照原本的訊息失敗
_probe.update()  # macOS 的 Tk 9.0：沒跑過事件迴圈就 destroy 的視窗，會讓之後的事件迴圈當掉（SIGTRAP）
_probe.destroy()

from core.core import Core  # noqa: E402
from core.text import T  # noqa: E402
from core.types import DEFAULT_CONFIG, ErrorInfo  # noqa: E402
from ui.tk import Panel  # noqa: E402


def close(root):
    """先跑一次事件迴圈再 destroy，理由同上面的 _probe。"""
    root.update()
    root.destroy()


@pytest.fixture
def panel():
    p = Panel("9.9", safe=False)
    yield p
    close(p.root)


def started(home, panel, config=DEFAULT_CONFIG):
    core = Core(home, config, panel)
    panel.attach(core)
    core.rescan()
    panel.root.update()
    return core


def widgets(parent, kind):
    for w in parent.winfo_children():
        if isinstance(w, kind):
            yield w
        yield from widgets(w, kind)


def button(parent, text):
    return next(b for b in widgets(parent, tkinter.Button) if b.cget("text") == text)


def messages(panel):
    return panel.messages.get("1.0", "end")


def test_panel_shows_buttons_and_runs(home, panel):
    make_module(home / "modules", "A", "def run(app):\n    print('hi')\n")
    started(home, panel)
    b = button(panel.body, "A")
    assert b.cget("fg") == "blue"
    b.invoke()
    assert "hi" in messages(panel) and "完成（" in messages(panel)


def test_panel_reports_error_with_open_button(home, panel):
    make_module(home / "modules", "A", "def run(app):\n    x = 1\n    1/0\n")
    started(home, panel)
    button(panel.body, "A").invoke()
    panel.root.update()
    assert "第 3 行" in messages(panel)
    assert button(panel.messages, T["open_file"]).winfo_ismapped()


def test_panel_title_safe_mode():
    p = Panel("9.9", safe=True)
    try:
        assert p.root.title() == "iPLoT v9.9（安全模式）"
    finally:
        close(p.root)


def test_unreadable_root_has_note_and_no_plus(home, panel):
    started(home, panel, dataclasses.replace(DEFAULT_CONFIG, roots=("modules", "/nonexistent")))
    labels = [w.cget("text") for w in widgets(panel.body, tkinter.Label)]
    assert T["empty_group"] in labels and any("/nonexistent" in t for t in labels)
    assert [b.cget("text") for b in widgets(panel.body, tkinter.Button)].count("＋") == 1


def test_missing_modules_folder_still_gets_plus_and_create_builds_it(home, panel):
    """modules/ 被刪掉：「這一層」有 note 也要有 ＋，按了建得出模組（create 會一併建立 modules/）。"""
    shutil.rmtree(home / "modules")
    core = started(home, panel)
    assert [b.cget("text") for b in widgets(panel.body, tkinter.Button)].count("＋") == 2
    folder = core.create((home / "modules").resolve(), "第一個")
    assert folder is not None and (folder / "iplot.py").is_file()


def test_report_keeps_plain_sentence_at_the_end(home, panel):
    make_module(home / "modules", "A", "def run(app):\n    x = 1\n    1/0\n")
    started(home, panel)
    button(panel.body, "A").invoke()
    panel.root.update()
    tail = panel.messages.get("end-3l", "end")  # see("end") 之後看得到的是最後幾行
    assert "模組『A』第 3 行出錯" in tail
    assert "Traceback" not in tail


def test_enter_child_breadcrumb_and_warning_mark(home, panel):
    make_module(make_module(home / "modules", "A"), "C")
    make_module(home / "modules", "Bad", "def run(app)\n    pass\n")
    started(home, panel)
    assert button(panel.body, "⚠ Bad")
    button(panel.body, "▸").invoke()
    panel.root.update()
    assert [b.cget("text") for b in widgets(panel.crumbs, tkinter.Button)] == ["iPLoT", "A"]
    assert button(panel.body, "C")
    button(panel.crumbs, "iPLoT").invoke()
    panel.root.update()
    assert [b.cget("text") for b in widgets(panel.crumbs, tkinter.Button)] == ["iPLoT"]
    assert button(panel.body, "A") and button(panel.body, "⚠ Bad")


def test_a_deleted_layer_falls_back_to_the_top(home, panel):
    """D177：救援面板自己記在哪一層；那個資料夾被刪掉，重掃時退回最上層，不報錯。"""
    import shutil
    make_module(make_module(home / "modules", "A"), "C")
    core = started(home, panel)
    button(panel.body, "▸").invoke()
    panel.root.update()
    assert [m.name for m in panel.stack] == ["A"]
    shutil.rmtree(home / "modules" / "A")
    core.rescan()
    panel.root.update()
    assert panel.stack == [] and [b.cget("text") for b in widgets(panel.crumbs, tkinter.Button)] == ["iPLoT"]


def test_open_file_button_uses_core_action(home, panel, monkeypatch):
    started(home, panel)
    seen = []
    monkeypatch.setattr(panel.core, "action", lambda name, *a: seen.append((name, *a)))
    panel.report(ErrorInfo("NameError", "x", Path("/m/iplot.py"), 7, "", "module", "m"))
    [opener] = [panel.messages.nametowidget(n) for n in panel.messages.window_names()]
    opener.invoke()
    assert seen == [("edit", Path("/m/iplot.py"), panel.core.config.editor, 7)]


REPORTER_SRC = ('PROVIDES = {"panel.error": "got"}\n\ndef run(app):\n    pass\n\n'
                "def got(app, error, recent, pressed):\n    app.log('不該被叫到')\n    return True\n")
MENU_SRC = ('PROVIDES = {"menu.module": "items"}\n\ndef run(app):\n    pass\n\n'
            "def items(app, info):\n    app.log('不該被叫到')\n    return [('多一項', 'run')]\n")


def embedded(panel):
    """訊息區裡的鈕，照畫面上的順序（window_names() 不是這個順序）。"""
    return [panel.messages.nametowidget(v).cget("text") for _, v, _ in panel.messages.dump("1.0", "end", window=True)]


def test_the_rescue_panel_has_no_report_button_and_no_right_click_menu(home, panel):
    """D176：救援面板只列模組、按一下就跑。有模組提供 panel.error、menu.module 也不問它們：那是網頁面板的事。"""
    make_module(home / "modules", "回報", REPORTER_SRC)
    make_module(home / "modules", "選單", MENU_SRC)
    make_module(home / "modules", "A", "def run(app):\n    1/0\n")
    core = started(home, panel)
    [a] = [m for g in core.top() for m in g.modules if m.title == "A"]
    core.press(a)
    panel.root.update()
    assert embedded(panel) == [T["open_file"]]
    assert list(widgets(button(panel.body, "A"), tkinter.Menu)) == []
    assert "不該被叫到" not in messages(panel)


def test_confirm_uses_messagebox(panel, monkeypatch):
    seen = []
    monkeypatch.setattr("tkinter.messagebox.askokcancel",
                        lambda title, prompt, **kw: seen.append((title, prompt, kw)) or False)
    assert panel.confirm("q") is False
    assert seen == [("iPLoT v9.9", "q", {"parent": panel.root})]


def test_attach_sends_callback_errors_to_core(home, panel):
    core = started(home, panel)
    assert panel.root.report_callback_exception == core.report_internal


def test_panel_has_no_window_attribute(panel):
    assert not hasattr(panel, "window") and panel.root.winfo_exists()


def test_run_tk_writes_note_then_config_error(home, monkeypatch):
    """main.run_tk：後備面板先把「為什麼是這個面板」寫進訊息區，再回報 config.py 的錯。"""
    from test_main import load_main

    made = []
    monkeypatch.setattr(Panel, "mainloop", lambda self: made.append(self))
    error = ErrorInfo("SyntaxError", "x", home / "config.py", 1, "", "config", None)
    load_main().run_tk(home, DEFAULT_CONFIG, error, True, note="先說原因")
    [p] = made
    try:
        text = messages(p)
        assert text.index("先說原因") < text.index(T["config_error"].format(message="x"))
        assert p.root.title().endswith(T["safe_mode"]) and p.core.safe
    finally:
        close(p.root)
        del made[:], p
        gc.collect()  # 面板有循環參照：在這條執行緒收掉，不要留到別的測試的工作執行緒才收（Tcl 會抱怨）


def test_page_logs_unsupported(home, panel):
    """安全模式的 tk 面板沒有頁面：page 在訊息區記一行就回來，不開視窗、不丟例外。"""
    started(home, panel)
    assert panel.page("工作坊", "<p>hi</p>", object()) is None
    assert T["page_unsupported"] in messages(panel)


def test_restart_ends_the_loop_and_reexecs_with_the_same_arguments(home, panel, monkeypatch):
    """app.restart（D166）：安全模式開的，重新啟動之後還是安全模式（啟動參數照舊）。"""
    started(home, panel)
    seen = []
    monkeypatch.setattr(sys, "argv", ["main.py", "--safe"])
    monkeypatch.setattr(os, "execv", lambda exe, argv: seen.append((os.getcwd(), argv)))
    monkeypatch.chdir(home.parent)
    panel.root.after(10, panel.restart)
    panel.mainloop()
    assert seen == [(str(home), [sys.executable, str(home / "main.py"), "--safe"])]
