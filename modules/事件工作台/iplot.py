"""事件工作台：通用的「用／不要」卡片底座，不綁定任何特定任務，只要點擊就能完成並可復原。"""

from pathlib import Path

import page_ui
import workbench

ICON = "📥"
NEEDS = ("event.happened", "app.page", "os.open", "os.reveal")
ROLE_NAMES = {"event.happened": "接收事件並提議卡片"}
MIN_API = 8
NET = {}
SCREEN = "投入檔案後顯示可展開的用／不要卡片，套用後可打開或復原，右上角可叫回已藏起項目"


def _open_bench(app, initial_paths=None):
    session = workbench.Session(app)
    snap = session.ingest([Path(p) for p in initial_paths]) if initial_paths else session.snapshot()
    api = page_ui.WorkbenchApi(app, session)
    app.page("事件工作台", page_ui.render_html(snap), api)


def run(app):
    _open_bench(app)


def on_files(app, paths):
    _open_bench(app, paths)
