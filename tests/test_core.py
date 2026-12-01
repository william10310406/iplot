import errno
import os
import unicodedata
from pathlib import Path

import pytest
from conftest import make_module

from core import history
from core.core import Core
from core.text import T
from core.types import DEFAULT_CONFIG


def started(home, view, **kw):
    c = Core(home, DEFAULT_CONFIG, view, **kw)
    c.rescan()
    return c


def find(c, name):
    return next(m for g in c.top() for m in g.modules if m.name == name)


SYS = "作業系統"
FAKE_OS = ('PROVIDES = {"os.open": "open", "os.edit": "edit"}\n\n'
           'def open(app, path):\n    print("opened", path)\n    return "ok"\n\n'
           'def edit(app, path, editor, line):\n    print("edit", path.name, editor, line)\n')


def test_rescan_shows_two_groups(home, view):
    started(home, view)
    assert [g.level for g in view.shows[-1]] == ["here", "parent"]


def test_press_runs_and_logs_done(home, view):
    make_module(home / "modules", "A")
    c = started(home, view)
    assert c.press(find(c, "A")).ok
    assert "完成（" in view.logs[-1]


def test_press_logs_output(home, view):
    make_module(home / "modules", "A", "def run(app):\n    print('hi')\n")
    c = started(home, view)
    c.press(find(c, "A"))
    assert "hi" in view.logs


def test_press_error_reports(home, view):
    make_module(home / "modules", "A", "def run(app):\n    x = 1\n    1/0\n")
    c = started(home, view)
    c.press(find(c, "A"))
    assert view.reports[0].line == 3


def test_press_snapshots_before_run(home, view):
    src = "def run(app):\n    open(__file__, 'w').write('changed')\n"
    folder = make_module(home / "modules", "A", src)
    c = started(home, view)
    c.press(find(c, "A"))
    [snap] = (folder / ".history").glob("*.py")
    assert snap.read_text(encoding="utf-8") == src


def test_run_by_name_nfd(home, view):
    nfc = "開工ガイド"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfd != nfc
    make_module(home / "modules", nfd)
    make_module(home / "modules", "B", f"def run(app):\n    app.run({nfc!r})\n    app.run({nfd!r})\n")
    c = started(home, view)
    assert c.press(find(c, "B")).ok
    assert view.logs.count("ok") == 2


def test_run_by_name_ambiguous_raises(home, view):
    here, parent = make_module(home / "modules", "A"), make_module(home.parent, "A")
    c = started(home, view)
    with pytest.raises(LookupError) as ei:
        c.run_by_name("A")
    assert str(here.resolve()) in str(ei.value) and str(parent.resolve()) in str(ei.value)


def test_running_is_the_stack_of_modules_being_pressed(home, view):
    """D152：正在執行的模組，最裡面的在最後；app.page 被呼叫時 running[-1] 就是開頁面的那一個。"""
    make_module(home / "modules", "A", "def run(app):\n    app.log('A:%s' % [m.name for m in app._core.running])\n"
                                       "    app.run('B')\n    app.log('A後:%s' % [m.name for m in app._core.running])\n")
    make_module(home / "modules", "B", "def run(app):\n    app.log('B:%s' % [m.name for m in app._core.running])\n")
    c = started(home, view)
    assert c.running == []
    c.press(find(c, "A"))
    assert [t for t in view.logs if t[:2] in ("A:", "B:", "A後")] == ["A:['A']", "B:['A', 'B']", "A後:['A']"]
    assert c.running == []


def test_running_is_empty_again_after_an_error(home, view):
    make_module(home / "modules", "A", "def run(app):\n    1/0\n")
    c = started(home, view)
    c.press(find(c, "A"))
    assert c.running == [] and view.reports


