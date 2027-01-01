"""行事曆事件參與邏輯：以結構規則辨識多日行程、嚴格 UTF-8 讀取、回應中性資料位置查詢。"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path

import diary

EMITS = "calendar.entry"
_LIST_PREFIX = re.compile(r"^(?:[-*•・]|\d+[.)、])\s*")
_LEADING_DATE = re.compile(
    r"^(\d{4})(?:[-/](\d{1,2})[-/](\d{1,2})|年(\d{1,2})月(\d{1,2})日)(?![-/\d]|:\d{2})(?:[\s,、:：-]+)(.+)$"
)
_HAS_HHMM = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!:\d|\d)")
_LOG_TS = re.compile(r"\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}")
_LOG_TIME = re.compile(r"\d{2}:\d{2}:\d{2}")
_LOG_LEVEL_BRACKET = re.compile(r"\[(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|FATAL|CRITICAL)\]", re.I)
_LOG_LEVEL_TIME = re.compile(r"\b(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|FATAL|CRITICAL)\b")
_KV_LINE = re.compile(r"^[^\s:：]{1,12}\s*[:：]\s*\S+")


def _mind_path(base: Path) -> Path:
    return base / ".local" / "mind.json"


def _load_mind(base: Path) -> dict:
    path = _mind_path(base)
    if not path.is_file():
        return {"contexts": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"contexts": {}}
    except (OSError, ValueError):
        return {"contexts": {}}


def _save_mind(base: Path, data: dict) -> None:
    path = _mind_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _safe_date(y: int, mo: int, d: int) -> datetime.date | None:
    try:
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def _is_table(lines: list[str]) -> bool:
    if len(lines) < 3:
        return False
    for delim in ("\t", ";", ",", "|"):
        counts = [ln.count(delim) for ln in lines]
        if max(counts) < 2:
            continue
        mode = max(set(counts), key=counts.count)
        if mode >= 2 and sum(1 for c in counts if c == mode) >= 3:
            return True
    return False


def _is_c5_log_line(line: str) -> bool:
    return bool(_LOG_LEVEL_BRACKET.search(line) or (_LOG_TIME.search(line) and _LOG_LEVEL_TIME.search(line)))


def _match_leading_date(line: str) -> tuple[datetime.date | None, str] | None:
    m = _LEADING_DATE.match(line)
    if not m:
        return None
    y = int(m.group(1))
    mo = int(m.group(2) or m.group(4))
    d = int(m.group(3) or m.group(5))
    return _safe_date(y, mo, d), m.group(6)


def _resolve_today(today: datetime.date | None = None) -> datetime.date:
    if isinstance(today, datetime.date):
        return today
    raw = os.environ.get("IPLOT_CALENDAR_TODAY", "").strip()
    if raw:
        try:
            return diary.parse_date(raw)
        except ValueError:
            return datetime.date.today()
    return datetime.date.today()


def _looks_non_event(text: str, lines: list[str]) -> bool:
    if _LOG_LEVEL_BRACKET.search(text) or "Traceback (" in text:
        return True
    if _LOG_TS.search(text) and _LOG_LEVEL_TIME.search(text):
        return True
    if _is_table(lines):
        return True
    kv_hits = sum(
        1 for ln in lines if _KV_LINE.match(ln) and not re.match(r"^\d{4}[-/]\d{2}[-/]\d{2}", ln)
    )
    return kv_hits >= 2


def _parse_entries(
    raw_lines: list[str], today: datetime.date
) -> tuple[dict[datetime.date, list[str]], list[str]]:
    del today
    grouped: dict[datetime.date, list[str]] = {}
    unrecognized: list[str] = []
    for idx, raw in enumerate(raw_lines, 1):
        clean = raw.strip()
        if not clean:
            continue
        stripped = _LIST_PREFIX.sub("", clean)
        matched = _match_leading_date(stripped)
        if matched is None:
            unrecognized.append(f"第 {idx} 行未能辨識：{clean}")
            continue
        date, raw_note = matched
        note = raw_note.strip(" ,、:：-")
        if date is None or len(note) < 2 or _is_c5_log_line(clean):
            unrecognized.append(f"第 {idx} 行未能辨識：{clean}")
            continue
        grouped.setdefault(date, []).append(note)
    return grouped, unrecognized


def _read_exact_utf8(path: Path) -> tuple[bytes, str] | None:
    """讀取既有檔原始位元組並做嚴格 UTF-8 解碼；不存在回 (b"", "")，非 UTF-8 或讀不到回 None。"""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return b"", ""
    except OSError:
        return None
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _build_changes(base: Path, cal_root: Path, src: Path, grouped: dict[datetime.date, list[str]]):
    cid = hashlib.sha256(f"{src}|{sorted(d.isoformat() for d in grouped)}".encode()).hexdigest()[:12]
    stage_dir = base / ".local" / "stage" / cid
    changes: list[dict] = []
    details: list[str] = []
    added_by_date: dict[datetime.date, list[str]] = {}
    skipped_existing_count = 0
    non_utf8_days = 0
    for date in sorted(grouped):
        notes = grouped[date]
        iso = date.isoformat()
        target = diary.day_folder(cal_root, iso) / "行程.txt"
        got = _read_exact_utf8(target)
        if got is None:
            non_utf8_days += 1
            details.append(f"略過 {iso}：既有 行程.txt 不是 UTF-8，沒有動它")
            continue
        raw, old_text = got
        existing = {ln.strip() for ln in old_text.splitlines() if ln.strip()}
        seen = set(existing)
        to_add: list[str] = []
        skipped_existing: list[str] = []
        skipped_dup: list[str] = []
        for note in notes:
            key = note.strip()
            if key in existing:
                skipped_existing.append(note)
            elif key in seen:
                skipped_dup.append(note)
            else:
                seen.add(key)
                to_add.append(note)
        if to_add:
            added_by_date[date] = to_add
            payload = ("\n".join(to_add) + "\n").encode("utf-8")
            if target.is_file():
                sep = b"" if (not raw or raw.endswith((b"\n", b"\r"))) else b"\n"
                data = raw + sep + payload
                op = "modify"
                details.append(f"{iso} 保留既有內容並附加 {len(to_add)} 筆：{'、'.join(to_add)}")
            else:
                data = payload
                op = "create"
                details.append(f"{iso} 新增 {len(to_add)} 筆：{'、'.join(to_add)}")
            stage_dir.mkdir(parents=True, exist_ok=True)
            staged = stage_dir / f"{iso}_行程.txt"
            staged.write_bytes(data)
            changes.append({"op": op, "target": str(target), "staged": str(staged), "size": len(data)})
        if skipped_existing:
            skipped_existing_count += len(skipped_existing)
            details.append(f"{iso} 略過 {len(skipped_existing)} 筆（行事曆裡已經有了）：{'、'.join(skipped_existing)}")
        if skipped_dup:
            details.append(f"{iso} 略過 {len(skipped_dup)} 筆（檔案內重複）：{'、'.join(skipped_dup)}")
    return cid, changes, details, added_by_date, skipped_existing_count, non_utf8_days


def _update_counter(base: Path, mod_name: str, ev: dict) -> None:
    if ev["what"] == "喚回":
        if ev.get("module") == mod_name:
            st = _load_mind(base)
            rec = st["contexts"].setdefault(
                ev["context_key"], {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
            )
            rec["consecutive_rejects"] = 0
            _save_mind(base, st)
        return
    if mod_name not in ev.get("chain", []):
        return
    ck = ev.get("context_keys", {}).get(mod_name)
    if not ck:
        return
    st = _load_mind(base)
    rec = st["contexts"].setdefault(ck, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0})
    if ev.get("action") == "use":
        rec["accepts"] += 1
        rec["consecutive_rejects"] = 0
    elif ev.get("action") == "reject":
        rec["rejects"] += 1
        rec["consecutive_rejects"] += 1
    _save_mind(base, st)


def data_root(base: Path, settings_name: str) -> Path:
    return diary.load_root(base / settings_name, Path.home() / "Documents" / "行事曆")


def happened(app, event: dict, settings_name: str, today: datetime.date | None = None):
    what = event.get("what")
    base = Path(app.module.folder)
    if what in ("回饋", "喚回"):
        _update_counter(base, app.module.name, event)
        return None
    if what == "資料位置":
        return {"kind": "roots", "paths": [str(data_root(base, settings_name))]}
    if what != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    if app.module.name in event.get("chain", []):
        return {"kind": "pass"}

    src = Path(event["path"])
    try:
        text = diary.read_text(src)
    except OSError:
        return {"kind": "pass"}
    if not text:
        return {"kind": "pass"}

    raw_lines = text.splitlines()
    non_empty = [ln.strip() for ln in raw_lines if ln.strip()]
    if not non_empty or _looks_non_event(text, non_empty):
        return {"kind": "pass"}

    ref_today = _resolve_today(today)
    grouped, unrecognized = _parse_entries(raw_lines, ref_today)
    entry_count = sum(len(v) for v in grouped.values())
    if entry_count == 0 or (len(non_empty) >= 4 and entry_count / len(non_empty) < 0.35):
        return {"kind": "pass"}

    ctx = "calendar.text"
    rec = _load_mind(base)["contexts"].get(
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

    cal_root = data_root(base, settings_name)
    cid, changes, details, added_by_date, skipped_existing_count, non_utf8_days = _build_changes(
        base, cal_root, src, grouped
    )
    if not changes:
        if non_utf8_days == 0 and skipped_existing_count > 0:
            return {"kind": "done", "message": "這些行程已經在行事曆裡"}
        return {"kind": "pass"}
    confident = (
        all(d >= ref_today for d in added_by_date)
        and all(_HAS_HHMM.search(n) for ns in added_by_date.values() for n in ns)
    )
    details.extend(unrecognized)
    summary = (
        f"將 {next(iter(sorted(added_by_date))).isoformat()} 的行程記到行事曆"
        if len(added_by_date) == 1
        else f"將 {len(added_by_date)} 天的行程記到行事曆"
    )
    return {
        "kind": "card",
        "card_id": cid,
        "emit_type": EMITS,
        "summary": summary,
        "details": details,
        "context_key": ctx,
        "accepts": rec["accepts"],
        "rejects": rec["rejects"],
        "confident": confident,
        "changes": changes,
    }
