"""照片清理：移除圖檔隱私中繼資料並保留像素與方向資訊，輸出清理後複本。"""

import hashlib
import json
import struct
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.image",)
EMITS = "photo.cleaned"
MIN_API = 8
NET = {}

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_ALLOW = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM",
    b"sRGB", b"iCCP", b"sBIT", b"pHYs", b"cICP",
}
_JPG_TABLES = {0xC4, 0xCC, 0xDB, 0xDD} | ({*range(0xC0, 0xD0)} - {0xC8})


def _load_mem(base: Path) -> dict:
    fp = base / ".local" / "mind.json"
    if not fp.is_file():
        return {"contexts": {}}
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"contexts": {}}


def _save_mem(base: Path, payload: dict) -> None:
    fp = base / ".local" / "mind.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _extract_orientation(app1: bytes) -> int | None:
    """從 EXIF APP1 讀取 0x0112 Orientation（支援 II/MM），找不到回 None。"""
    if not app1.startswith(b"Exif\x00\x00") or len(app1) < 14:
        return None
    tiff = app1[6:]
    endian = "<" if tiff[:2] == b"II" else ">" if tiff[:2] == b"MM" else ""
    if not endian:
        return None
    if struct.unpack(endian + "H", tiff[2:4])[0] != 42:
        return None
    ifd_off = struct.unpack(endian + "I", tiff[4:8])[0]
    if ifd_off + 2 > len(tiff):
        return None
    count = struct.unpack(endian + "H", tiff[ifd_off : ifd_off + 2])[0]
    for i in range(count):
        pos = ifd_off + 2 + i * 12
        if pos + 12 > len(tiff):
            break
        tag, dtype, nval = struct.unpack(endian + "HHI", tiff[pos : pos + 8])
        if tag == 0x0112 and dtype == 3 and nval == 1:
            orient = struct.unpack(endian + "H", tiff[pos + 8 : pos + 10])[0]
            return orient if 1 <= orient <= 8 else None
    return None


