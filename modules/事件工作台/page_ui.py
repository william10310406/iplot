"""事件工作台頁面：純點擊介面，零文字輸入元件。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BEHIND_MSG = "工作台在主面板後面，請把主面板移開"


class WorkbenchApi:
    """提供頁面按鈕呼叫的方法（純點擊操作）。"""

    def __init__(self, app: Any, session: Any, *, parent_pid: Any = os.getppid) -> None:
        self._app = app
        self._session = session
        self._parent_pid = parent_pid

    def _focus_panel(self) -> bool:
        """開原生對話框前把主面板叫到前景；Windows 與 Linux 會回 False（Windows 未經實機驗證），失敗略過。"""
        if not self._app.panel:
            return False
        ppid = self._parent_pid()
        if not isinstance(ppid, int) or ppid <= 1 or ppid == os.getpid():
            return False
        try:
            return bool(self._app.call("os.activate", ppid))
        except Exception:  # noqa: BLE001
            return False

    def _focus_self(self) -> bool:
        """把工作台視窗叫回最前面；Windows 與 Linux 會回 False（Windows 未經實機驗證），失敗時於主面板訊息區提示。"""
        try:
            ok = bool(self._app.call("os.activate", os.getpid()))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            self._app.log(BEHIND_MSG)
        return ok

    def pick_files(self) -> dict[str, Any]:
        self._focus_panel()
        paths = self._app.choose_files()
        self._focus_self()
        return self._session.ingest([Path(p) for p in paths]) if paths else self._session.snapshot()

    def pick_folder(self) -> dict[str, Any]:
        self._focus_panel()
        folder = self._app.choose_folder()
        self._focus_self()
        return self._session.ingest([Path(folder)]) if folder else self._session.snapshot()

    def expand_card(self, card_id: str) -> dict[str, Any]:
        return self._session.expand(str(card_id))

    def use_card(self, card_id: str) -> dict[str, Any]:
        return self._session.use(str(card_id))

    def reject_card(self, card_id: str) -> dict[str, Any]:
        return self._session.reject(str(card_id))

    def revert_card(self, card_id: str) -> dict[str, Any]:
        return self._session.revert(str(card_id))

    def choose_alt(self, card_id: str, alt_id: str) -> dict[str, Any]:
        return self._session.choose_alt(str(card_id), str(alt_id))

    def restore_hidden(self, module_name: str, context_key: str) -> dict[str, Any]:
        return self._session.restore_hidden(str(module_name), str(context_key))

    def open_target(self, path: str) -> None:
        self._app.open(Path(path))

    def reveal_target(self, path: str) -> None:
        self._app.reveal(Path(path))


_TEMPLATE = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>事件工作台</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 0; color: #1d1d1f; background: #f6f6f8; }
  .wrap { padding: 14px 16px 16px; }
  header { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 14px; }
  .btns { display: flex; gap: 8px; flex-wrap: wrap; }
  button { border: 1px solid #c7c7cc; background: #fff; border-radius: 8px; padding: 6px 12px; cursor: pointer; font-size: 14px; }
  button.primary { background: #0a66c2; color: #fff; border-color: #0a66c2; }
  .notice { background: #fff4e5; border: 1px solid #f0c36d; border-radius: 8px; padding: 8px 12px; margin-bottom: 10px; font-size: 13px; }
  .card { background: #fff; border: 1px solid #e0e0e5; border-radius: 10px; padding: 12px 14px; margin-bottom: 10px; }
  .subtle { background: #f9f9fb; border: 1px solid #e5e5ea; border-radius: 8px; padding: 8px 12px; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; color: #3a3a3c; }
  .done-line { color: #636366; font-size: 13px; padding: 6px 2px; border-bottom: 1px solid #ececf0; }
  .meta { color: #636366; font-size: 12px; margin: 4px 0 8px; }
  .empty { background: #fff; border: 1px dashed #c7c7cc; border-radius: 10px; padding: 24px; text-align: center; color: #636366; }
  .drawer { background: #fff; border: 1px solid #d1d1d6; border-radius: 10px; padding: 12px; margin-bottom: 12px; }
  ul { margin: 6px 0; padding-left: 18px; font-size: 13px; }
  summary { cursor: pointer; font-size: 13px; color: #0a66c2; }
</style>
</head>
<body>
<div class="wrap">
<header>
  <div class="btns">
    <button class="primary" onclick="callApi('pick_files')">選檔案</button>
    <button onclick="callApi('pick_folder')">選資料夾</button>
  </div>
  <button id="hiddenBtn" onclick="toggleDrawer()">已藏起（0）</button>
</header>
<div id="drawer" class="drawer" hidden></div>
<div id="notices"></div>
<main id="main"></main>
</div>
<script>
let STATE = __PAYLOAD__;
let DRAWER_OPEN = false;

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

async function callApi(name, ...args) {
  if (!window.pywebview || !window.pywebview.api) return;
  const next = await window.pywebview.api[name](...args);
  if (next) { STATE = next; render(); }
}

function toggleDrawer() {
  DRAWER_OPEN = !DRAWER_OPEN;
  render();
}

function renderDrawer() {
  const btn = document.getElementById("hiddenBtn");
  const list = STATE.hidden || [];
  btn.textContent = "已藏起（" + list.length + "）";
  const box = document.getElementById("drawer");
  box.hidden = !DRAWER_OPEN;
  box.textContent = "";
  if (!list.length) {
    box.appendChild(el("div", "目前沒有已藏起的項目"));
    return;
  }
  list.forEach((h) => {
    const row = el("div", "");
    row.appendChild(el("span", h.module + "：" + h.summary + "（連續 " + h.consecutive_rejects + " 次） "));
    const back = el("button", "叫回來");
    back.onclick = () => callApi("restore_hidden", h.module, h.context_key);
    row.appendChild(back);
    box.appendChild(row);
  });
}

function renderCard(c) {
  if (c.status === "proposed" && !c.expanded) {
    const line = el("section", "", "subtle");
    line.appendChild(el("span", "也可以：" + c.summary));
    const ex = el("button", "展開");
    ex.onclick = () => callApi("expand_card", c.card_id);
    line.appendChild(ex);
    return line;
  }
  const box = el("section", "", "card");
  box.appendChild(el("div", c.summary));
  box.appendChild(el("div", "執行順序：" + (c.chain || []).join(" → ") + " ｜ 影響 " + (c.file_count || 0) + " 個檔案（" + (c.total_size || 0) + " bytes）", "meta"));
  if (c.details && c.details.length) {
    const ul = el("ul");
    c.details.forEach((d) => ul.appendChild(el("li", d)));
    box.appendChild(ul);
  }
  const det = el("details");
  det.appendChild(el("summary", "展開查看會動到哪些檔案"));
  const fl = el("ul");
  (c.changes || []).forEach((ch) => {
    const op = ch.op === "modify" ? "修改" : "新增";
    fl.appendChild(el("li", op + "：" + ch.target + "（" + ch.size + " bytes）"));
  });
  det.appendChild(fl);
  box.appendChild(det);
  if (c.message) box.appendChild(el("div", c.message, "meta"));
  if (c.status === "proposed" && c.alternatives && c.alternatives.length) {
    const ad = el("details");
    ad.appendChild(el("summary", "還有別的做法（" + c.alternatives.length + "）"));
    c.alternatives.forEach((a) => {
      const ab = el("button", "改用：" + (a.chain || []).join(" → ") + "（" + a.summary + "）");
      ab.onclick = () => callApi("choose_alt", c.card_id, a.alt_id);
      ad.appendChild(ab);
    });
    box.appendChild(ad);
  }
  const row = el("div", "", "btns");
  if (c.status === "proposed") {
    const ok = el("button", "用", "primary");
    ok.onclick = () => callApi("use_card", c.card_id);
    const no = el("button", "不要");
    no.onclick = () => callApi("reject_card", c.card_id);
    row.appendChild(ok);
    row.appendChild(no);
  } else if (c.status === "applied") {
    const op = el("button", "打開檔案");
    op.onclick = () => c.changes && c.changes[0] && callApi("open_target", c.changes[0].target);
    const rv = el("button", "復原");
    rv.onclick = () => callApi("revert_card", c.card_id);
    row.appendChild(op);
    row.appendChild(rv);
  } else if (c.status === "partial_reverted") {
    const rv = el("button", "再試一次復原");
    rv.onclick = () => callApi("revert_card", c.card_id);
    row.appendChild(el("span", "部分復原（其餘檔案已由你修改，沒有動它）", "meta"));
    row.appendChild(rv);
  } else {
    row.appendChild(el("span", c.status === "reverted" ? "已復原" : "這次已略過", "meta"));
  }
  box.appendChild(row);
  return box;
}

function render() {
  renderDrawer();
  const nbox = document.getElementById("notices");
  nbox.textContent = "";
  (STATE.notices || []).forEach((t) => nbox.appendChild(el("div", t, "notice")));
  const main = document.getElementById("main");
  main.textContent = "";
  const cards = STATE.cards || [];
  const done = STATE.done_items || [];
  if (cards.length || done.length) {
    done.forEach((d) => main.appendChild(el("div", d.name + "：" + d.message, "done-line")));
    cards.forEach((c) => main.appendChild(renderCard(c)));
  } else if (STATE.notice_text) {
    main.appendChild(el("div", STATE.notice_text, "empty"));
  } else {
    main.appendChild(el("div", "點上方選檔案或選資料夾開始", "empty"));
  }
}

render();
</script>
</body>
</html>
"""


def render_html(initial_snapshot: dict[str, Any]) -> str:
    payload = json.dumps(initial_snapshot, ensure_ascii=False).replace("</", "<\\/")
    return _TEMPLATE.replace("__PAYLOAD__", payload)
