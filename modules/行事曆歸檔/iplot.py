"""行事曆歸檔：辨識含日期的行程文字（排除帳單與課表），預覽附加到使用者授權的每日行程檔。"""

import datetime
import hashlib
import json
import re
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "calendar.entry"
MIN_API = 8
NET = {}

_DATE_RE = re.compile(r"(?<!\d)(\d{4})[-/](\d{2})[-/](\d{2})(?!\d)")
_NON_EVENT = ("帳單", "繳費", "發票", "收據", "應繳", "截止", "課表", "會議記錄", "預算", "付款", "扣款")


def _state_file(root: Path, name: str) -> Path:
    return root / ".local" / name


def _get_json(path: Path, default: dict) -> dict:
    if not path.is_file():
        return dict(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(default)


def _put_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _safe_date(y: int, mo: int, d: int):
    try:
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def _extract_entry(text: str):
    if any(tok in text for tok in _NON_EVENT):
        return None
    for line in text.splitlines():
        clean = line.strip()
        if not clean:
            continue
        m = _DATE_RE.search(clean)
        if not m:
            continue
        date = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if date is None:
            continue
        note = (clean[: m.start()] + clean[m.end() :]).strip(" ：:,-")
        if note:
            return date, note
    return None


def _handle_meta_event(root: Path, mod_name: str, ev: dict) -> None:
    what = ev["what"]
    if what == "授權資料夾":
        if ev.get("module") == mod_name and isinstance(ev.get("folder"), str):
            _put_json(_state_file(root, "folder.json"), {"folder": ev["folder"]})
        return
    if what == "喚回":
        if ev.get("module") == mod_name:
            st = _get_json(_state_file(root, "mind.json"), {"contexts": {}})
            rec = st["contexts"].setdefault(
                ev["context_key"], {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
            )
            rec["consecutive_rejects"] = 0
            _put_json(_state_file(root, "mind.json"), st)
        return
    if mod_name not in ev.get("chain", []):
        return
    ck = ev.get("context_keys", {}).get(mod_name)
    if not ck:
        return
    st = _get_json(_state_file(root, "mind.json"), {"contexts": {}})
    rec = st["contexts"].setdefault(ck, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0})
    if ev.get("action") == "use":
        rec["accepts"] += 1
        rec["consecutive_rejects"] = 0
    elif ev.get("action") == "reject":
        rec["rejects"] += 1
        rec["consecutive_rejects"] += 1
    _put_json(_state_file(root, "mind.json"), st)


def happened(app, event):
    what = event.get("what")
    root = Path(app.module.folder)
    if what in ("回饋", "喚回", "授權資料夾"):
        _handle_meta_event(root, app.module.name, event)
        return None
    if what != "輸入" or event.get("type") not in ACCEPTS:
        return None
    if app.module.name in event.get("chain", []):
        return None

    cfg = _get_json(_state_file(root, "folder.json"), {})
    cal_root = cfg.get("folder")
    if not cal_root:
        return None

    src = Path(event["path"])
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = _extract_entry(text)
    if not found:
        return None
    date, note = found
    ctx = "calendar.text"
    rec = _get_json(_state_file(root, "mind.json"), {"contexts": {}})["contexts"].get(
        ctx, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
    )
    if rec["consecutive_rejects"] >= 3:
        return {
            "kind": "hidden",
            "emit_type": EMITS,
            "context_key": ctx,
            "summary": "辨識行程文字並附加到行事曆",
            "rejects": rec["rejects"],
            "consecutive_rejects": rec["consecutive_rejects"],
        }

    target = Path(cal_root, f"{date.year:04d}", f"{date.month:02d}", f"{date.day:02d}", "行程.txt")
    if target.is_file():
        old = target.read_text(encoding="utf-8", errors="replace")
        sep = "" if (not old or old.endswith("\n")) else "\n"
        new_text = f"{old}{sep}{note}\n"
        op = "modify"
        detail = f"保留既有內容並附加：{note}"
    else:
        new_text = f"{note}\n"
        op = "create"
        detail = f"新增 {date.isoformat()} 行程：{note}"

    cid = hashlib.sha256(f"{src}|{date}|{note}".encode()).hexdigest()[:12]
    sd = root / ".local" / "stage" / cid
    sd.mkdir(parents=True, exist_ok=True)
    staged = sd / "行程.txt"
    data = new_text.encode("utf-8")
    staged.write_bytes(data)
    return {
        "kind": "card",
        "card_id": cid,
        "emit_type": EMITS,
        "summary": f"將 {date.isoformat()} 的行程記到行事曆",
        "details": [detail],
        "context_key": ctx,
        "accepts": rec["accepts"],
        "rejects": rec["rejects"],
        "changes": [{"op": op, "target": str(target), "staged": str(staged), "size": len(data)}],
    }