def test_rescan_waits_for_the_outermost_module_to_finish(home, view):
    make_module(home / "modules", "A", "def run(app):\n    app.run('B')\n    app.log('A還在跑')\n")
    make_module(home / "modules", "B", "def run(app):\n    app.rescan()\n")
    c = started(home, view)
    view.events.clear()
    c.press(find(c, "A"))
    assert [e[0] for e in view.events].count("show") == 1 and view.events[-1][0] == "show"


def test_rescan_deferred_while_busy(home, view):
    make_module(home / "modules", "A", "def run(app):\n    app.rescan()\n    app.log('after')\n")
    c = started(home, view)
    view.events.clear()
    c.press(find(c, "A"))
    kinds = [e[1] if e[0] == "log" else e[0] for e in view.events]
    assert kinds[0] == "after" and kinds.count("show") == 1 and kinds[-1] == "show"


def test_children_of_reads_the_next_level_and_the_core_keeps_no_layer(home, view):
    """面板停在哪一層由面板自己記（D177）：核心只回答「這個模組底下有什麼」，重掃永遠交出最上層。"""
    make_module(make_module(home / "modules", "A"), "C")
    c = started(home, view)
    a = find(c, "A")
    assert [m.name for m in c.children_of(a)] == ["C"] and c.children_of(a)[0].level == "child"
    c.rescan()
    assert len(view.shows[-1]) == 2 and not hasattr(c, "scope")


def test_create_bad_name_logs(home, view):
    c = started(home, view)
    assert c.create(home / "modules", "a/b") is None
    assert view.logs[-1] == T["bad_name"]


def test_report_internal_writes_log_and_view(home, view):
    c = started(home, view)
    with pytest.raises(RuntimeError) as ei:
        raise RuntimeError("壞了")
    c.report_internal(ei.type, ei.value, ei.tb)
    assert "RuntimeError: 壞了" in (home / "logs" / "iplot.log").read_text(encoding="utf-8")
    assert view.reports[-1].source == "core"


def test_safe_only_modules(home, view):
    c = started(home, view, safe=True)
    assert [g.level for g in c.top()] == ["here"]


def test_create_in_missing_root_builds_it(home, view):
    """D119：根目錄不存在（modules/ 被刪掉）就一併建立。"""
    c = started(home, view)
    folder = c.create(home / "nope", "A")
    assert folder == home / "nope" / "A" and (folder / "iplot.py").is_file()


def test_create_where_the_parent_is_a_file_logs(home, view):
    c = started(home, view)
    (home / "檔").write_text("x", encoding="utf-8")
    assert c.create(home / "檔", "A") is None
    assert view.logs[-1].startswith(f"無法在 {home / '檔'} 建立模組")


def test_snapshot_failure_still_runs_and_rescans(home, view, monkeypatch):
    make_module(home / "modules", "A")
    c = started(home, view)

    def boom(*args):
        raise PermissionError("唯讀")

    monkeypatch.setattr(history, "snapshot", boom)
    assert c.press(find(c, "A")).ok
    assert any(line.startswith("無法存上一版") for line in view.logs)
    shown = len(view.shows)
    c.rescan()
    assert len(view.shows) == shown + 1


def test_press_logs_output_before_reporting_error(home, view):
    make_module(home / "modules", "A", "def run(app):\n    print('before')\n    1/0\n")
    c = started(home, view)
    view.events.clear()
    c.press(find(c, "A"))
    assert [e[0] for e in view.events] == ["log", "report"]
    assert view.logs == ["before"] and view.reports[0].line == 3


def test_run_by_name_not_found_raises(home, view):
    c = started(home, view)
    with pytest.raises(LookupError) as ei:
        c.run_by_name("nope")
    assert str(ei.value) == T["not_found"].format(name="nope")


def child(c, parent, name):
    return next(m for m in c.children_of(find(c, parent)) if m.name == name)


def test_run_by_name_falls_back_to_top_level(home, view):
    make_module(home / "modules", "A", "def run(app):\n    print('A ran')\n")
    p = make_module(home / "modules", "P")
    make_module(p, "C", "def run(app):\n    app.run('A')\n")
    c = started(home, view)
    assert c.press(child(c, "P", "C")).ok and "A ran" in view.logs


