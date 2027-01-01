"""事件工作台核心邏輯：中性粗型別、多輪串接廣播、防代寫檢查、交易式套用與復原保護。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import secrets
import shutil
import stat
from pathlib import Path
from typing import Any

MAX_ROUNDS = 5
MAX_DONE_MESSAGE = 200
MAX_DEPTH = 6
ALLOWED_OPS = ("create", "modify")
EXEC_EXTS = {
    ".command", ".sh", ".bash", ".zsh", ".tool", ".app", ".exe", ".bat", ".cmd", ".com",
    ".ps1", ".vbs", ".js", ".jse", ".wsf", ".msi", ".scr", ".lnk", ".url", ".webloc",
    ".desktop", ".jar", ".py", ".pyw", ".pyz", ".scpt", ".applescript", ".workflow",
    ".terminal", ".pkg",
}
_HEAD_A = b"\xff\xd8\xff"
_HEAD_B = b"\x89\x50\x4e\x47\r\n\x1a\n"
_HEAD_C = (b"GIF87a", b"GIF89a")
_HEAD_D = (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftypmif1")


def sha256_file(path: Path) -> str | None:
    """回傳一般檔案的 SHA-256；不存在或非檔案回 None。"""
    if not path.is_file() or path.is_symlink():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_type_and_sig(path: Path) -> tuple[str, list[float], int]:
    """只依位元組標頭與 NUL 判斷中性粗型別，不解析任何領域格式。"""
    if path.is_dir():
        return "folder", [0.0] * 8, 0
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(4096)
    is_img = (
        head.startswith(_HEAD_A)
        or head.startswith(_HEAD_B)
        or head.startswith(_HEAD_C)
        or (len(head) >= 12 and head[4:12] in _HEAD_D)
    )
    if is_img:
        kind = "file.image"
    elif b"\x00" in head[:512]:
        kind = "file.binary"
    else:
        kind = "file.text"
    return kind, _byte_signature(head, size), size


def _byte_signature(head: bytes, size: int) -> list[float]:
    if not head:
        return [0.0] * 8
    n = float(len(head))
    ascii_cnt = sum(1 for b in head if 32 <= b < 127)
    digit_cnt = sum(1 for b in head if 48 <= b <= 57)
    return [
        round(ascii_cnt / n, 4),
        round(digit_cnt / n, 4),
        round(min(1.0, head.count(b"\n") / 40.0), 4),
        round(min(1.0, head.count(b",") / 40.0), 4),
        round(min(1.0, head.count(b"\t") / 40.0), 4),
        round(min(1.0, head.count(b";") / 40.0), 4),
        round(sum(1 for b in head if b >= 128) / n, 4),
        round(min(1.0, math.log1p(size) / 16.0), 4),
    ]


def _has_origin(home: Path, folder: Path) -> bool:
    cur = folder.resolve()
    top = home.resolve()
    while True:
        if (cur / ".origin").exists():
            return True
        if cur == top or cur.parent == cur:
            return False
        cur = cur.parent


def _is_plain_json(value: Any, depth: int = 0) -> bool:
    if depth > MAX_DEPTH:
        return False
    if value is None or isinstance(value, (bool, str, int, bytes)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_plain_json(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_plain_json(v, depth + 1) for k, v in value.items())
    return False


def _resolve_target(raw: str) -> Path | None:
    """解析尚未存在的目標路徑：防 .. 與中間符號連結逃逸。"""
    if not raw or "\x00" in raw:
        return None
    p = Path(raw)
    if not p.is_absolute() or ".." in p.parts:
        return None
    if p.exists() or p.is_symlink():
        return Path(os.path.realpath(p))
    tail: list[str] = []
    cur = p
    while not cur.exists() and not cur.is_symlink():
        if cur.parent == cur:
            return None
        tail.append(cur.name)
        cur = cur.parent
    base = Path(os.path.realpath(cur))
    for part in reversed(tail):
        if not part or part in (".", ".."):
            return None
        base = base / part
    return base


def _is_under(path: Path, root: Path) -> bool:
    rp = os.path.realpath(path)
    rr = os.path.realpath(root)
    return rp == rr or rp.startswith(rr + os.sep)


def _is_runnable(path: Path) -> bool:
    if path.suffix.lower() in EXEC_EXTS:
        return True
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and bool(st.st_mode & 0o111)


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _save_manifest(undo_dir: Path, manifest: dict[str, Any]) -> None:
    data = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    _write_atomic(undo_dir / "manifest.json", data)


def _is_nonneg_int(val: Any) -> bool:
    return type(val) is int and val >= 0


def _check_staged_file(sp: Path, stage_root: Path) -> bool:
    if not sp.is_absolute() or ".." in sp.parts:
        return False
    try:
        st = sp.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    if not _is_under(Path(os.path.realpath(sp)), stage_root):
        return False
    return not _is_runnable(sp)


def _valid_stage(res: dict[str, Any], info: Any) -> bool:
    req = ("emit_type", "path", "summary", "context_key", "details", "accepts", "rejects")
    if any(k not in res for k in req):
        return False
    if not all(isinstance(res[k], str) for k in ("emit_type", "path", "summary", "context_key")):
        return False
    if not isinstance(res["details"], list) or not all(isinstance(d, str) for d in res["details"]):
        return False
    if not _is_nonneg_int(res["accepts"]) or not _is_nonneg_int(res["rejects"]):
        return False
    return _check_staged_file(Path(res["path"]), Path(info.folder, ".local", "stage"))


def _valid_hidden(res: dict[str, Any]) -> bool:
    req = ("emit_type", "context_key", "summary", "rejects", "consecutive_rejects")
    if any(k not in res for k in req):
        return False
    return (
        all(isinstance(res[k], str) for k in ("emit_type", "context_key", "summary"))
        and _is_nonneg_int(res["rejects"])
        and _is_nonneg_int(res["consecutive_rejects"])
    )


def _valid_card_shape(res: dict[str, Any]) -> bool:
    req = ("emit_type", "summary", "details", "context_key", "accepts", "rejects", "changes")
    if any(k not in res for k in req):
        return False
    if not all(isinstance(res[k], str) for k in ("emit_type", "summary", "context_key")):
        return False
    if not res["summary"].strip():
        return False
    if not isinstance(res["details"], list) or not all(isinstance(d, str) for d in res["details"]):
        return False
    if not _is_nonneg_int(res["accepts"]) or not _is_nonneg_int(res["rejects"]):
        return False
    return isinstance(res["changes"], list) and len(res["changes"]) > 0


def _rank_key(item: dict[str, Any]) -> tuple[bool, float, int, str, str, str, str]:
    acc, rej = item["accepts"], item["rejects"]
    score = (acc + 1) / (acc + rej + 2)
    chain = item["chain"]
    targets = "|".join(c["target"] for c in item["changes"])
    return (not item["confident"], -score, len(chain), "|".join(chain), item["emit_type"], item["input_path"], targets)


def _merge_ctx_keys(dst: dict[str, list[str]], src: dict[str, str]) -> None:
    for mod, ck in src.items():
        if not ck:
            continue
        bucket = dst.setdefault(mod, [])
        if ck not in bucket:
            bucket.append(ck)


def _remove_created_empty_dirs(created_dirs: list[str]) -> None:
    """只移除 manifest 記錄之本次新建資料夾（由深到淺且必須為空），絕不碰原本就存在的空資料夾。"""
    for raw in sorted(set(created_dirs), key=lambda p: len(Path(p).parts), reverse=True):
        folder = Path(raw)
        if folder.is_dir() and not folder.is_symlink():
            with contextlib.suppress(OSError):
                folder.rmdir()


def _clean_done_message(res: dict[str, Any]) -> str | None:
    raw = res.get("message")
    if not isinstance(raw, str):
        return None
    msg = " ".join(raw.split())
    if not msg:
        return None
    return f"{msg[:MAX_DONE_MESSAGE]}…" if len(msg) > MAX_DONE_MESSAGE else msg


def _strip_private(obj: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in obj.items() if not k.startswith("_")}
    if "alternatives" in out:
        out["alternatives"] = [
            {k: v for k, v in a.items() if not k.startswith("_")} for a in out["alternatives"]
        ]
    return out


class Session:
    """管理單次工作台狀態：投入、防代寫、批次合併、替代做法切換、套用與復原。"""

    def __init__(self, app: Any, state_dir: Path | None = None) -> None:
        self.app = app
        self.state_dir = state_dir or Path(app.module.folder, ".local")
        self.undo_root = self.state_dir / "undo"
        self._seq = 0
        self._cards: dict[str, dict[str, Any]] = {}
        self._hidden: list[dict[str, Any]] = []
        self._notices: list[str] = []
        self._unknown_items: list[dict[str, str]] = []
        self._done_items: list[dict[str, str]] = []
        self._blocked_modules: list[str] = []
        self._module_roots: dict[str, list[str]] = {}
        self._status = "idle"
        self._last_inputs: list[Path] = []

    def _next_id(self) -> str:
        self._seq += 1
        return secrets.token_hex(8)

    def _unique_card_id(self) -> str:
        cid = self._next_id()
        while cid in self._cards or (self.undo_root / cid).exists():
            cid = self._next_id()
        return cid

    def _add_notice(self, message: str) -> None:
        if message and message not in self._notices:
            self._notices.append(message)

    def _check_external_providers(self) -> list[str]:
        providers = self.app.providers("event.happened")
        return [m.name for m in providers if _has_origin(self.app.home, m.folder)]

    def _safe_root_path(self, raw: str) -> str | None:
        tp = _resolve_target(raw)
        if tp is None:
            return None
        real = os.path.realpath(tp)
        home_real = os.path.realpath(self.app.home)
        mods_dir = Path(self.app.home, "modules")
        if real == os.path.sep or real == home_real:
            return None
        if _is_under(tp, mods_dir) or _is_under(mods_dir, tp):
            return None
        return real

    def _refresh_module_roots(self) -> None:
        self._module_roots = {}
        if self._check_external_providers():
            return
        for info, res in self._safe_call_all({"what": "資料位置"}):
            if res is None:
                self._add_notice(f"「{info.name}」執行時沒有順利完成（已略過），其他結果不受影響")
                continue
            if not isinstance(res, dict) or not _is_plain_json(res):
                self._add_notice(f"「{info.name}」回傳的資料位置格式不合契約（已略過），其他結果不受影響")
                continue
            if res.get("kind") == "pass":
                continue
            if res.get("kind") != "roots" or not isinstance(res.get("paths"), list):
                self._add_notice(f"「{info.name}」回傳的資料位置格式不合契約（已略過），其他結果不受影響")
                continue
            if _has_origin(self.app.home, info.folder):
                continue
            safe = [r for p in res["paths"] if isinstance(p, str) and (r := self._safe_root_path(p))]
            if safe:
                self._module_roots[info.name] = list(dict.fromkeys(safe))

    def _target_allowed(self, target: Path, parent_dir: Path, mod_name: str) -> bool:
        if _is_under(target, Path(self.app.home, "modules")):
            return False
        if os.path.realpath(target) == os.path.realpath(Path(self.app.home, "main.py")):
            return False
        if _is_under(target, parent_dir):
            return True
        return any(_is_under(target, Path(r)) for r in self._module_roots.get(mod_name, []))

    def _validate_changes(
        self, res: dict[str, Any], info: Any, parent_dir: Path, src_path: Path
    ) -> list[dict[str, Any]] | None:
        stage_root = Path(info.folder, ".local", "stage")
        input_hash = sha256_file(src_path)
        parsed: list[dict[str, Any]] = []
        for ch in res["changes"]:
            if not isinstance(ch, dict) or ch.get("op") not in ALLOWED_OPS:
                return None
            raw_t, raw_s, sz = ch.get("target"), ch.get("staged"), ch.get("size")
            if not isinstance(raw_t, str) or not isinstance(raw_s, str) or not _is_nonneg_int(sz):
                return None
            sp = Path(raw_s)
            if not _check_staged_file(sp, stage_root):
                return None
            tp = _resolve_target(raw_t)
            if tp is None or tp.is_dir() or not self._target_allowed(tp, parent_dir, info.name):
                return None
            if _is_runnable(tp):
                return None
            parsed.append({
                "op": ch["op"],
                "target": str(tp),
                "staged": str(Path(os.path.realpath(sp))),
                "size": sp.stat().st_size,
                "input_path": str(src_path),
                "parent_dir": str(parent_dir),
                "input_sha256": input_hash,
                "before_sha256": sha256_file(tp),
                "staged_sha256": sha256_file(sp),
            })
        return parsed

    def _safe_call_all(self, event: dict[str, Any]) -> list[tuple[Any, Any]]:
        try:
            return list(self.app.each("event.happened", event))
        except Exception as exc:  # noqa: BLE001  單次廣播例外轉成白話提示
            self._add_notice(f"這次執行時發生錯誤（{type(exc).__name__}），其他結果不受影響")
            return []

    def _expand_inputs(self, raw_paths: list[Path]) -> list[Path]:
        expanded: list[Path] = []
        for p in raw_paths:
            if not p.exists():
                self._add_notice(f"找不到檔案：{p.name}（已略過）")
                continue
            if p.is_dir():
                children = sorted(c for c in p.iterdir() if c.is_file() and not c.name.startswith("."))
                if not children:
                    self._add_notice(f"資料夾是空的：{p.name}")
                expanded.extend(children)
            else:
                expanded.append(p)
        return expanded

    def _process_one_input(
        self, src: Path, event_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
        ftype, sig, size = _detect_type_and_sig(src)
        parent_dir = Path(os.path.realpath(src.parent))
        frontier: list[dict[str, Any]] = [{
            "what": "輸入",
            "event_id": event_id,
            "type": ftype,
            "path": str(src),
            "source_path": str(src),
            "parent_dir": str(parent_dir),
            "name": src.name,
            "ext": src.suffix.lower(),
            "size": size,
            "sig": sig,
            "chain": [],
            "prev_module": "<input>",
            "context_keys": {},
            "confident": True,
        }]
        proposals: list[dict[str, Any]] = []
        hidden: list[dict[str, Any]] = []
        done_items: list[dict[str, str]] = []
        seen_stage: set[tuple[str, tuple[str, ...]]] = set()

        for _ in range(MAX_ROUNDS):
            next_frontier: list[dict[str, Any]] = []
            for ev in frontier:
                p_sub, h_sub, d_sub, st_sub = self._broadcast_step(ev, src, parent_dir, seen_stage)
                proposals.extend(p_sub)
                hidden.extend(h_sub)
                self._merge_done_items(done_items, d_sub)
                next_frontier.extend(st_sub)
            if not next_frontier:
                break
            frontier = next_frontier
        return proposals, hidden, done_items

    @staticmethod
    def _merge_done_items(dst: list[dict[str, str]], src: list[dict[str, str]]) -> None:
        seen = {(d["path"], d["module"], d["message"]) for d in dst}
        for item in src:
            key = (item["path"], item["module"], item["message"])
            if key not in seen:
                seen.add(key)
                dst.append(item)

    def _broadcast_step(
        self,
        ev: dict[str, Any],
        src: Path,
        parent_dir: Path,
        seen_stage: set[tuple[str, tuple[str, ...]]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]], list[dict[str, Any]]]:
        proposals: list[dict[str, Any]] = []
        hidden: list[dict[str, Any]] = []
        done_items: list[dict[str, str]] = []
        next_ev: list[dict[str, Any]] = []
        send_ev = {k: v for k, v in ev.items() if k != "context_keys"}
        for info, res in self._safe_call_all(send_ev):
            if res is None:
                self._add_notice(f"「{info.name}」執行時沒有順利完成（已略過），其他結果不受影響")
                continue
            if not isinstance(res, dict) or not _is_plain_json(res):
                self._add_notice(f"「{info.name}」回傳的資料格式不合契約（已略過），其他結果不受影響")
                continue
            kind = res.get("kind")
            if kind == "pass":
                continue
            if kind == "done":
                self._handle_done(info, res, src, done_items)
            elif kind == "hidden":
                self._handle_hidden(info, res, hidden)
            elif kind == "stage":
                self._handle_stage(info, res, ev, seen_stage, next_ev)
            elif kind == "card":
                self._handle_card(info, res, ev, src, parent_dir, proposals)
            else:
                self._add_notice(f"「{info.name}」回傳了看不懂的種類（已略過），其他結果不受影響")
        return proposals, hidden, done_items, next_ev

    def _handle_done(
        self, info: Any, res: dict[str, Any], src: Path, done_items: list[dict[str, str]]
    ) -> None:
        msg = _clean_done_message(res)
        if msg is None:
            self._add_notice(f"「{info.name}」的完成說明格式不合契約（已略過），其他結果不受影響")
            return
        done_items.append({"name": src.name, "path": str(src), "module": info.name, "message": msg})

    def _handle_hidden(self, info: Any, res: dict[str, Any], hidden: list[dict[str, Any]]) -> None:
        if not _valid_hidden(res):
            self._add_notice(f"「{info.name}」的隱藏項目格式不對（已略過），其他結果不受影響")
            return
        hidden.append({
            "module": info.name,
            "emit_type": res["emit_type"],
            "context_key": res["context_key"],
            "summary": res["summary"],
            "rejects": res["rejects"],
            "consecutive_rejects": res["consecutive_rejects"],
        })

    def _handle_stage(
        self,
        info: Any,
        res: dict[str, Any],
        ev: dict[str, Any],
        seen_stage: set[tuple[str, tuple[str, ...]]],
        next_ev: list[dict[str, Any]],
    ) -> None:
        if info.name in ev["chain"] or not _valid_stage(res, info):
            self._add_notice(f"「{info.name}」的中間產物格式或位置不合規定（已略過），其他結果不受影響")
            return
        chain = [*ev["chain"], info.name]
        key = (res["emit_type"], tuple(chain))
        if key in seen_stage:
            return
        seen_stage.add(key)
        ctx_map = {**ev["context_keys"], info.name: res["context_key"]}
        stage_conf = bool(ev.get("confident", True)) and (res.get("confident") is True)
        next_ev.append({
            **ev,
            "what": "產物",
            "type": res["emit_type"],
            "path": res["path"],
            "chain": chain,
            "prev_module": info.name,
            "context_keys": ctx_map,
            "confident": stage_conf,
        })

    def _handle_card(
        self,
        info: Any,
        res: dict[str, Any],
        ev: dict[str, Any],
        src: Path,
        parent_dir: Path,
        proposals: list[dict[str, Any]],
    ) -> None:
        if info.name in ev["chain"] or not _valid_card_shape(res):
            self._add_notice(f"「{info.name}」的卡片格式不合契約（已略過），其他結果不受影響")
            return
        parsed = self._validate_changes(res, info, parent_dir, src)
        if parsed is None:
            self._add_notice(f"「{info.name}」想動到不允許的位置或資料夾（已拒絕寫入），其他結果不受影響")
            return
        chain = [*ev["chain"], info.name]
        ctx_map = {**ev["context_keys"], info.name: res["context_key"]}
        proposals.append({
            "raw_id": self._next_id(),
            "emit_type": res["emit_type"],
            "chain": chain,
            "summary": res["summary"],
            "details": list(res["details"]),
            "context_key": res["context_key"],
            "context_keys": ctx_map,
            "accepts": res["accepts"],
            "rejects": res["rejects"],
            "confident": bool(ev.get("confident", True)) and (res.get("confident") is True),
            "changes": parsed,
            "input_path": str(src),
        })

    def _build_batch_alts(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        grouped: dict[tuple[tuple[str, ...], str, bool], dict[int, dict[str, Any]]] = {}
        for idx, slot in enumerate(items):
            for alt in sorted(slot["alts"], key=_rank_key):
                sig = (tuple(alt["chain"]), alt["emit_type"], bool(alt["confident"]))
                grouped.setdefault(sig, {}).setdefault(idx, alt)
        n = len(items)
        out: list[dict[str, Any]] = []
        for sig in sorted(grouped):
            picked_map = grouped[sig]
            ordered = [picked_map[i] for i in sorted(picked_map)]
            first = ordered[0]
            k = len(ordered)
            changes = [ch for a in ordered for ch in a["changes"]]
            if k == n:
                summary = f"{first['summary']}（共 {len(changes)} 個檔案）" if len(changes) > 1 else first["summary"]
            else:
                summary = f"{first['summary']}（僅適用其中 {k}/{n} 個檔案，其餘 {n - k} 個保留原本做法）"
            out.append({
                "alt_id": self._next_id(),
                "chain": list(first["chain"]),
                "summary": summary,
                "details": [d for a in ordered for d in a["details"]],
                "context_key": first["context_key"],
                "context_keys": dict(first["context_keys"]),
                "confident": bool(first["confident"]),
                "changes": changes,
                "inputs": [a["input_path"] for a in ordered],
                "emit_type": first["emit_type"],
                "file_count": len(changes),
                "total_size": sum(c["size"] for c in changes),
                "_alt_map": picked_map,
            })
        return out

    def _materialize_card(
        self, items: list[dict[str, Any]], reuse_id: str | None = None, force_expand: bool = False
    ) -> dict[str, Any]:
        winners = [slot["winner"] for slot in items]
        first = winners[0]
        changes = [ch for w in winners for ch in w["changes"]]
        ctx_all: dict[str, list[str]] = {}
        for w in winners:
            _merge_ctx_keys(ctx_all, w["context_keys"])
        conf = bool(first["confident"])
        summary = f"{first['summary']}（共 {len(changes)} 個檔案）" if len(changes) > 1 else first["summary"]
        return {
            "card_id": reuse_id or self._unique_card_id(),
            "emit_type": first["emit_type"],
            "chain": list(first["chain"]),
            "summary": summary,
            "details": [d for w in winners for d in w["details"]],
            "context_key": first["context_key"],
            "context_keys": dict(first["context_keys"]),
            "context_keys_all": ctx_all,
            "confident": conf,
            "expanded": conf or force_expand,
            "changes": changes,
            "inputs": [w["input_path"] for w in winners],
            "file_count": len(changes),
            "total_size": sum(c["size"] for c in changes),
            "alternatives": self._build_batch_alts(items),
            "status": "proposed",
            "message": "",
            "_items": items,
        }

    def _group_slots(
        self, slots: list[dict[str, Any]], reuse_id: str | None = None, force_expand: bool = False
    ) -> list[dict[str, Any]]:
        ordered = sorted(slots, key=lambda s: _rank_key(s["winner"]))
        buckets: list[tuple[dict[str, Any], set[str], list[dict[str, Any]]]] = []
        for slot in ordered:
            w = slot["winner"]
            w_targets = {c["target"] for c in w["changes"]}
            placed = False
            for head, targets, grp in buckets:
                same_sig = (
                    tuple(head["chain"]) == tuple(w["chain"])
                    and head["emit_type"] == w["emit_type"]
                    and head["confident"] == w["confident"]
                )
                if same_sig and not (targets & w_targets):
                    grp.append(slot)
                    targets.update(w_targets)
                    placed = True
                    break
            if not placed:
                buckets.append((w, set(w_targets), [slot]))
        only_id = reuse_id if len(buckets) == 1 else None
        return [
            self._materialize_card(grp, reuse_id=only_id, force_expand=force_expand) for _, _, grp in buckets
        ]

    def _group_proposals(
        self, proposals: list[dict[str, Any]], force_expand: bool = False
    ) -> list[dict[str, Any]]:
        """確定性排序、同輸入同型別留替代方案、同模組鏈與把握度無目標衝突時合併為批次卡。"""
        by_slot: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for p in proposals:
            by_slot.setdefault((p["input_path"], p["emit_type"]), []).append(p)
        slots: list[dict[str, Any]] = []
        for items in by_slot.values():
            ordered = sorted(items, key=_rank_key)
            slots.append({"winner": ordered[0], "alts": ordered[1:]})
        return self._group_slots(slots, force_expand=force_expand)

    def ingest(
        self, paths: list[Path], *, expand_match: set[tuple[str, str]] | None = None
    ) -> dict[str, Any]:
        kept_applied = {
            cid: c for cid, c in self._cards.items() if c["status"] in ("applied", "partial_reverted")
        }
        self._notices = []
        self._unknown_items = []
        self._done_items = []
        self._hidden = []
        self._blocked_modules = []
        self._last_inputs = [Path(p) for p in paths]

        blocked = self._check_external_providers()
        if blocked:
            self._cards = kept_applied
            self._blocked_modules = blocked
            self._status = "blocked_external"
            self._add_notice(f"有從外面裝來的模組想參與，這一版還不支援：{'、'.join(blocked)}")
            return self.snapshot()

        self._refresh_module_roots()
        expanded = self._expand_inputs(self._last_inputs)
        all_props: list[dict[str, Any]] = []
        seen_hidden: dict[tuple[str, str], dict[str, Any]] = {}
        for p in expanded:
            props, hid, done_list = self._process_one_input(p, self._next_id())
            all_props.extend(props)
            self._merge_done_items(self._done_items, done_list)
            for h in hid:
                seen_hidden[(h["module"], h["context_key"])] = h
            if not props and not hid and not done_list:
                ftype, _, _ = _detect_type_and_sig(p)
                self._unknown_items.append({"name": p.name, "type": ftype})

        new_cards = {card["card_id"]: card for card in self._group_proposals(all_props)}
        if expand_match:
            for card in new_cards.values():
                hit_top = any(ck in card["context_keys_all"].get(mod, []) for mod, ck in expand_match)
                hit_alt = any(
                    ck == alt["context_keys"].get(mod) for alt in card["alternatives"] for mod, ck in expand_match
                )
                if hit_top or hit_alt:
                    card["expanded"] = True
        self._cards = {**new_cards, **kept_applied}
        self._hidden = list(seen_hidden.values())
        if self._unknown_items and (self._cards or self._hidden or self._done_items):
            names = "、".join(f"{x['name']}（{x['type']}）" for x in self._unknown_items)
            self._add_notice(f"這個還沒人會：{names}")
        self._refresh_status()
        return self.snapshot()

    def _refresh_status(self) -> None:
        has_proposed = any(c["status"] == "proposed" for c in self._cards.values())
        for cond, status in (
            (self._blocked_modules, "blocked_external"),
            (has_proposed, "cards"),
            (self._hidden, "hidden_only"),
            (self._unknown_items, "unknown"),
            (self._done_items, "done"),
            (self._cards, "cards"),
        ):
            if cond:
                self._status = status
                return
        self._status = "idle"

    def _send_feedback(self, card: dict[str, Any], action: str) -> None:
        if self._check_external_providers():
            return
        all_map: dict[str, list[str]] = card.get("context_keys_all") or {
            k: [v] for k, v in card["context_keys"].items()
        }
        rounds = max((len(vs) for vs in all_map.values()), default=0)
        for idx in range(rounds):
            round_map = {m: vs[idx] for m, vs in all_map.items() if idx < len(vs)}
            self._safe_call_all({
                "what": "回饋",
                "action": action,
                "context_keys": round_map,
                "chain": list(card["chain"]),
                "card_id": card["card_id"],
            })

    def _check_apply_fresh(self, card: dict[str, Any]) -> str:
        for ch in card["changes"]:
            if sha256_file(Path(ch["staged"])) != ch["staged_sha256"]:
                return "tampered"
        for ch in card["changes"]:
            tp = Path(ch["target"])
            if tp.exists() and tp.is_dir():
                return "dir_target"
            ip = Path(ch["input_path"])
            if sha256_file(tp) != ch["before_sha256"] or sha256_file(ip) != ch["input_sha256"]:
                return "expired"
        return "ok"

    def _rebuild_expired(self, card: dict[str, Any]) -> None:
        was_expanded = bool(card.get("expanded", False))
        inp_paths = [Path(p) for p in dict.fromkeys(card["inputs"])]
        self._cards.pop(card["card_id"], None)
        self._refresh_module_roots()
        all_props: list[dict[str, Any]] = []
        for ip in inp_paths:
            if ip.exists():
                props, _, done_list = self._process_one_input(ip, self._next_id())
                all_props.extend(props)
                self._merge_done_items(self._done_items, done_list)
        rebuilt_map = {
            c["card_id"]: c for c in self._group_proposals(all_props, force_expand=was_expanded)
        }
        self._cards = {**rebuilt_map, **self._cards}
        self._add_notice("預覽已過期，已重新產生")
        self._refresh_status()

    def _allocate_undo_dir(self, preferred_id: str) -> tuple[str, Path]:
        self.undo_root.mkdir(parents=True, exist_ok=True)
        undo_id = preferred_id
        while True:
            candidate = self.undo_root / undo_id
            try:
                candidate.mkdir(parents=False, exist_ok=False)
                return undo_id, candidate
            except FileExistsError:
                undo_id = self._unique_card_id()

    def _write_undo_and_apply(self, card: dict[str, Any]) -> bool:
        undo_id, undo_dir = self._allocate_undo_dir(card["card_id"])
        card["_undo_id"] = undo_id
        entries: list[dict[str, Any]] = []
        created_dirs: list[str] = []
        for idx, ch in enumerate(card["changes"]):
            tp = Path(ch["target"])
            existed = tp.exists()
            backup_name = None
            if existed:
                backup_name = f"bak_{idx}"
                shutil.copy2(tp, undo_dir / backup_name)
            parent = tp.parent
            while not parent.exists() and parent.parent != parent:
                if str(parent) not in created_dirs:
                    created_dirs.append(str(parent))
                parent = parent.parent
            entries.append({
                "target": str(tp),
                "parent_dir": ch["parent_dir"],
                "existed": existed,
                "before_sha256": ch["before_sha256"],
                "backup": backup_name,
                "after_sha256": None,
                "applied": False,
                "reverted": False,
            })

        manifest = {
            "card_id": card["card_id"],
            "undo_id": undo_id,
            "state": "applying",
            "entries": entries,
            "created_dirs": created_dirs,
        }
        _save_manifest(undo_dir, manifest)

        applied_idx: list[int] = []
        try:
            for idx, ch in enumerate(card["changes"]):
                tp = Path(ch["target"])
                data = Path(ch["staged"]).read_bytes()
                _write_atomic(tp, data)
                entries[idx]["applied"] = True
                entries[idx]["after_sha256"] = sha256_file(tp)
                applied_idx.append(idx)
                _save_manifest(undo_dir, manifest)
        except OSError as exc:
            self._rollback_entries(undo_dir, entries, applied_idx, created_dirs)
            manifest["state"] = "rolled_back"
            _save_manifest(undo_dir, manifest)
            self._add_notice(f"寫入時發生問題（{type(exc).__name__}），已全部復原")
            return False

        manifest["state"] = "applied"
        _save_manifest(undo_dir, manifest)
        return True

    def _rollback_entries(
        self, undo_dir: Path, entries: list[dict[str, Any]], idxs: list[int], created_dirs: list[str]
    ) -> None:
        for idx in reversed(idxs):
            ent = entries[idx]
            tp = Path(ent["target"])
            if ent["existed"] and ent["backup"]:
                shutil.copy2(undo_dir / ent["backup"], tp)
            else:
                tp.unlink(missing_ok=True)
            ent["reverted"] = True
        _remove_created_empty_dirs(created_dirs)

    def use(self, card_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if not card or card["status"] != "proposed":
            return self.snapshot()
        blocked = self._check_external_providers()
        if blocked:
            self._add_notice(f"有從外面裝來的模組想參與，這一版還不支援：{'、'.join(blocked)}")
            return self.snapshot()

        fresh = self._check_apply_fresh(card)
        if fresh in ("tampered", "dir_target"):
            msg = "目標位置已變成資料夾，已拒絕寫入" if fresh == "dir_target" else "暫存檔內容已變動，已拒絕寫入"
            card["status"] = "rejected_unsafe"
            card["message"] = msg
            self._add_notice(msg)
            return self.snapshot()
        if fresh == "expired":
            self._rebuild_expired(card)
            return self.snapshot()

        if not self._write_undo_and_apply(card):
            return self.snapshot()
        for ch in card["changes"]:
            with contextlib.suppress(OSError):
                Path(ch["staged"]).unlink(missing_ok=True)
        card["status"] = "applied"
        card["message"] = "已套用完成，可以打開或復原"
        self._send_feedback(card, "use")
        return self.snapshot()

    def reject(self, card_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if not card or card["status"] != "proposed":
            return self.snapshot()
        for ch in card["changes"]:
            with contextlib.suppress(OSError):
                Path(ch["staged"]).unlink(missing_ok=True)
        card["status"] = "dismissed"
        card["message"] = "這次先不用，原檔沒有動"
        self._send_feedback(card, "reject")
        return self.snapshot()

    def revert(self, card_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if not card or card["status"] not in ("applied", "partial_reverted"):
            return self.snapshot()
        undo_dir = self.undo_root / (card.get("_undo_id") or card_id)
        manifest_path = undo_dir / "manifest.json"
        if not manifest_path.exists():
            card["message"] = "找不到復原紀錄，沒有動任何檔案"
            self._add_notice(card["message"])
            return self.snapshot()

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        kept_msgs: list[str] = []
        for ent in reversed(manifest["entries"]):
            if not ent.get("applied", True) or ent.get("reverted", False):
                continue
            tp = Path(ent["target"])
            if sha256_file(tp) != ent["after_sha256"]:
                kept_msgs.append(f"這個檔你後來改過，沒有動它：{tp.name}")
                continue
            if ent["existed"] and ent["backup"]:
                _write_atomic(tp, (undo_dir / ent["backup"]).read_bytes())
            else:
                tp.unlink(missing_ok=True)
            ent["reverted"] = True

        _remove_created_empty_dirs(manifest.get("created_dirs", []))
        manifest["state"] = "partial_reverted" if kept_msgs else "reverted"
        _save_manifest(undo_dir, manifest)
        if kept_msgs:
            msg = "；".join(kept_msgs)
            card["status"] = "partial_reverted"
            card["message"] = msg
            self._add_notice(msg)
        else:
            card["status"] = "reverted"
            card["message"] = "已復原到套用前的樣子"
        return self.snapshot()

    def expand(self, card_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if card and card["status"] == "proposed":
            card["expanded"] = True
        return self.snapshot()

    def choose_alt(self, card_id: str, alt_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if not card or card["status"] != "proposed":
            return self.snapshot()
        picked = next((a for a in card["alternatives"] if a["alt_id"] == alt_id), None)
        if picked is None:
            return self.snapshot()
        was_expanded = bool(card.get("expanded", False))
        alt_map: dict[int, dict[str, Any]] = picked["_alt_map"]
        switched_slots: list[dict[str, Any]] = []
        stayed_slots: list[dict[str, Any]] = []
        for idx, slot in enumerate(card["_items"]):
            if idx in alt_map:
                chosen = alt_map[idx]
                rest = [a for a in slot["alts"] if a["raw_id"] != chosen["raw_id"]]
                rest.append(slot["winner"])
                switched_slots.append({"winner": chosen, "alts": rest})
            else:
                stayed_slots.append(slot)

        self._cards.pop(card_id, None)
        reuse = card_id if not stayed_slots else None
        created = (
            self._group_slots(switched_slots, reuse_id=reuse, force_expand=was_expanded)
            + self._group_slots(stayed_slots, force_expand=was_expanded)
        )
        self._cards = {**{c["card_id"]: c for c in created}, **self._cards}
        self._refresh_status()
        return self.snapshot()

    def restore_hidden(self, module_name: str, context_key: str) -> dict[str, Any]:
        blocked = self._check_external_providers()
        if blocked:
            self._add_notice(f"有從外面裝來的模組想參與，這一版還不支援：{'、'.join(blocked)}")
            return self.snapshot()
        self._safe_call_all({"what": "喚回", "context_key": context_key, "module": module_name})
        if self._last_inputs:
            return self.ingest(self._last_inputs, expand_match={(module_name, context_key)})
        self._hidden = [
            h for h in self._hidden if not (h["module"] == module_name and h["context_key"] == context_key)
        ]
        self._refresh_status()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        notice_text = ""
        if self._status == "blocked_external":
            notice_text = f"有從外面裝來的模組想參與，這一版還不支援：{'、'.join(self._blocked_modules)}"
        elif self._status == "unknown":
            names = "、".join(f"{x['name']}（{x['type']}）" for x in self._unknown_items)
            notice_text = f"這個還沒人會：{names}"
        elif self._status == "hidden_only":
            notice_text = f"目前沒有主動建議，「已藏起（{len(self._hidden)}）」內有可叫回的項目"

        return {
            "status": self._status,
            "notice_text": notice_text,
            "notices": list(self._notices),
            "cards": [_strip_private(c) for c in self._cards.values()],
            "hidden": list(self._hidden),
            "done_items": list(self._done_items),
            "unknown_items": list(self._unknown_items),
            "blocked_modules": list(self._blocked_modules),
        }
