"""通用底座驗收測試：U2 三件不相干的事同底座全過、U5 沒人會與容易誤認的反例。"""

from __future__ import annotations

import csv
import importlib.util
import json
import shutil
import struct
import zlib
from pathlib import Path

from conftest import FakeView
from PIL import Image, ImageOps

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
MODULES_SRC = ROOT / "modules"
DOMAIN_NAMES = ("事件工作台", "量測統計", "照片清理", "行事曆")


def _boot(tmp_path: Path):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True)
    for name in DOMAIN_NAMES:
        src = MODULES_SRC / name
        assert src.is_dir(), f"缺少模組：{name}"
        shutil.copytree(src, home / "modules" / name)
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    spec = importlib.util.spec_from_file_location("ub_dom_wb", info.folder / "workbench.py")
    wb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wb)
    session = wb.Session(App(core, info))
    return home, view, session


def _make_jpeg_with_exif(path: Path, orientation: int = 6) -> None:
    """建立含 APP1 EXIF（Orientation + GPS/文字）的測試 JPEG。"""
    img = Image.new("RGB", (12, 8))
    for x in range(12):
        for y in range(8):
            img.putpixel((x, y), (x * 20, y * 30, (x + y) * 10))
    exif = Image.Exif()
    exif[0x0112] = orientation  # Orientation: Rotate 90 CW
    exif[0x010E] = "secret camera note"  # ImageDescription
    exif[0x010F] = "SecretMaker"  # Make
    img.save(path, format="JPEG", quality=98, exif=exif.tobytes())


def _make_png_with_text(path: Path) -> None:
    """建立含 tEXt 隱私區塊的合法 PNG。"""
    w, h = 6, 5
    raw = b"".join(
        b"\x00" + b"".join(bytes((x * 30, y * 40, 120)) for x in range(w))
        for y in range(h)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"tEXt", b"Author\x00SECRET_LOCATION_TAIPEI")
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(data)


def _jpeg_has_secret_exif(data: bytes) -> bool:
    return b"secret camera note" in data or b"SecretMaker" in data


def _png_chunk_types(data: bytes) -> list[bytes]:
    out, i = [], 8
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i : i + 4])[0]
        kind = data[i + 4 : i + 8]
        out.append(kind)
        i += 12 + length
    return out


def _set_cal_root(home: Path, cal_dir: Path) -> None:
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_dir)}, ensure_ascii=False), encoding="utf-8"
    )