def test_run_by_name_prefers_the_callers_siblings(home, view):
    """D177：先找叫的那個模組旁邊（以前是「面板停的那一層」，按下它時就是那一層），跟面板現在停在哪無關。"""
    make_module(home / "modules", "X", "def run(app):\n    print('top X')\n")
    p = make_module(home / "modules", "P")
    make_module(p, "X", "def run(app):\n    print('child X')\n")
    make_module(p, "C", "def run(app):\n    app.run('X')\n")
    c = started(home, view)
    c.press(child(c, "P", "C"))
    assert "child X" in view.logs and "top X" not in view.logs
    view.events.clear()
    c.run_by_name("X")  # 沒有叫的模組（面板、--run）：只找最上層
    assert "top X" in view.logs and "child X" not in view.logs


def test_run_by_name_not_found_from_a_sub_level(home, view):
    make_module(home / "modules", "P")
    c_info = make_module(home / "modules" / "P", "C")
    c = started(home, view)
    with pytest.raises(LookupError) as ei:
        c.run_by_name("nope", child(c, "P", c_info.name))
    assert str(ei.value) == T["not_found"].format(name="nope")


def test_run_by_name_ambiguous_at_top_from_a_sub_level(home, view):
    make_module(home / "modules", "A")
    make_module(home.parent, "A")          # 上一層（ROOTS 的 ".."）也有一個 A
    make_module(home / "modules", "P")
    make_module(home / "modules" / "P", "C")
    c = started(home, view)
    with pytest.raises(LookupError) as ei:
        c.run_by_name("A", child(c, "P", "C"))
    assert str(ei.value).startswith(T["ambiguous"].split("：")[0].format(name="A"))


def test_create_already_exists_logs(home, view):
    make_module(home / "modules", "A")
    c = started(home, view)
    assert c.create(home / "modules", "A") is None
    assert view.logs[-1] == T["already_exists"].format(name="A")


def test_logs_as_file_does_not_block_startup(home, view):
    (home / "logs").write_text("x", encoding="utf-8")
    c = started(home, view)                       # 以前這行在 __init__ 的 mkdir 炸
    assert c.top()


def test_report_internal_without_logs_still_reports(home, view):
    (home / "logs").write_text("x", encoding="utf-8")
    c = started(home, view)
    with pytest.raises(RuntimeError) as ei:
        raise RuntimeError("壞了")
    c.report_internal(ei.type, ei.value, ei.tb)   # 以前這行在 open() 炸
    assert view.reports[-1].source == "core"


def test_action_without_system_module_logs_and_returns_none(home, view):
    c = started(home, view)
    assert c.action("open", Path("/x")) is None
    assert view.logs[-1] == T["no_system"].format(role="os.open")


def test_action_runs_system_module_handler_and_returns_value(home, view):
    make_module(home / "modules", SYS, FAKE_OS)
    c = started(home, view)
    assert c.action("open", Path("/x")) == "ok"
    assert f"opened {Path('/x')}" in view.logs and not any("完成（" in line for line in view.logs)


def test_action_broken_system_module_reports_once(home, view):
    make_module(home / "modules", SYS, 'PROVIDES = {"os.open": "open"}\n\ndef open(app, path):\n    1/0\n')
    c = started(home, view)
    assert c.action("open", Path("/x")) is None
    assert len(view.reports) == 1 and view.reports[0].module == SYS


def test_action_from_inside_module(home, view):
    make_module(home / "modules", SYS, FAKE_OS)
    make_module(home / "modules", "A",
                "def run(app):\n    app.rescan()\n    app.open(app.module.folder)\n")
    c = started(home, view)
    view.events.clear()
    assert c.press(find(c, "A")).ok
    kinds = [e[1] if e[0] == "log" else e[0] for e in view.events]
    assert kinds[0].startswith("opened ")
    assert "完成（" in kinds[-2] and "A" in kinds[-2]        # A 自己的「完成」是最後一行訊息
    assert kinds.count("show") == 1 and kinds[-1] == "show"  # 重掃延到 A 結束才做，只做一次


