"""事件工作台核心邏輯：中性粗型別、多輪廣播、防代寫檢查、交易式套用與復原保護。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import shutil
import stat
from pathlib import Path
from typing import Any

MAX_ROUNDS = 5
MAX_DEPTH = 6
ALLOWED_OPS = ("create", "modify")
# 與守門一致之可執行副檔名集合（不允許透過卡片寫入可直接執行檔）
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
    # 若為一般文字，只計數常見位元組出現頻率（不解析領域格式）
    if is_img:
        kind = "file.image"
    elif b"\x00" in head[:512]:
        kind = "file.binary"
    else:
        kind = "file.text"
    sig = _byte_signature(head, size)
    return kind, sig, size


def _byte_signature(head: bytes, size: int) -> list[float]:
    if not head:
        return [0.0] * 8
    n = float(len(head))
    ascii_cnt = sum(1 for b in head if 32 <= b < 127)
    digit_cnt = sum(1 for b in head if 48 <= b <= 57)
    nl_cnt = head.count(b"\n")
    comma_cnt = head.count(b",")
    tab_cnt = head.count(b"\t")
    semi_cnt = head.count(b";")
    hi_cnt = sum(1 for b in head if b >= 128)
    size_norm = min(1.0, math.log1p(size) / 16.0)
    return [
        round(ascii_cnt / n, 4),
        round(digit_cnt / n, 4),
        round(min(1.0, nl_cnt / 40.0), 4),
        round(min(1.0, comma_cnt / 40.0), 4),
        round(min(1.0, tab_cnt / 40.0), 4),
        round(min(1.0, semi_cnt / 40.0), 4),
        round(hi_cnt / n, 4),
        round(size_norm, 4),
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
        return all(
            isinstance(k, str) and _is_plain_json(v, depth + 1) for k, v in value.items()
        )
    return False


def _resolve_target(raw: str) -> Path | None:
    """解析尚未存在的目標路徑：防 .. 與中間符號連結逃逸。"""
    if not raw or "\x00" in raw:
        return None
    p = Path(raw)
    if not p.is_absolute() or ".." in p.parts:
        return None
    if p.exists() or p.is_symlink():
        if p.is_symlink():
            return Path(os.path.realpath(p))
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


def _valid_stage(res: dict[str, Any], info: Any) -> bool:
    req = ("emit_type", "path", "summary", "context_key", "details", "accepts", "rejects")
    if any(k not in res for k in req):
        return False
    if not isinstance(res["emit_type"], str) or not isinstance(res["path"], str):
        return False
    if not isinstance(res["summary"], str) or not isinstance(res["context_key"], str):
        return False
    if not isinstance(res["details"], list) or not all(isinstance(d, str) for d in res["details"]):
        return False
    if not _is_nonneg_int(res["accepts"]) or not _is_nonneg_int(res["rejects"]):
        return False
    sp = Path(res["path"])
    stage_root = Path(info.folder, ".local", "stage")
    return _check_staged_file(sp, stage_root)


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


def _valid_hidden(res: dict[str, Any]) -> bool:
    req = ("emit_type", "context_key", "summary", "rejects", "consecutive_rejects")
    if any(k not in res for k in req):
        return False
    return (
        isinstance(res["emit_type"], str)
        and isinstance(res["context_key"], str)
        and isinstance(res["summary"], str)
        and _is_nonneg_int(res["rejects"])
        and _is_nonneg_int(res["consecutive_rejects"])
    )


def _valid_card_shape(res: dict[str, Any]) -> bool:
    req = ("emit_type", "summary", "details", "context_key", "accepts", "rejects", "changes")
    if any(k not in res for k in req):
        return False
    if not isinstance(res["emit_type"], str) or not isinstance(res["summary"], str):
        return False
    if not res["summary"].strip() or not isinstance(res["context_key"], str):
        return False
    if not isinstance(res["details"], list) or not all(isinstance(d, str) for d in res["details"]):
        return False
    if not _is_nonneg_int(res["accepts"]) or not _is_nonneg_int(res["rejects"]):
        return False
    return isinstance(res["changes"], list) and len(res["changes"]) > 0


def _rank_key(item: dict[str, Any]) -> tuple[float, int, str, str]:
    acc = item["accepts"]
    rej = item["rejects"]
    score = (acc + 1) / (acc + rej + 2)
    chain = item["chain"]
    return (-score, len(chain), "|".join(chain), item["raw_id"])


def _safe_remove_empty_parents(folder: Path, stop_at: list[Path]) -> None:
    cur = folder
    stops = {os.path.realpath(s) for s in stop_at}
    while os.path.realpath(cur) not in stops and cur.parent != cur:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


class Session:
    """管理單次工作台狀態：投入、防代寫、合併、套用、復原與已藏起。"""

    def __init__(self, app: Any, state_dir: Path | None = None) -> None:
        self.app = app
        self.state_dir = state_dir or Path(app.module.folder, ".local")
        self.undo_root = self.state_dir / "undo"
        self.allowed_path = self.state_dir / "allowed_dirs.json"
        self._seq = 0
        self._cards: dict[str, dict[str, Any]] = {}
        self._hidden: list[dict[str, Any]] = []
        self._notices: list[str] = []
        self._unknown_items: list[dict[str, str]] = []
        self._blocked_modules: list[str] = []
        self._status = "idle"
        self._last_inputs: list[Path] = []

    def _next_id(self) -> str:
        self._seq += 1
        seed = f"{os.getpid()}|{self._seq}|{self.app.module.name}".encode()
        return hashlib.sha256(seed).hexdigest()[:16]

    def _load_allowed(self) -> dict[str, list[str]]:
        if not self.allowed_path.exists():
            return {}
        try:
            data = json.loads(self.allowed_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def allow_folder(self, module_name: str, folder: Path) -> None:
        """記錄使用者親手選取並授權給指定模組的資料夾，並以中性事件通知該模組。"""
        data = self._load_allowed()
        real = os.path.realpath(folder)
        cur = list(data.get(module_name, []))
        if real not in cur:
            cur.append(real)
        data[module_name] = cur
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.allowed_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if not self._check_external_providers():
            self._safe_call_all({
                "what": "授權資料夾",
                "module": module_name,
                "folder": real,
            })

    def _check_external_providers(self) -> list[str]:
        providers = self.app.providers("event.happened")
        return [m.name for m in providers if _has_origin(self.app.home, m.folder)]

    def _target_allowed(self, target: Path, parent_dir: Path, mod_name: str) -> bool:
        if _is_under(target, Path(self.app.home, "modules")):
            return False
        if _is_under(target, parent_dir):
            return True
        extra = self._load_allowed().get(mod_name, [])
        return any(_is_under(target, Path(r)) for r in extra)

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
            if tp is None or not self._target_allowed(tp, parent_dir, info.name):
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
            self._notices.append(f"這次執行時發生錯誤（{type(exc).__name__}），其他結果不受影響")
            return []

    def _process_one_input(
        self, src: Path, event_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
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
        }]
        proposals: list[dict[str, Any]] = []
        hidden: list[dict[str, Any]] = []
        seen_stage: set[tuple[str, tuple[str, ...]]] = set()

        for _ in range(MAX_ROUNDS):
            next_frontier: list[dict[str, Any]] = []
            for ev in frontier:
                p_sub, h_sub, st_sub = self._broadcast_step(ev, src, parent_dir, seen_stage)
                proposals.extend(p_sub)
                hidden.extend(h_sub)
                next_frontier.extend(st_sub)
            if not next_frontier:
                break
            frontier = next_frontier
        return proposals, hidden

    def _broadcast_step(
        self,
        ev: dict[str, Any],
        src: Path,
        parent_dir: Path,
        seen_stage: set[tuple[str, tuple[str, ...]]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        proposals: list[dict[str, Any]] = []
        hidden: list[dict[str, Any]] = []
        next_ev: list[dict[str, Any]] = []
        send_ev = {k: v for k, v in ev.items() if k != "context_keys"}
        for info, res in self._safe_call_all(send_ev):
            if res is None:
                continue
            if not isinstance(res, dict) or not _is_plain_json(res):
                self._notices.append(f"「{info.name}」回傳的資料格式不合契約（已略過），其他結果不受影響")
                continue
            kind = res.get("kind")
            if kind == "hidden":
                self._handle_hidden(info, res, hidden)
            elif kind == "stage":
                self._handle_stage(info, res, ev, seen_stage, next_ev)
            elif kind == "card":
                self._handle_card(info, res, ev, src, parent_dir, proposals)
            else:
                self._notices.append(f"「{info.name}」回傳了看不懂的種類（已略過），其他結果不受影響")
        return proposals, hidden, next_ev

    def _handle_hidden(self, info: Any, res: dict[str, Any], hidden: list[dict[str, Any]]) -> None:
        if not _valid_hidden(res):
            self._notices.append(f"「{info.name}」的隱藏項目格式不對（已略過），其他結果不受影響")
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
            self._notices.append(f"「{info.name}」的中間產物格式或位置不合規定（已略過），其他結果不受影響")
            return
        chain = [*ev["chain"], info.name]
        key = (res["emit_type"], tuple(chain))
        if key in seen_stage:
            return
        seen_stage.add(key)
        ctx_map = {**ev["context_keys"], info.name: res["context_key"]}
        next_ev.append({
            **ev,
            "what": "產物",
            "type": res["emit_type"],
            "path": res["path"],
            "chain": chain,
            "prev_module": info.name,
            "context_keys": ctx_map,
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
            self._notices.append(f"「{info.name}」的卡片格式不合契約（已略過），其他結果不受影響")
            return
        parsed = self._validate_changes(res, info, parent_dir, src)
        if parsed is None:
            self._notices.append(f"「{info.name}」想動到不允許的位置（已拒絕寫入），其他結果不受影響")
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
            "changes": parsed,
            "input_path": str(src),
        })

    def _group_proposals(self, proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """確定性排序、同輸入同型別留替代方案、同模組鏈無目標衝突時合併為批次卡。"""
        by_slot: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for p in proposals:
            by_slot.setdefault((p["input_path"], p["emit_type"]), []).append(p)

        winners: list[dict[str, Any]] = []
        alts_by_win: dict[str, list[dict[str, Any]]] = {}
        for items in by_slot.values():
            ordered = sorted(items, key=_rank_key)
            top = ordered[0]
            winners.append(top)
            if len(ordered) > 1:
                alts_by_win[top["raw_id"]] = ordered[1:]

        buckets: list[dict[str, Any]] = []
        for w in sorted(winners, key=_rank_key):
            w_targets = {c["target"] for c in w["changes"]}
            placed = False
            for b in buckets:
                same_sig = tuple(b["chain"]) == tuple(w["chain"]) and b["emit_type"] == w["emit_type"]
                if same_sig and not (b["_targets"] & w_targets):
                    b["changes"].extend(w["changes"])
                    b["details"].extend(w["details"])
                    b["inputs"].append(w["input_path"])
                    b["alternatives"].extend(
                        self._pack_alt(a) for a in alts_by_win.get(w["raw_id"], [])
                    )
                    b["_targets"].update(w_targets)
                    placed = True
                    break
            if not placed:
                buckets.append({
                    "card_id": self._next_id(),
                    "emit_type": w["emit_type"],
                    "chain": list(w["chain"]),
                    "summary": w["summary"],
                    "details": list(w["details"]),
                    "context_key": w["context_key"],
                    "context_keys": dict(w["context_keys"]),
                    "changes": list(w["changes"]),
                    "inputs": [w["input_path"]],
                    "alternatives": [self._pack_alt(a) for a in alts_by_win.get(w["raw_id"], [])],
                    "status": "proposed",
                    "message": "",
                    "_targets": set(w_targets),
                })

        for b in buckets:
            b.pop("_targets", None)
            b["file_count"] = len(b["changes"])
            b["total_size"] = sum(c["size"] for c in b["changes"])
            if b["file_count"] > 1:
                b["summary"] = f"{b['summary']}（共 {b['file_count']} 個檔案）"
        return buckets

    def _pack_alt(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "alt_id": self._next_id(),
            "chain": list(item["chain"]),
            "summary": item["summary"],
            "details": list(item["details"]),
            "context_key": item["context_key"],
            "context_keys": dict(item["context_keys"]),
            "changes": list(item["changes"]),
            "inputs": [item["input_path"]],
            "emit_type": item["emit_type"],
            "file_count": len(item["changes"]),
            "total_size": sum(c["size"] for c in item["changes"]),
        }

    def ingest(self, paths: list[Path]) -> dict[str, Any]:
        self._notices = []
        self._unknown_items = []
        self._cards = {}
        self._hidden = []
        self._blocked_modules = []
        self._last_inputs = [Path(p) for p in paths]

        blocked = self._check_external_providers()
        if blocked:
            self._blocked_modules = blocked
            self._status = "blocked_external"
            names = "、".join(blocked)
            self._notices.append(f"有從外面裝來的模組想參與，這一版還不支援：{names}")
            return self.snapshot()

        all_props: list[dict[str, Any]] = []
        seen_hidden: dict[tuple[str, str], dict[str, Any]] = {}
        for p in self._last_inputs:
            if not p.exists():
                self._notices.append(f"找不到檔案：{p.name}（已略過）")
                continue
            eid = self._next_id()
            props, hid = self._process_one_input(p, eid)
            all_props.extend(props)
            for h in hid:
                seen_hidden[(h["module"], h["context_key"])] = h
            if not props and not hid:
                ftype, _, _ = _detect_type_and_sig(p)
                self._unknown_items.append({"name": p.name, "type": ftype})

        for card in self._group_proposals(all_props):
            self._cards[card["card_id"]] = card
        self._hidden = list(seen_hidden.values())
        self._refresh_status()
        return self.snapshot()

    def _refresh_status(self) -> None:
        if self._blocked_modules:
            self._status = "blocked_external"
        elif self._cards:
            self._status = "cards"
        elif self._hidden:
            self._status = "hidden_only"
        elif self._unknown_items:
            self._status = "unknown"
        else:
            self._status = "idle"

    def _send_feedback(self, card: dict[str, Any], action: str) -> None:
        if self._check_external_providers():
            return
        self._safe_call_all({
            "what": "回饋",
            "action": action,
            "context_keys": dict(card["context_keys"]),
            "chain": list(card["chain"]),
            "card_id": card["card_id"],
        })

    def _check_apply_fresh(self, card: dict[str, Any]) -> str:
        for ch in card["changes"]:
            sp = Path(ch["staged"])
            if sha256_file(sp) != ch["staged_sha256"]:
                return "tampered"
        for ch in card["changes"]:
            tp = Path(ch["target"])
            ip = Path(ch["input_path"])
            if sha256_file(tp) != ch["before_sha256"] or sha256_file(ip) != ch["input_sha256"]:
                return "expired"
        return "ok"

    def _rebuild_expired(self, card: dict[str, Any]) -> None:
        inp_paths = [Path(p) for p in dict.fromkeys(card["inputs"])]
        self._cards.pop(card["card_id"], None)
        for ip in inp_paths:
            if ip.exists():
                props, _ = self._process_one_input(ip, self._next_id())
                for rebuilt in self._group_proposals(props):
                    self._cards[rebuilt["card_id"]] = rebuilt
        self._notices.append("預覽已過期，已重新產生")
        self._refresh_status()

    def _write_undo_and_apply(self, card: dict[str, Any]) -> bool:
        undo_dir = self.undo_root / card["card_id"]
        undo_dir.mkdir(parents=True, exist_ok=True)
        entries: list[dict[str, Any]] = []
        created_dirs: list[str] = []
        for idx, ch in enumerate(card["changes"]):
            tp = Path(ch["target"])
            existed = tp.exists()
            backup_name = None
            if existed:
                backup_name = f"bak_{idx}"
                shutil.copy2(tp, undo_dir / backup_name)
            entries.append({
                "target": str(tp),
                "parent_dir": ch["parent_dir"],
                "existed": existed,
                "before_sha256": ch["before_sha256"],
                "backup": backup_name,
                "after_sha256": None,
            })

        applied_idx: list[int] = []
        try:
            for idx, ch in enumerate(card["changes"]):
                tp = Path(ch["target"])
                parent = tp.parent
                while not parent.exists() and parent.parent != parent:
                    created_dirs.append(str(parent))
                    parent = parent.parent
                data = Path(ch["staged"]).read_bytes()
                _write_atomic(tp, data)
                entries[idx]["after_sha256"] = sha256_file(tp)
                applied_idx.append(idx)
        except OSError as exc:
            self._rollback_entries(undo_dir, entries, applied_idx)
            self._notices.append(f"寫入時發生問題（{type(exc).__name__}），已全部復原")
            return False

        manifest = {"card_id": card["card_id"], "entries": entries, "created_dirs": created_dirs}
        (undo_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return True

    def _rollback_entries(self, undo_dir: Path, entries: list[dict[str, Any]], idxs: list[int]) -> None:
        for idx in reversed(idxs):
            ent = entries[idx]
            tp = Path(ent["target"])
            if ent["existed"] and ent["backup"]:
                shutil.copy2(undo_dir / ent["backup"], tp)
            else:
                tp.unlink(missing_ok=True)

    def use(self, card_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if not card or card["status"] != "proposed":
            return self.snapshot()
        blocked = self._check_external_providers()
        if blocked:
            self._notices.append(f"有從外面裝來的模組想參與，這一版還不支援：{'、'.join(blocked)}")
            return self.snapshot()

        fresh = self._check_apply_fresh(card)
        if fresh == "tampered":
            card["status"] = "rejected_unsafe"
            card["message"] = "暫存檔內容已變動，已拒絕寫入"
            self._notices.append(card["message"])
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
        if not card or card["status"] != "applied":
            return self.snapshot()
        undo_dir = self.undo_root / card_id
        manifest_path = undo_dir / "manifest.json"
        if not manifest_path.exists():
            card["message"] = "找不到復原紀錄，沒有動任何檔案"
            self._notices.append(card["message"])
            return self.snapshot()

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        kept_msgs: list[str] = []
        for ent in reversed(manifest["entries"]):
            tp = Path(ent["target"])
            cur_hash = sha256_file(tp)
            if cur_hash != ent["after_sha256"]:
                kept_msgs.append(f"這個檔你後來改過，沒有動它：{tp.name}")
                continue
            if ent["existed"] and ent["backup"]:
                bak = undo_dir / ent["backup"]
                _write_atomic(tp, bak.read_bytes())
            else:
                tp.unlink(missing_ok=True)
                _safe_remove_empty_parents(tp.parent, [Path(ent["parent_dir"])])

        if kept_msgs:
            msg = "；".join(kept_msgs)
            card["message"] = msg
            self._notices.append(msg)
        else:
            card["status"] = "reverted"
            card["message"] = "已復原到套用前的樣子"
        return self.snapshot()

    def choose_alt(self, card_id: str, alt_id: str) -> dict[str, Any]:
        card = self._cards.get(card_id)
        if not card or card["status"] != "proposed":
            return self.snapshot()
        idx = next((i for i, a in enumerate(card["alternatives"]) if a["alt_id"] == alt_id), None)
        if idx is None:
            return self.snapshot()
        picked = card["alternatives"].pop(idx)
        old_alt = {
            "alt_id": self._next_id(),
            "chain": card["chain"],
            "summary": card["summary"],
            "details": card["details"],
            "context_key": card["context_key"],
            "context_keys": card["context_keys"],
            "changes": card["changes"],
            "inputs": card["inputs"],
            "emit_type": card["emit_type"],
            "file_count": card["file_count"],
            "total_size": card["total_size"],
        }
        card["alternatives"].append(old_alt)
        for k in ("chain", "summary", "details", "context_key", "context_keys", "changes", "inputs", "file_count", "total_size"):
            card[k] = picked[k]
        return self.snapshot()

    def restore_hidden(self, module_name: str, context_key: str) -> dict[str, Any]:
        blocked = self._check_external_providers()
        if blocked:
            self._notices.append(f"有從外面裝來的模組想參與，這一版還不支援：{'、'.join(blocked)}")
            return self.snapshot()
        self._safe_call_all({
            "what": "喚回",
            "context_key": context_key,
            "module": module_name,
        })
        if self._last_inputs:
            return self.ingest(self._last_inputs)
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

        cards_out = [
            {k: v for k, v in c.items() if k != "_targets"} for c in self._cards.values()
        ]
        return {
            "status": self._status,
            "notice_text": notice_text,
            "notices": list(self._notices),
            "cards": cards_out,
            "hidden": list(self._hidden),
            "unknown_items": list(self._unknown_items),
            "blocked_modules": list(self._blocked_modules),
        }