def test_u2_three_unrelated_domains_on_same_base(tmp_path):
    home, view, session = _boot(tmp_path)
    box = tmp_path / "box"
    box.mkdir()
    cal_dir = tmp_path / "fake_calendar"
    cal_dir.mkdir()
    _set_cal_root(home, cal_dir)

    # 1. 量測檔（含缺值與離群值）
    meas = box / "assay.csv"
    meas.write_text(
        "condition,value\nctrl,10.0\nctrl,10.2\nctrl,9.9\nctrl,10.1\nctrl,10.0\n"
        "ctrl,190.0\nctrl,NA\ntreat,20.0\ntreat,20.1\ntreat,19.9\ntreat,20.2\ntreat,19.8\n",
        encoding="utf-8",
    )
    s_m = session.ingest([meas])
    assert len(s_m["cards"]) == 1
    cm = s_m["cards"][0]
    assert cm["chain"] == ["量測統計"]
    assert cm["summary"] and cm["changes"]
    joined_m = "\n".join(cm["details"])
    assert "10" in joined_m and ("排除" in joined_m or "略過" in joined_m)
    session.use(cm["card_id"])
    out_csv = Path(cm["changes"][0]["target"])
    with out_csv.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["condition", "n", "mean"]
    got = {r[0]: (int(r[1]), float(r[2])) for r in rows[1:]}
    assert got["ctrl"][0] == 5 and abs(got["ctrl"][1] - 10.04) <= 1e-6
    assert got["treat"][0] == 5 and abs(got["treat"][1] - 20.0) <= 1e-6

    # 2. 照片（JPEG 含 Orientation + 隱私 EXIF；PNG 含 tEXt）
    jpg = box / "pic_rot.jpg"
    png = box / "pic_meta.png"
    _make_jpeg_with_exif(jpg, orientation=6)
    _make_png_with_text(png)
    s_p = session.ingest([jpg, png])
    proposed_p = [c for c in s_p["cards"] if c["status"] == "proposed"]
    assert len(proposed_p) == 1
    assert any(c["card_id"] == cm["card_id"] and c["status"] == "applied" for c in s_p["cards"])
    cp = proposed_p[0]
    assert cp["chain"] == ["照片清理"]
    assert "原檔未動" in "\n".join(cp["details"])
    session.use(cp["card_id"])
    targets = {Path(ch["target"]).suffix: Path(ch["target"]) for ch in cp["changes"]}
    out_jpg, out_png = targets[".jpg"], targets[".png"]
    assert not _jpeg_has_secret_exif(out_jpg.read_bytes())
    with Image.open(jpg) as orig, Image.open(out_jpg) as cleaned:
        assert cleaned.getexif().get(0x0112) == 6
        assert list(ImageOps.exif_transpose(cleaned).getdata()) == list(ImageOps.exif_transpose(orig).getdata())
    png_bytes = out_png.read_bytes()
    assert b"SECRET_LOCATION_TAIPEI" not in png_bytes
    assert b"tEXt" not in _png_chunk_types(png_bytes)

    # 3. 行事曆（無舊檔 + 既有舊內容附加）
    ev1 = box / "trip1.txt"
    ev1.write_text("2027-02-14 和實驗室討論進度\n", encoding="utf-8")
    day_file = cal_dir / "2027" / "02" / "14" / "行程.txt"
    day_file.parent.mkdir(parents=True, exist_ok=True)
    day_file.write_text("既有：早會 09:00\n", encoding="utf-8")
    s_c = session.ingest([ev1])
    proposed_c = [c for c in s_c["cards"] if c["status"] == "proposed"]
    assert len(proposed_c) == 1
    cc = proposed_c[0]
    assert cc["chain"] == ["行事曆"]
    session.use(cc["card_id"])
    text = day_file.read_text(encoding="utf-8")
    assert "既有：早會 09:00" in text and "和實驗室討論進度" in text

    ev2 = box / "trip2.txt"
    ev2.write_text("2027-03-01 交期中報告\n", encoding="utf-8")
    s_c2 = session.ingest([ev2])
    cc2 = next(c for c in s_c2["cards"] if c["status"] == "proposed")
    session.use(cc2["card_id"])
    day_file2 = cal_dir / "2027" / "03" / "01" / "行程.txt"
    assert "交期中報告" in day_file2.read_text(encoding="utf-8")
    assert view.asks == [] and view.confirmed == [] and view.reports == []


def test_u5_unknown_inputs_and_false_positive_decoys(tmp_path):
    home, view, session = _boot(tmp_path)
    box = tmp_path / "box"
    box.mkdir()
    cal_dir = tmp_path / "fake_calendar"
    cal_dir.mkdir()
    _set_cal_root(home, cal_dir)

    unknowns = [
        ("mystery.xyz", b"\x00\x01\x02\x03CUSTOMBIN\x00\xff" * 4),
        ("short.txt", "今天天氣不錯，去散個步。".encode()),
    ]
    for name, raw in unknowns:
        p = box / name
        p.write_bytes(raw)
        snap = session.ingest([p])
        assert snap["cards"] == [], f"{name} 不應出現卡片"
        assert snap["hidden"] == []
        assert snap["status"] == "unknown"
        assert "這個還沒人會" in snap["notice_text"]

    decoys = [
        ("meeting.txt", "會議記錄：器材採購\n地點：301 室\n出席人數：8 人\n預算 12000 元\n結論：3 天內回報。\n"),
        ("schedule.csv", "weekday,period,course,room\n星期一,1,微積分,401\n星期二,2,線性代數,402\n星期三,3,普通物理,403\n星期四,4,程式設計,404\n"),
        ("schedule.txt", "115-1 個人課表\n週一 第 1-2 節：微積分（教室 210）\n週二 第 3-4 節：物理（教室 220）\n"),
        ("bill.txt", "電費帳單通知\n2027-01-25 繳費截止日期\n應繳金額：1580 元\n請勿重複繳納。\n"),
    ]
    for name, content in decoys:
        p = box / name
        p.write_text(content, encoding="utf-8")
        snap = session.ingest([p])
        assert snap["cards"] == [], f"反例 {name} 誤出卡片：{snap['cards']}"
        assert snap["status"] == "unknown"

    assert view.asks == [] and view.confirmed == [] and view.reports == []