def test_action_relative_path_means_the_calling_modules_folder(home, view):
    # 執行期間工作目錄是模組自己的資料夾；交給作業系統模組時工作目錄會換掉，所以路徑要先變成絕對的
    make_module(home / "modules", SYS, FAKE_OS)
    src = 'from pathlib import Path\n\ndef run(app):\n    app.open(Path("notes.txt"))\n'
    make_module(home / "modules", "A", src)
    c = started(home, view)
    assert c.press(find(c, "A")).ok
    assert f"opened {find(c, 'A').folder / 'notes.txt'}" in view.logs


def test_create_opens_editor_via_action(home, view):
    make_module(home / "modules", SYS, FAKE_OS)
    c = started(home, view)
    assert c.create(home / "modules", "新") == home / "modules" / "新"
    assert "edit iplot.py None None" in view.logs


def test_create_under_a_module_gives_it_its_first_child(home, view):
    a = make_module(home / "modules", "A")
    c = started(home, view)
    assert not find(c, "A").has_children
    assert c.create(a, "子") == a / "子"
    assert (a / "子" / "iplot.py").is_file()
    assert find(c, "A").has_children


def test_press_quiet_skips_done_line(home, view):
    make_module(home / "modules", "A")
    c = started(home, view)
    c.press(find(c, "A"), quiet=True)
    assert not any("完成（" in line for line in view.logs)


# M3：外來模組第一次執行前確認（D59）、來源網址

RAN = "open('ran.txt', 'w').close()\n"  # 執行過就會在模組資料夾留下 ran.txt


def test_unconfirmed_module_asks_first(home, view):
    """工作坊裝進來的模組帶著空檔案 .unconfirmed：第一次執行前先問；確定就拿掉標記、照常執行，之後不再問。"""
    folder = make_module(home / "modules", "外來", 'TITLE = "外來的"\n' + RAN)
    (folder / ".unconfirmed").touch()
    c = started(home, view)
    assert c.press(find(c, "外來")).ok
    assert view.confirmed == [T["confirm_foreign"].format(title="外來的")]
    assert (folder / "ran.txt").exists() and not (folder / ".unconfirmed").exists()
    c.press(find(c, "外來"))
    assert len(view.confirmed) == 1


def test_unconfirmed_cancel_does_not_run(home, view):
    """按取消：不執行、不存快照、標記留著（下次還會問），訊息區記一行。"""
    folder = make_module(home / "modules", "外來", RAN)
    (folder / ".unconfirmed").touch()
    c = started(home, view)
    view.answers = [False]
    result = c.press(find(c, "外來"))
    assert (result.ok, result.error, result.output) == (False, None, "")
    assert not (folder / "ran.txt").exists() and not (folder / ".history").exists()
    assert (folder / ".unconfirmed").exists() and view.logs[-1] == T["cancelled"].format(title="外來")
    assert view.reports == []


def test_modules_without_the_marker_are_never_asked(home, view):
    make_module(home / "modules", "A")
    c = started(home, view)
    c.press(find(c, "A"))
    assert view.confirmed == []


def test_marker_that_cannot_be_removed_does_not_block_the_module(home, view, monkeypatch):
    """標記拿不掉（唯讀的資料夾）：問過、按了確定就照常執行，只是下次還會再問；不能變成核心錯誤、模組永遠跑不了。"""
    folder = make_module(home / "modules", "外來", RAN)
    (folder / ".unconfirmed").touch()
    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name == ".unconfirmed":
            raise PermissionError(13, "模擬：唯讀")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    c = started(home, view)
    assert c.press(find(c, "外來")).ok and (folder / "ran.txt").exists()
    c.press(find(c, "外來"))
    assert len(view.confirmed) == 2