def _minimal_orientation_app1(orient: int) -> bytes:
    """產生只含單一 Orientation 標籤的極簡 TIFF APP1（不含任何隱私中繼資料）。"""
    body = (
        b"Exif\x00\x00"
        b"II"
        + struct.pack("<HI", 42, 8)
        + struct.pack("<H", 1)
        + struct.pack("<HHIH", 0x0112, 3, 1, orient)
        + b"\x00\x00"
        + struct.pack("<I", 0)
    )
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def _clean_jpeg(raw: bytes) -> tuple[bytes, int, bool]:
    if not raw.startswith(b"\xff\xd8"):
        return raw, 0, False
    pos, n = 2, len(raw)
    kept = bytearray(b"\xff\xd8")
    orient = None
    kept_min_orient = False
    complete = False
    removed = 0
    while pos + 1 < n and raw[pos] == 0xFF:
        while pos < n and raw[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = raw[pos]
        pos += 1
        if marker == 0xD9:
            kept.extend(b"\xff\xd9")
            complete = True
            break
        if marker == 0xDA:
            # 掃描影像資料區原封不動保留，至 EOI 為止
            eoi = raw.rfind(b"\xff\xd9")
            if eoi >= pos:
                kept.extend(b"\xff\xda" + raw[pos : eoi + 2])
                complete = True
            else:
                kept.extend(b"\xff\xda" + raw[pos:])
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            kept.extend(bytes((0xFF, marker)))
            continue
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", raw[pos : pos + 2])[0]
        seg_data = raw[pos + 2 : pos + seg_len]
        full = b"\xff" + bytes((marker,)) + raw[pos : pos + seg_len]
        pos += seg_len
        if marker == 0xE1:
            found = _extract_orientation(seg_data)
            if found is not None and orient is None:
                orient = found
                if found != 1 and full == _minimal_orientation_app1(found):
                    kept.extend(full)
                    kept_min_orient = True
                    continue
            removed += 1
        elif marker in _JPG_TABLES or (marker == 0xE0 and seg_data.startswith((b"JFIF\x00", b"JFXX\x00"))) or (
            marker == 0xE2 and seg_data.startswith(b"ICC_PROFILE\x00")
        ) or (marker == 0xEE and seg_data.startswith(b"Adobe")):
            kept.extend(full)
        else:
            removed += 1

    if orient is not None and orient != 1 and not kept_min_orient:
        seg = _minimal_orientation_app1(orient)
        out = bytes(kept[:2]) + seg + bytes(kept[2:])
    else:
        out = bytes(kept)
    return out, removed, complete


def _clean_png(raw: bytes) -> tuple[bytes, int, bool]:
    if not raw.startswith(_PNG_SIG):
        return raw, 0, False
    out = bytearray(_PNG_SIG)
    pos, n, removed, complete = 8, len(raw), 0, False
    while pos + 8 <= n:
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        kind = raw[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > n:
            break
        if kind in _PNG_ALLOW:
            out.extend(raw[pos:end])
        else:
            removed += 1
        pos = end
        if kind == b"IEND":
            complete = True
            break
    return bytes(out), removed, complete


def _update_counter(base: Path, mod_name: str, ev: dict) -> None:
    if ev["what"] == "喚回":
        if ev.get("module") == mod_name:
            mem = _load_mem(base)
            item = mem["contexts"].setdefault(
                ev["context_key"], {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
            )
            item["consecutive_rejects"] = 0
            _save_mem(base, mem)
        return
    if mod_name not in ev.get("chain", []):
        return
    ck = ev.get("context_keys", {}).get(mod_name)
    if not ck:
        return
    mem = _load_mem(base)
    item = mem["contexts"].setdefault(ck, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0})
    act = ev.get("action")
    if act == "use":
        item["accepts"] += 1
        item["consecutive_rejects"] = 0
    elif act == "reject":
        item["rejects"] += 1
        item["consecutive_rejects"] += 1
    _save_mem(base, mem)


def happened(app, event):
    what = event.get("what")
    base = Path(app.module.folder)
    if what in ("回饋", "喚回"):
        _update_counter(base, app.module.name, event)
        return None
    if what != "輸入" or event.get("type") not in ACCEPTS:
        return {"kind": "pass"}
    if app.module.name in event.get("chain", []):
        return {"kind": "pass"}

    src = Path(event["path"])
    try:
        raw = src.read_bytes()
    except OSError:
        return {"kind": "pass"}
    if raw.startswith(b"\xff\xd8"):
        cleaned, removed, complete = _clean_jpeg(raw)
        ctx = "img.jpg"
    elif raw.startswith(_PNG_SIG):
        cleaned, removed, complete = _clean_png(raw)
        ctx = "img.png"
    else:
        return {"kind": "pass"}

    if removed == 0 or cleaned == raw:
        return {"kind": "pass"}

    item = _load_mem(base)["contexts"].get(
        ctx, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
    )
    if item["consecutive_rejects"] >= 3:
        return {
            "kind": "hidden",
            "emit_type": EMITS,
            "context_key": ctx,
            "summary": f"清理 {ctx} 圖檔的隱私中繼資料",
            "rejects": item["rejects"],
            "consecutive_rejects": item["consecutive_rejects"],
        }

    cid = hashlib.sha256(f"{src}|{len(raw)}".encode()).hexdigest()[:12]
    stage_dir = base / ".local" / "stage" / cid
    stage_dir.mkdir(parents=True, exist_ok=True)
    out_name = f"{src.stem}_已清理{src.suffix.lower()}"
    staged = stage_dir / out_name
    staged.write_bytes(cleaned)
    target = Path(event["parent_dir"]) / out_name
    return {
        "kind": "card",
        "card_id": cid,
        "emit_type": EMITS,
        "summary": f"清理 {src.name} 的中繼資料並另存複本",
        "details": [
            f"原檔未動，仍含原本的資訊：{src.name}",
            f"已移除 {removed} 個非必要資訊區塊（保留像素與方向）",
        ],
        "context_key": ctx,
        "accepts": item["accepts"],
        "rejects": item["rejects"],
        "confident": bool(complete and removed >= 1),
        "changes": [{"op": "create", "target": str(target), "staged": str(staged), "size": len(cleaned)}],
    }
