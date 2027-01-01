"""事件工作台選檔後叫回最前面與單一實例（open_or_focus）TDD 測試。"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from conftest import FakeView, make_module

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
MODULES_SRC = ROOT / "modules"


def _fake_activate_mod(result: bool, log_file: Path) -> str:
    return f'''
import json
from pathlib import Path

PROVIDES = {{"os.activate": "activate"}}
MIN_API = 7
NET = {{}}


def activate(app, pid):
    p = Path({str(log_file)!r})
    items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    items.append(pid)
    p.write_text(json.dumps(items), encoding="utf-8")
    return {result!r}
'''


def _simple_text_card_mod() -> str:
    return '''
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "focus.out"
MIN_API = 8
NET = {}


def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    src = Path(event["path"])
    sd = Path(app.module.folder, ".local", "stage", "f")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / f"{src.stem}_ok.txt"
    data = b"OK\\n"
    sp.write_bytes(data)
    target = Path(event["parent_dir"]) / sp.name
    return {
        "kind": "card",
        "card_id": "ok",
        "emit_type": EMITS,
        "summary": "處理文字檔",
        "details": [],
        "context_key": "txt",
        "accepts": 0,
        "rejects": 0,
        "confident": True,
        "changes": [{"op": "create", "target": str(target), "staged": str(sp), "size": len(data)}],
    }
'''


def _load_mod(name: str, path: Path, folder: Path):
    sys.path.insert(0, str(folder))
    old = {k: sys.modules.pop(k, None) for k in ("page_ui", "workbench")}
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(folder))
        for k, v in old.items():
            if v is not None:
                sys.modules[k] = v


def _boot(
    tmp_path: Path,
    *,
    activate_result: bool | None = True,
    with_handler: bool = True,
):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True, exist_ok=True)
    shutil.copytree(MODULES_SRC / "事件工作台", home / "modules" / "事件工作台")
    calls_file = tmp_path / "activate_calls.json"
    if activate_result is not None:
        make_module(home / "modules", "假系統", _fake_activate_mod(activate_result, calls_file))
    if with_handler:
        make_module(home / "modules", "文字處理", _simple_text_card_mod())
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    app = App(core, info)
    bench_mod = _load_mod("ub_focus_iplot", info.folder / "iplot.py", info.folder)
    ui_mod = _load_mod("ub_focus_ui", info.folder / "page_ui.py", info.folder)
    wb_mod = _load_mod("ub_focus_wb", info.folder / "workbench.py", info.folder)
    session = wb_mod.Session(app)
    api = ui_mod.WorkbenchApi(app, session)
    return home, view, app, info, bench_mod, ui_mod, api, calls_file


def _read_calls(calls_file: Path) -> list[int]:
    return json.loads(calls_file.read_text(encoding="utf-8")) if calls_file.exists() else []


def test_pick_files_and_folder_activate_self_on_select_and_cancel(tmp_path):
    _, view, _, _, _, ui_mod, api, calls_file = _boot(tmp_path, activate_result=True)
    box = tmp_path / "box"
    box.mkdir()
    sample = box / "a.txt"
    sample.write_text("hello", encoding="utf-8")

    # 選檔案：有選
    view.choose_files = lambda: [sample]
    snap1 = api.pick_files()
    assert len(snap1["cards"]) == 1
    assert _read_calls(calls_file) == [os.getpid()]

    # 選檔案：按取消
    view.choose_files = lambda: []
    snap2 = api.pick_files()
    assert len(snap2["cards"]) == 1  # 仍維持現有快照，不報錯
    assert _read_calls(calls_file) == [os.getpid(), os.getpid()]

    # 選資料夾：有選
    view.choose_folder = lambda: box
    snap3 = api.pick_folder()
    assert len(snap3["cards"]) == 1
    assert _read_calls(calls_file) == [os.getpid()] * 3

    # 選資料夾：按取消
    view.choose_folder = lambda: None
    snap4 = api.pick_folder()
    assert len(snap4["cards"]) == 1
    assert _read_calls(calls_file) == [os.getpid()] * 4
    assert ui_mod.BEHIND_MSG not in view.logs


def test_pick_when_activate_returns_false_updates_cards_and_logs_panel(tmp_path):
    _, view, _, _, _, ui_mod, api, calls_file = _boot(tmp_path, activate_result=False)
    box = tmp_path / "box"
    box.mkdir()
    sample = box / "note.txt"
    sample.write_text("hi", encoding="utf-8")

    # 選檔案：有選
    view.choose_files = lambda: [sample]
    snap1 = api.pick_files()
    assert len(snap1["cards"]) == 1
    assert _read_calls(calls_file) == [os.getpid()]
    assert view.logs == [ui_mod.BEHIND_MSG]
    assert "工作台在主面板後面，請把主面板移開" in ui_mod.BEHIND_MSG

    # 選檔案：按取消
    view.choose_files = lambda: []
    api.pick_files()
    assert len(view.logs) == 2 and view.logs[-1] == ui_mod.BEHIND_MSG

    # 選資料夾：有選 & 取消
    view.choose_folder = lambda: box
    snap2 = api.pick_folder()
    assert len(snap2["cards"]) == 1
    assert len(view.logs) == 3 and view.logs[-1] == ui_mod.BEHIND_MSG

    view.choose_folder = lambda: None
    api.pick_folder()
    assert len(view.logs) == 4 and view.logs[-1] == ui_mod.BEHIND_MSG
    assert _read_calls(calls_file) == [os.getpid()] * 4


def test_pick_when_no_os_activate_provider_updates_cards_and_logs_panel(tmp_path):
    _, view, _, _, _, ui_mod, api, _ = _boot(tmp_path, activate_result=None)
    box = tmp_path / "box"
    box.mkdir()
    sample = box / "doc.txt"
    sample.write_text("data", encoding="utf-8")

    view.choose_files = lambda: [sample]
    snap1 = api.pick_files()
    assert len(snap1["cards"]) == 1
    assert view.logs == [ui_mod.BEHIND_MSG]

    view.choose_folder = lambda: None
    api.pick_folder()
    assert view.logs == [ui_mod.BEHIND_MSG, ui_mod.BEHIND_MSG]


def test_open_or_focus_holds_lock_and_releases_even_on_error(tmp_path):
    _, view, app, info, bench_mod, _, _, _ = _boot(tmp_path, activate_result=True)
    lock_path = info.folder.joinpath(*bench_mod.OPEN)
    seen = []
    pages = []

    def fake_page(title, html, api):
        pages.append((title, html, api))
        seen.append((bench_mod.hold(lock_path), bench_mod.open_pid(lock_path)))

    view.page = fake_page
    bench_mod.open_or_focus(app, info.folder)
    assert seen == [(None, os.getpid())]
    assert len(pages) == 1 and pages[0][0] == "事件工作台"
    assert view.logs == []
    released = bench_mod.hold(lock_path)
    assert released is not None
    released.close()

    def boom(title, html, api):
        raise RuntimeError("頁面例外")

    view.page = boom
    with pytest.raises(RuntimeError):
        bench_mod.open_or_focus(app, info.folder)
    released2 = bench_mod.hold(lock_path)
    assert released2 is not None
    released2.close()


def test_open_or_focus_when_already_open_activates_or_logs_and_keeps_on_files(tmp_path):
    # 已開且 os.activate 回 True → 不開第二個視窗，呼叫 activate(pid) 並記 ALREADY
    _, view1, app1, info1, bench1, _, _, calls1 = _boot(tmp_path / "ok", activate_result=True)
    pages1 = []
    view1.page = lambda *a: pages1.append(a)
    lock1 = info1.folder.joinpath(*bench1.OPEN)
    lock1.parent.mkdir(parents=True, exist_ok=True)
    lock1.write_text("4321", encoding="utf-8")
    bench1.open_or_focus(app1, info1.folder, hold=lambda p: None)
    assert pages1 == []
    assert _read_calls(calls1) == [4321]
    assert view1.logs == [bench1.ALREADY]

    # 已開且 os.activate 回 False → 不開第二個視窗，記 ALREADY_BEHIND
    _, view2, app2, info2, bench2, _, _, calls2 = _boot(tmp_path / "false", activate_result=False)
    pages2 = []
    view2.page = lambda *a: pages2.append(a)
    lock2 = info2.folder.joinpath(*bench2.OPEN)
    lock2.parent.mkdir(parents=True, exist_ok=True)
    lock2.write_text("4321", encoding="utf-8")
    bench2.open_or_focus(app2, info2.folder, hold=lambda p: None)
    assert pages2 == []
    assert _read_calls(calls2) == [4321]
    assert view2.logs == [bench2.ALREADY_BEHIND]

    # 已開且沒有 os.activate 提供者 → 不開第二個視窗，記 ALREADY_BEHIND
    _, view3, app3, info3, bench3, _, _, _ = _boot(tmp_path / "none", activate_result=None)
    pages3 = []
    view3.page = lambda *a: pages3.append(a)
    lock3 = info3.folder.joinpath(*bench3.OPEN)
    lock3.parent.mkdir(parents=True, exist_ok=True)
    lock3.write_text("4321", encoding="utf-8")
    bench3.open_or_focus(app3, info3.folder, hold=lambda p: None)
    assert pages3 == []
    assert view3.logs == [bench3.ALREADY_BEHIND]

    # 已開但讀不到 pid → 不呼叫 activate，記 ALREADY_BEHIND
    _, view4, app4, info4, bench4, _, _, calls4 = _boot(tmp_path / "nopid", activate_result=True)
    pages4 = []
    view4.page = lambda *a: pages4.append(a)
    bench4.open_or_focus(app4, info4.folder, hold=lambda p: None)
    assert pages4 == []
    assert _read_calls(calls4) == []
    assert view4.logs == [bench4.ALREADY_BEHIND]

    # 已開但透過 on_files 拖入檔案 → 不丟棄檔案，仍處理該批檔案開頁
    _, view5, app5, info5, bench5, _, _, calls5 = _boot(tmp_path / "drop", activate_result=True)
    pages5 = []
    view5.page = lambda *a: pages5.append(a)
    drop_dir = tmp_path / "drop" / "files"
    drop_dir.mkdir(parents=True)
    f = drop_dir / "in.txt"
    f.write_text("drop", encoding="utf-8")
    holder = bench5.hold(info5.folder.joinpath(*bench5.OPEN))
    assert holder is not None
    try:
        bench5.on_files(app5, [f])
    finally:
        holder.close()
    assert len(pages5) == 1
    assert "處理文字檔" in pages5[0][1]
    assert _read_calls(calls5) == []


def _boot_trace(tmp_path: Path, *, activate_result: bool | None = True, panel_name: str | None = "網頁"):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True, exist_ok=True)
    shutil.copytree(MODULES_SRC / "事件工作台", home / "modules" / "事件工作台")
    trace_file = tmp_path / "trace.json"
    if activate_result is not None:
        make_module(
            home / "modules",
            "假系統",
            f'''
import json
from pathlib import Path

PROVIDES = {{"os.activate": "activate"}}
MIN_API = 7
NET = {{}}


def activate(app, pid):
    p = Path({str(trace_file)!r})
    items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    items.append(["activate", pid])
    p.write_text(json.dumps(items), encoding="utf-8")
    return {activate_result!r}
''',
        )
    make_module(home / "modules", "文字處理", _simple_text_card_mod())
    view = FakeView()
    if panel_name is not None:
        view.name = panel_name
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    app = App(core, info)
    ui_mod = _load_mod("ub_focus_ui_trace", info.folder / "page_ui.py", info.folder)
    wb_mod = _load_mod("ub_focus_wb_trace", info.folder / "workbench.py", info.folder)
    session = wb_mod.Session(app)
    api = ui_mod.WorkbenchApi(app, session, parent_pid=lambda: 9999)
    return view, ui_mod, api, trace_file


def _append_trace(trace_file: Path, entry: list) -> None:
    items = json.loads(trace_file.read_text(encoding="utf-8")) if trace_file.exists() else []
    items.append(entry)
    trace_file.write_text(json.dumps(items), encoding="utf-8")


def _read_trace(trace_file: Path) -> list:
    return json.loads(trace_file.read_text(encoding="utf-8")) if trace_file.exists() else []


def test_pick_activates_panel_before_dialog_and_bench_after(tmp_path):
    view, _, api, trace_file = _boot_trace(tmp_path, activate_result=True, panel_name="網頁")
    box = tmp_path / "box"
    box.mkdir()
    sample = box / "a.txt"
    sample.write_text("hello", encoding="utf-8")

    # 選檔案：有選
    view.choose_files = lambda: (_append_trace(trace_file, ["choose_files", "select"]), [sample])[1]
    snap1 = api.pick_files()
    assert len(snap1["cards"]) == 1

    # 選檔案：按取消
    view.choose_files = lambda: (_append_trace(trace_file, ["choose_files", "cancel"]), [])[1]
    api.pick_files()

    # 選資料夾：有選
    view.choose_folder = lambda: (_append_trace(trace_file, ["choose_folder", "select"]), box)[1]
    snap2 = api.pick_folder()
    assert len(snap2["cards"]) == 1

    # 選資料夾：按取消
    view.choose_folder = lambda: (_append_trace(trace_file, ["choose_folder", "cancel"]), None)[1]
    api.pick_folder()

    self_pid = os.getpid()
    assert _read_trace(trace_file) == [
        ["activate", 9999],
        ["choose_files", "select"],
        ["activate", self_pid],
        ["activate", 9999],
        ["choose_files", "cancel"],
        ["activate", self_pid],
        ["activate", 9999],
        ["choose_folder", "select"],
        ["activate", self_pid],
        ["activate", 9999],
        ["choose_folder", "cancel"],
        ["activate", self_pid],
    ]
    assert view.logs == []


def test_pick_panel_activate_failure_still_opens_dialog_and_logs_once(tmp_path):
    # os.activate 回 False
    view1, ui1, api1, trace1 = _boot_trace(tmp_path / "false", activate_result=False, panel_name="網頁")
    box1 = tmp_path / "box1"
    box1.mkdir()
    f1 = box1 / "a.txt"
    f1.write_text("hi", encoding="utf-8")
    view1.choose_files = lambda: (_append_trace(trace1, ["choose_files"]), [f1])[1]
    snap1 = api1.pick_files()
    assert len(snap1["cards"]) == 1
    assert _read_trace(trace1) == [["activate", 9999], ["choose_files"], ["activate", os.getpid()]]
    assert view1.logs == [ui1.BEHIND_MSG]

    # 無 os.activate 提供者
    view2, ui2, api2, trace2 = _boot_trace(tmp_path / "none", activate_result=None, panel_name="網頁")
    box2 = tmp_path / "box2"
    box2.mkdir()
    f2 = box2 / "b.txt"
    f2.write_text("hi", encoding="utf-8")
    view2.choose_files = lambda: (_append_trace(trace2, ["choose_files"]), [f2])[1]
    snap2 = api2.pick_files()
    assert len(snap2["cards"]) == 1
    assert _read_trace(trace2) == [["choose_files"]]
    assert view2.logs == [ui2.BEHIND_MSG]


def test_pick_without_panel_does_not_activate_parent(tmp_path):
    view, _, api, trace_file = _boot_trace(tmp_path, activate_result=True, panel_name=None)
    box = tmp_path / "box"
    box.mkdir()
    sample = box / "a.txt"
    sample.write_text("hi", encoding="utf-8")
    view.choose_files = lambda: (_append_trace(trace_file, ["choose_files"]), [sample])[1]
    api.pick_files()
    assert _read_trace(trace_file) == [["choose_files"], ["activate", os.getpid()]]
    assert view.logs == []


def test_page_html_layout_separates_top_nav_from_controls(tmp_path):
    _, ui_mod, _, _ = _boot_trace(tmp_path, activate_result=True, panel_name="網頁")
    html = ui_mod.render_html({"cards": [], "hidden": [], "notices": [], "status": "unknown", "unknown_items": []})
    assert "body {" in html and "margin: 0;" in html
    assert "margin: 16px;" not in html
    assert ".wrap {" in html and 'class="wrap"' in html
    assert html.index('<div class="wrap">') < html.index("<header>")