@pytest.mark.parametrize("code, words", [(errno.EACCES, "權限"), (errno.EPERM, "權限"), (errno.ENOSPC, "滿了"),
                                         (errno.EROFS, "唯讀"), (errno.ENOTDIR, "不是資料夾"), (errno.ENOENT, "找不到"),
                                         (errno.EIO, "再試一次")])
def test_failed_create_gives_a_plain_reason_not_the_python_text(home, view, monkeypatch, code, words):
    """體驗 2-02：建不了模組時，原因是中文，不出現 Errno 與英文原文。"""
    c = started(home, view)

    def boom(parent, name):
        raise OSError(code, os.strerror(code), str(parent / name))

    monkeypatch.setattr("core.core.new_module", boom)
    assert c.create(home / "modules", "A") is None
    line = view.logs[-1]
    assert line.startswith(f"無法在 {home / 'modules'} 建立模組：") and words in line
    assert "Errno" not in line and os.strerror(code) not in line


def test_failed_snapshot_gives_a_plain_reason_too(home, view, monkeypatch):
    make_module(home / "modules", "A")
    c = started(home, view)

    def boom(*args):
        raise PermissionError(errno.EACCES, "Permission denied", "/x/.history")

    monkeypatch.setattr(history, "snapshot", boom)
    assert c.press(find(c, "A")).ok
    line = next(line for line in view.logs if line.startswith("無法存上一版"))
    assert "權限" in line and "Permission denied" not in line


def test_an_os_error_without_an_errno_still_gets_a_plain_sentence():
    from core.errors import reason
    from core.text import T

    assert reason(OSError("something odd")) == T["os_other"]


def test_the_foreign_module_question_says_what_running_means():
    """體驗 2-05：第一次執行外來的模組前，問題說清楚「執行」是什麼意思，不只是「要執行嗎？」。"""
    text = T["confirm_foreign"].format(title="外來的")
    assert "外來的" in text and "電腦上執行" in text and "讀寫" in text and text.endswith("要執行嗎？")


def test_an_unknown_reason_says_what_to_do_and_the_original_goes_to_the_log(home, view, monkeypatch):
    """審查 S4：認不得的原因，句子說「系統拒絕了」「可以再試」「還是不行看 logs/iplot.log」；errno 與英文原文真的寫在那個檔裡。"""
    from core.text import T

    assert "系統拒絕" in T["os_other"] and "再試一次" in T["os_other"] and "logs/iplot.log" in T["os_other"]
    c = started(home, view)

    def boom(parent, name):
        raise OSError(errno.EIO, os.strerror(errno.EIO), str(parent / name))

    monkeypatch.setattr("core.core.new_module", boom)
    assert c.create(home / "modules", "A") is None
    log = (home / "logs" / "iplot.log").read_text(encoding="utf-8")
    assert "Input/output error" in log and "Errno 5" in log and "A" in log
    assert os.strerror(errno.EIO) not in view.logs[-1]


def test_call_here_runs_the_first_provider_in_this_process_and_returns_its_value(home, monkeypatch):
    """D162：開機程式用 call_here 開面板。模組自己資料夾的檔 import 得到；沒有提供者回 None。"""
    import sys

    from conftest import FakeView
    monkeypatch.setattr(sys, "path", list(sys.path))
    folder = make_module(home / "modules", "甲", 'PROVIDES = {"main": "start"}\nimport callhere_helper as helper\n\n'
                         "def run(app):\n    pass\n\ndef start(app, x):\n    return (helper.N, app.module.name, x)\n")
    (folder / "callhere_helper.py").write_text("N = 7\n", encoding="utf-8")
    core = Core(home, DEFAULT_CONFIG, FakeView())
    core.rescan()
    try:
        assert core.call_here("main", "x") == (7, "甲", "x")
    finally:
        sys.modules.pop("callhere_helper", None)  # 別的測試的模組也有叫 helper 的檔，不能拿到這一份
    assert core.call_here("沒有人提供") is None
