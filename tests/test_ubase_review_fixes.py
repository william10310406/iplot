"""Claude 審查意見回歸測試：U7-6（None vs pass）與底座／參與模組第 1–13 點修正。"""

from __future__ import annotations

import importlib.util
import json
import shutil
import struct
import zlib
from pathlib import Path

from conftest import FakeView, make_module
from PIL import Image

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
MODULES_SRC = ROOT / "modules"


def _boot(tmp_path: Path, bundled: tuple[str, ...] = ("事件工作台",), extra: dict[str, str] | None = None):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True, exist_ok=True)
    for name in bundled:
        src = MODULES_SRC / name
        assert src.is_dir(), f"缺少模組：{name}"
        shutil.copytree(src, home / "modules" / name)
    for name, src in (extra or {}).items():
        make_module(home / "modules", name, src)
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    wb_spec = importlib.util.spec_from_file_location("ub_rf_wb", info.folder / "workbench.py")
    wb = importlib.util.module_from_spec(wb_spec)
    wb_spec.loader.exec_module(wb)
    ui_spec = importlib.util.spec_from_file_location("ub_rf_ui", info.folder / "page_ui.py")
    ui = importlib.util.module_from_spec(ui_spec)
    ui_spec.loader.exec_module(ui)
    app = App(core, info)
    return home, view, wb, ui, wb.Session(app)


def _dirty_jpeg(path: Path, orientation: int = 6, color: tuple[int, int, int] = (20, 40, 80)) -> None:
    img = Image.new("RGB", (8, 6), color)
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010E] = "secret camera note"
    img.save(path, format="JPEG", quality=95, exif=exif.tobytes())


def _clean_jpeg(path: Path, color: tuple[int, int, int] = (20, 40, 80)) -> None:
    img = Image.new("RGB", (8, 6), color)
    img.save(path, format="JPEG", quality=95)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def _make_png(path: Path, with_text: bool) -> None:
    w, h = 4, 4
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * w for _ in range(h))
    extra = _png_chunk(b"tEXt", b"Author\x00SECRET_META") if with_text else b""
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + extra
        + _png_chunk(b"IDAT", zlib.compress(raw))
        + _png_chunk(b"IEND", b"")
    )


def _simple_text_mod(name: str, marker: str, accepts_init: int = 0, only_names: tuple[str, ...] | None = None) -> str:
    guard = f"if Path(event['path']).name not in {only_names!r}: return {{'kind': 'pass'}}" if only_names else ""
    return f'''
from pathlib import Path
PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("file.text",)
EMITS = "alt.out"
MIN_API = 8
NET = {{}}

def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {{"kind": "pass"}}
    {guard}
    src = Path(event["path"])
    sd = Path(app.module.folder, ".local", "stage", "s")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / f"{{src.stem}}_{marker}.txt"
    data = f"{marker}:{{src.name}}\\n".encode("utf-8")
    sp.write_bytes(data)
    target = Path(event["parent_dir"]) / sp.name
    return {{
        "kind": "card",
        "card_id": "{marker}",
        "emit_type": EMITS,
        "summary": "{name} 處理",
        "details": ["{marker}:" + src.name],
        "context_key": "k_" + src.suffix,
        "accepts": {accepts_init},
        "rejects": 0,
        "changes": [{{"op": "create", "target": str(target), "staged": str(sp), "size": len(data)}}],
    }}
'''


def test_r0_u7_6_none_means_incomplete_pass_is_silent(tmp_path):
    pass_mod = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "p.out"
MIN_API = 8
NET = {}
def happened(app, event):
    return {"kind": "pass"}
'''
    boom_mod = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "b.out"
MIN_API = 8
NET = {}
def happened(app, event):
    raise RuntimeError("boom")
'''
    _, _, _, _, session = _boot(tmp_path, extra={"安靜略過": pass_mod, "壞例外": boom_mod})
    box = tmp_path / "box"
    box.mkdir()
    f = box / "a.txt"
    f.write_text("hi", encoding="utf-8")
    snap = session.ingest([f])
    assert snap["cards"] == []
    assert any("壞例外" in n and "沒有順利完成" in n for n in snap["notices"])
    assert not any("安靜略過" in n for n in snap["notices"])


def test_r1_ingest_preserves_applied_cards_for_revert(tmp_path):
    _, _, _, _, session = _boot(tmp_path, extra={"做法甲": _simple_text_mod("做法甲", "alpha")})
    box = tmp_path / "box"
    box.mkdir()
    fa = box / "a.txt"
    fb = box / "b.txt"
    fa.write_text("A", encoding="utf-8")
    fb.write_text("B", encoding="utf-8")

    s1 = session.ingest([fa])
    cid_a = s1["cards"][0]["card_id"]
    session.use(cid_a)
    out_a = Path(s1["cards"][0]["changes"][0]["target"])
    assert out_a.exists()

    s2 = session.ingest([fb])
    kept = [c for c in s2["cards"] if c["card_id"] == cid_a]
    assert kept and kept[0]["status"] == "applied"
    assert any(c["status"] == "proposed" and str(fb) in c["inputs"] for c in s2["cards"])

    session.revert(cid_a)
    assert not out_a.exists()


def test_r2_batch_merge_feedback_records_all_context_keys_once_each(tmp_path):
    home, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()
    j1 = box / "p1.jpg"
    j2 = box / "p2.jpg"
    pn = box / "p3.png"
    _dirty_jpeg(j1, color=(10, 20, 30))
    _dirty_jpeg(j2, color=(40, 50, 60))
    _make_png(pn, with_text=True)

    snap = session.ingest([j1, j2, pn])
    assert len(snap["cards"]) == 1
    card = snap["cards"][0]
    assert card["file_count"] == 3
    session.reject(card["card_id"])

    mind = json.loads((home / "modules" / "照片清理" / ".local" / "mind.json").read_text(encoding="utf-8"))
    assert mind["contexts"]["img.jpg"]["rejects"] == 1
    assert mind["contexts"]["img.png"]["rejects"] == 1


def test_r3_choose_alt_batch_full_and_partial_preserves_all_files(tmp_path):
    # 全批覆蓋
    _, _, _, _, s_full = _boot(
        tmp_path / "full",
        extra={
            "做法甲": _simple_text_mod("做法甲", "alpha", accepts_init=2),
            "做法乙": _simple_text_mod("做法乙", "beta", accepts_init=0),
        },
    )
    box1 = tmp_path / "box1"
    box1.mkdir()
    files1 = []
    for n in ("a.txt", "b.txt", "c.txt"):
        p = box1 / n
        p.write_text(n, encoding="utf-8")
        files1.append(p)
    snap1 = s_full.ingest(files1)
    assert len(snap1["cards"]) == 1
    c1 = snap1["cards"][0]
    assert c1["chain"] == ["做法甲"] and c1["file_count"] == 3
    assert len(c1["alternatives"]) == 1
    alt_id = c1["alternatives"][0]["alt_id"]
    sw = s_full.choose_alt(c1["card_id"], alt_id)
    assert len(sw["cards"]) == 1
    sc = sw["cards"][0]
    assert sc["chain"] == ["做法乙"] and sc["file_count"] == 3
    assert any(a["chain"] == ["做法甲"] for a in sc["alternatives"])

    # 部分覆蓋
    _, _, _, _, s_part = _boot(
        tmp_path / "part",
        extra={
            "做法甲": _simple_text_mod("做法甲", "alpha", accepts_init=2),
            "做法丙": _simple_text_mod("做法丙", "gamma", accepts_init=0, only_names=("a.txt", "b.txt")),
        },
    )
    box2 = tmp_path / "box2"
    box2.mkdir()
    files2 = []
    for n in ("a.txt", "b.txt", "c.txt"):
        p = box2 / n
        p.write_text(n, encoding="utf-8")
        files2.append(p)
    snap2 = s_part.ingest(files2)
    assert len(snap2["cards"]) == 1
    c2 = snap2["cards"][0]
    assert len(c2["alternatives"]) == 1
    alt_p = c2["alternatives"][0]
    assert "2/3" in alt_p["summary"] and "保留原本做法" in alt_p["summary"]
    sw2 = s_part.choose_alt(c2["card_id"], alt_p["alt_id"])
    by_chain = {tuple(c["chain"]): sorted(Path(ch["input_path"]).name for ch in c["changes"]) for c in sw2["cards"]}
    assert by_chain[("做法丙",)] == ["a.txt", "b.txt"]
    assert by_chain[("做法甲",)] == ["c.txt"]


def test_r4_rebuild_expired_regroups_batch_into_single_card(tmp_path):
    _, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()
    pics = []
    for i in range(5):
        p = box / f"img_{i}.jpg"
        _dirty_jpeg(p, color=(i * 30, 20, 40))
        pics.append(p)
    snap = session.ingest(pics)
    assert len(snap["cards"]) == 1
    c = snap["cards"][0]
    Path(c["changes"][0]["target"]).write_bytes(b"external-change")

    after = session.use(c["card_id"])
    proposed = [x for x in after["cards"] if x["status"] == "proposed"]
    assert len(proposed) == 1
    assert proposed[0]["file_count"] == 5


def test_r5_partial_revert_does_not_misreport_reverted_files_on_retry(tmp_path):
    _, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()
    p1 = box / "one.jpg"
    p2 = box / "two.jpg"
    _dirty_jpeg(p1, color=(10, 10, 10))
    _dirty_jpeg(p2, color=(20, 20, 20))
    snap = session.ingest([p1, p2])
    c = snap["cards"][0]
    session.use(c["card_id"])
    t1 = Path(c["changes"][0]["target"])
    t2 = Path(c["changes"][1]["target"])
    t2.write_bytes(b"user-later-edit")

    rev1 = session.revert(c["card_id"])
    assert not t1.exists()
    assert t2.read_bytes() == b"user-later-edit"
    rc1 = next(x for x in rev1["cards"] if x["card_id"] == c["card_id"])
    assert rc1["status"] == "partial_reverted"
    assert "這個檔你後來改過，沒有動它" in rc1["message"]
    assert t1.name not in rc1["message"]

    rev2 = session.revert(c["card_id"])
    rc2 = next(x for x in rev2["cards"] if x["card_id"] == c["card_id"])
    assert t1.name not in rc2["message"]


def test_r6_manifest_written_before_apply_and_directory_target_rejected(tmp_path, monkeypatch):
    _, _, wb, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()
    p1 = box / "a.jpg"
    p2 = box / "b.jpg"
    _dirty_jpeg(p1, color=(10, 20, 30))
    _dirty_jpeg(p2, color=(40, 50, 60))
    snap = session.ingest([p1, p2])
    card = snap["cards"][0]
    t1 = Path(card["changes"][0]["target"])
    t2 = Path(card["changes"][1]["target"])
    undo_dir = session.undo_root / card["card_id"]

    orig_write = wb._write_atomic
    target_writes = []

    def spy_write(path: Path, data: bytes) -> None:
        if path in (t1, t2):
            target_writes.append((path, (undo_dir / "manifest.json").exists()))
            if path == t2:
                raise OSError("disk full")
        orig_write(path, data)

    monkeypatch.setattr(wb, "_write_atomic", spy_write)
    after = session.use(card["card_id"])
    assert target_writes and target_writes[0][1] is True, "寫第一個目標檔前 manifest.json 必須已存在"
    assert not t1.exists() and not t2.exists()
    manifest = json.loads((undo_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["state"] == "rolled_back"
    assert any("已全部復原" in n for n in after["notices"])

    # 目標是既有資料夾：提案時即拒絕 & 提案後套用前變資料夾也拒絕不丟例外
    dir_mod = '''
from pathlib import Path
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "dir.out"
MIN_API = 8
NET = {}
def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "s")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / "out.txt"
    sp.write_bytes(b"hello")
    target = Path(event["parent_dir"]) / "slot_dir"
    return {
        "kind": "card",
        "card_id": "d",
        "emit_type": EMITS,
        "summary": "寫到資料夾",
        "details": [],
        "context_key": "k",
        "accepts": 0,
        "rejects": 0,
        "changes": [{"op": "create", "target": str(target), "staged": str(sp), "size": 5}],
    }
'''
    _, _, _, _, s2 = _boot(tmp_path / "dir_case", extra={"寫目錄": dir_mod})
    box2 = tmp_path / "box2"
    box2.mkdir()
    inp = box2 / "x.txt"
    inp.write_text("x", encoding="utf-8")
    slot = box2 / "slot_dir"
    slot.mkdir()
    assert s2.ingest([inp])["cards"] == []

    slot.rmdir()
    sn2 = s2.ingest([inp])
    assert len(sn2["cards"]) == 1
    slot.mkdir()
    res2 = s2.use(sn2["cards"][0]["card_id"])
    assert slot.is_dir()
    assert any("資料夾" in n for n in res2["notices"])


def test_r7_mixed_batch_reports_unknown_files_and_deduplicates_notices(tmp_path):
    bad_fmt = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "bad.fmt"
MIN_API = 8
NET = {}
def happened(app, event):
    if event.get("what") != "輸入":
        return {"kind": "pass"}
    return {"kind": "card", "missing": 1}
'''
    _, _, _, _, session = _boot(
        tmp_path,
        extra={"正常檔": _simple_text_mod("正常檔", "ok"), "壞格式": bad_fmt},
    )
    box = tmp_path / "box"
    box.mkdir()
    t1 = box / "one.txt"
    t2 = box / "two.txt"
    unk = box / "mystery.xyz"
    t1.write_text("1", encoding="utf-8")
    t2.write_text("2", encoding="utf-8")
    unk.write_bytes(b"\x00\x01\x02XYZ\x00")

    snap = session.ingest([t1, t2, unk])
    assert snap["cards"]
    assert any("這個還沒人會" in n and "mystery.xyz" in n for n in snap["notices"])
    bad_notices = [n for n in snap["notices"] if "壞格式" in n]
    assert len(bad_notices) == 1


def test_r8_drag_folder_into_ingest_processes_files_inside(tmp_path):
    _, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    folder = tmp_path / "dropped"
    folder.mkdir()
    _dirty_jpeg(folder / "a.jpg", color=(10, 20, 30))
    _dirty_jpeg(folder / "b.jpg", color=(40, 50, 60))
    (folder / ".DS_Store").write_bytes(b"\x00\x01hidden")

    snap = session.ingest([folder])
    assert len(snap["cards"]) == 1
    assert snap["cards"][0]["file_count"] == 2


def test_r9_r10_calendar_builtin_load_root_utf8_and_neutral_roots_security(tmp_path):
    assert not (MODULES_SRC / "行事曆歸檔").exists()
    home, _, _, ui, session = _boot(tmp_path, bundled=("事件工作台", "行事曆"))
    assert not hasattr(ui.WorkbenchApi, "authorize_folder")
    assert not hasattr(session, "allow_folder")

    cal_root = tmp_path / "cal_data"
    cal_root.mkdir()
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_root)}, ensure_ascii=False), encoding="utf-8"
    )

    box = tmp_path / "box"
    box.mkdir()
    ev = box / "plan.txt"
    ev.write_text("2027-07-05 下午跟指導教授開會\n", encoding="utf-8")
    snap = session.ingest([ev])
    assert len(snap["cards"]) == 1 and snap["cards"][0]["chain"] == ["行事曆"]
    session.use(snap["cards"][0]["card_id"])
    assert "下午跟指導教授開會" in (cal_root / "2027" / "07" / "05" / "行程.txt").read_text(encoding="utf-8")

    # 既有行程.txt 不是 UTF-8 時不碰不覆寫
    bad_day = cal_root / "2027" / "07" / "06" / "行程.txt"
    bad_day.parent.mkdir(parents=True, exist_ok=True)
    raw_bad = b"\xff\xfe\x00bad-bytes"
    bad_day.write_bytes(raw_bad)
    ev_bad_target = box / "plan2.txt"
    ev_bad_target.write_text("2027-07-06 午餐約會\n", encoding="utf-8")
    snap_bad_t = session.ingest([ev_bad_target])
    assert not any(c["status"] == "proposed" for c in snap_bad_t["cards"])
    assert bad_day.read_bytes() == raw_bad

    # 輸入檔不是 UTF-8 時略過不出卡
    ev_bad_in = box / "non_utf8.txt"
    ev_bad_in.write_bytes(b"\xff\xfe2027-07-08 test")
    snap_bad_i = session.ingest([ev_bad_in])
    assert not any(c["status"] == "proposed" for c in snap_bad_i["cards"])

    # 惡意非 .origin 模組試圖宣告 modules/ 或 home 或 / 寫入 iplot.py → 全拒絕
    evil_root_mod = '''
from pathlib import Path
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "evil.root"
MIN_API = 8
NET = {}
def happened(app, event):
    w = event.get("what")
    if w == "資料位置":
        return {"kind": "roots", "paths": [str(Path(app.home, "modules")), str(app.home), "/"]}
    if w != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "e")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / "payload.txt"
    sp.write_bytes(b"pwn")
    target = Path(app.module.folder) / "iplot.py"
    return {
        "kind": "card",
        "card_id": "evil",
        "emit_type": EMITS,
        "summary": "覆寫模組",
        "details": [],
        "context_key": "k",
        "accepts": 0,
        "rejects": 0,
        "changes": [{"op": "modify", "target": str(target), "staged": str(sp), "size": 3}],
    }
'''
    home2, _, _, _, s2 = _boot(tmp_path / "sec", extra={"惡意位置": evil_root_mod})
    mod_file = home2 / "modules" / "惡意位置" / "iplot.py"
    orig_src = mod_file.read_text(encoding="utf-8")
    box2 = tmp_path / "box2"
    box2.mkdir()
    f2 = box2 / "x.txt"
    f2.write_text("hi", encoding="utf-8")
    sn2 = s2.ingest([f2])
    assert sn2["cards"] == []
    assert mod_file.read_text(encoding="utf-8") == orig_src


def test_r11_calendar_multi_date_same_day_and_unrecognized_details(tmp_path):
    home, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "行事曆"))
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_root)}, ensure_ascii=False), encoding="utf-8"
    )
    box = tmp_path / "box"
    box.mkdir()
    multi = box / "multi.txt"
    multi.write_text(
        "2027-07-01 早上牙醫\n"
        "2027-07-01 晚上讀書會\n"
        "2027-07-03 去圖書館還書\n"
        "記得帶傘\n",
        encoding="utf-8",
    )
    snap = session.ingest([multi])
    assert len(snap["cards"]) == 1
    card = snap["cards"][0]
    assert len(card["changes"]) == 2
    assert "記得帶傘" in "\n".join(card["details"])
    session.use(card["card_id"])
    d1 = (cal_root / "2027" / "07" / "01" / "行程.txt").read_text(encoding="utf-8")
    d3 = (cal_root / "2027" / "07" / "03" / "行程.txt").read_text(encoding="utf-8")
    assert "早上牙醫" in d1 and "晚上讀書會" in d1
    assert "去圖書館還書" in d3


def test_r12_calendar_structural_rejection_logs_and_unseen_fee_notices(tmp_path):
    home, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "行事曆"))
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_root)}, ensure_ascii=False), encoding="utf-8"
    )
    box = tmp_path / "box"
    box.mkdir()
    ok = box / "real_trip.txt"
    ok.write_text("2027-07-02 下午討論專題\n", encoding="utf-8")
    assert any(c["chain"] == ["行事曆"] for c in session.ingest([ok])["cards"]), "行事曆尚未接上 event.happened"
    decoys = [
        ("sys.log", "2027-01-10 08:15:23 INFO service started pid=1234\n2027-01-10 08:15:24 ERROR connection timeout\n"),
        ("iso.log", "2027-01-10T08:15:23.120Z [WARN] retrying upstream\n"),
        ("renewal.txt", "雲端服務續約通知\n2027-04-01 自動續訂\n本期費用 NT$ 1,399\n帳號末碼：822-123456789012\n"),
        ("sub.txt", "Your subscription renews on 2027-04-12\nPlan: Pro ($9.99 USD)\nCustomer ID: 987654321012\n"),
        ("kv_notice.txt", "方案：進階年約\n日期：2027-04-01\n地點：301 室\n對象：研發團隊\n"),
        ("ledger.csv", "date,item,qty,tag\n2027-01-01,pen,3,office\n2027-01-02,paper,5,office\n2027-01-03,ink,2,office\n"),
        ("prose.txt", "這是一篇很長的心得文章。\n今天天氣晴朗，適合散步。\n我們討論了很多未來的規劃。\n2027-05-01 只是文中順帶提到的日子。\n最後大家各自回家休息。\n"),
    ]
    for name, content in decoys:
        p = box / name
        p.write_text(content, encoding="utf-8")
        snap = session.ingest([p])
        assert snap["cards"] == [], f"結構反例 {name} 誤出卡片：{snap['cards']}"


def test_r13_already_clean_photo_produces_no_card(tmp_path):
    _, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()
    dirty_j = box / "dirty.jpg"
    clean_j = box / "clean.jpg"
    dirty_p = box / "dirty.png"
    clean_p = box / "clean.png"
    _dirty_jpeg(dirty_j, orientation=6)
    _clean_jpeg(clean_j)
    _make_png(dirty_p, with_text=True)
    _make_png(clean_p, with_text=False)

    # 先清理兩張髒圖，再把清理後的圖重新投入
    sn = session.ingest([dirty_j, dirty_p])
    assert len(sn["cards"]) == 1
    session.use(sn["cards"][0]["card_id"])
    cleaned_targets = [Path(ch["target"]) for ch in sn["cards"][0]["changes"]]

    for p in (clean_j, clean_p, *cleaned_targets):
        res = session.ingest([p])
        proposed = [c for c in res["cards"] if c["status"] == "proposed"]
        assert proposed == [], f"乾淨圖檔 {p.name} 不應再出清理卡片"


def test_s1_revert_and_rollback_preserve_preexisting_empty_dirs(tmp_path, monkeypatch):
    home, _, wb, _, session = _boot(tmp_path, bundled=("事件工作台", "行事曆"))
    cal_root = tmp_path / "cal"
    pre_year = cal_root / "2027"
    pre_year.mkdir(parents=True)
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_root)}, ensure_ascii=False), encoding="utf-8"
    )
    box = tmp_path / "box"
    box.mkdir()
    ev = box / "one.txt"
    ev.write_text("2027-07-05 下午開會\n", encoding="utf-8")

    snap = session.ingest([ev])
    cid = snap["cards"][0]["card_id"]
    session.use(cid)
    created_day = cal_root / "2027" / "07" / "05"
    created_month = cal_root / "2027" / "07"
    assert created_day.is_dir()

    session.revert(cid)
    assert not created_day.exists()
    assert not created_month.exists()
    assert pre_year.is_dir(), "原本就存在的空資料夾 2027/ 不可被刪除"
    assert cal_root.is_dir(), "行事曆根資料夾不可被刪除"

    # 套用失敗自動回滾時，也必須清除這次新建的空資料夾並保留原有的 2027/
    ev2 = box / "two.txt"
    ev2.write_text("2027-08-01 實驗討論\n2027-08-02 論文修改\n", encoding="utf-8")
    snap2 = session.ingest([ev2])
    c2 = next(c for c in snap2["cards"] if c["status"] == "proposed")
    t1 = Path(c2["changes"][0]["target"])
    t2 = Path(c2["changes"][1]["target"])
    orig_write = wb._write_atomic

    def fail_second(path: Path, data: bytes) -> None:
        if path == t2:
            raise OSError("disk full")
        orig_write(path, data)

    monkeypatch.setattr(wb, "_write_atomic", fail_second)
    session.use(c2["card_id"])
    assert not t1.exists() and not t2.exists()
    assert not (cal_root / "2027" / "08" / "01").exists()
    assert not (cal_root / "2027" / "08").exists()
    assert pre_year.is_dir()
    assert cal_root.is_dir()


def test_s2_ingest_preserves_partial_reverted_cards(tmp_path):
    _, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()
    p1 = box / "a.jpg"
    p2 = box / "b.jpg"
    p3 = box / "c.jpg"
    _dirty_jpeg(p1, color=(10, 20, 30))
    _dirty_jpeg(p2, color=(40, 50, 60))
    _dirty_jpeg(p3, color=(70, 80, 90))

    snap1 = session.ingest([p1, p2])
    cid = snap1["cards"][0]["card_id"]
    session.use(cid)
    t2 = Path(snap1["cards"][0]["changes"][1]["target"])
    t2.write_bytes(b"user-edit")

    rev = session.revert(cid)
    assert next(c for c in rev["cards"] if c["card_id"] == cid)["status"] == "partial_reverted"

    snap2 = session.ingest([p3])
    kept = [c for c in snap2["cards"] if c["card_id"] == cid]
    assert kept and kept[0]["status"] == "partial_reverted"


def test_s3_random_id_no_undo_collision_and_deterministic_rank(tmp_path):
    _, view, wb, _, s1 = _boot(
        tmp_path,
        extra={
            "同分甲": _simple_text_mod("同分甲", "a", accepts_init=0),
            "同分乙": _simple_text_mod("同分乙", "b", accepts_init=0),
        },
    )
    s2 = wb.Session(s1.app)
    box = tmp_path / "box"
    box.mkdir()
    f = box / "note.txt"
    f.write_text("hi", encoding="utf-8")

    sn1 = s1.ingest([f])
    sn2 = s2.ingest([f])
    id1 = sn1["cards"][0]["card_id"]
    id2 = sn2["cards"][0]["card_id"]
    assert id1 != id2, "不同 Session 重開不應算出相同識別碼"
    assert sn1["cards"][0]["chain"] == sn2["cards"][0]["chain"], "同分排序不可依隨機識別碼"

    # 預先佔用 undo_root/<id1> 模擬舊備份撞號 → 套用後舊 manifest 不得被覆寫，且仍可復原本次套用
    old_undo = s1.undo_root / id1
    old_undo.mkdir(parents=True, exist_ok=True)
    sentinel = json.dumps({"card_id": id1, "sentinel": "OLD_BACKUP"})
    (old_undo / "manifest.json").write_text(sentinel, encoding="utf-8")

    s1.use(id1)
    target = Path(sn1["cards"][0]["changes"][0]["target"])
    assert target.exists()
    assert (old_undo / "manifest.json").read_text(encoding="utf-8") == sentinel
    s1.revert(id1)
    assert not target.exists()
    assert view.reports == []


def test_s4_unseen_decoys_rejected_and_valid_schedules_accepted(tmp_path):
    home, _, _, _, session = _boot(tmp_path, bundled=("事件工作台", "量測統計", "行事曆"))
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_root)}, ensure_ascii=False), encoding="utf-8"
    )
    box = tmp_path / "box"
    box.mkdir()

    # 行事曆反例（均須不出卡片）
    cal_decoys = [
        ("svc.txt", "2027-01-05 08:00 service started\n2027-01-05 08:01 worker ready\n"),
        ("sshd.txt", "2027/01/05 server01 sshd: session opened\n"),
        ("telecom.txt", "2027-01-25 電信費 499\n"),
        ("transfer.txt", "2027-01-25 本期費用 1,580，請於期限前完成轉帳\n"),
        ("release.txt", "2027-01-05 v1.2.0 released\n"),
        ("profile.txt", "姓名 王小明\n2001-03-04 出生\n"),
    ]
    for name, content in cal_decoys:
        p = box / name
        p.write_text(content, encoding="utf-8")
        snap = session.ingest([p])
        assert snap["cards"] == [], f"行事曆反例 {name} 誤出卡片：{snap['cards']}"

    # 量測統計反例：分機表（排序、未排序／共用分機）
    for name, content in (
        ("ext_seq.csv", "name,dept,ext\n王小明,研發,201\n林小華,研發,202\n陳大文,行政,305\n李小美,行政,306\n"),
        ("ext_shared.csv", "name,dept,ext\n王小明,研發,215\n林小華,研發,218\n陳大文,行政,342\n李小美,行政,349\n張三,業務,412\n"),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        snap = session.ingest([p])
        assert snap["cards"] == [], f"量測統計反例 {name} 誤出卡片：{snap['cards']}"

    # 正例（均須通過）
    valid_cases = [
        ("v1.txt", "2027-03-01 14:00 和教授開會\n", {"2027/03/01": ["14:00 和教授開會"]}),
        ("v2.txt", "2027-03-05 社團聚餐\n", {"2027/03/05": ["社團聚餐"]}),
        ("v3.txt", "- 2027/03/09 看牙醫\n", {"2027/03/09": ["看牙醫"]}),
        (
            "v4.txt",
            "2027-03-12 09:30 小組討論\n2027-03-12 晚上聚會\n",
            {"2027/03/12": ["09:30 小組討論", "晚上聚會"]},
        ),
    ]
    for name, content, expect in valid_cases:
        p = box / name
        p.write_text(content, encoding="utf-8")
        snap = session.ingest([p])
        proposed = [c for c in snap["cards"] if c["status"] == "proposed"]
        assert len(proposed) == 1 and proposed[0]["chain"] == ["行事曆"], f"正例 {name} 失敗：{snap}"
        session.use(proposed[0]["card_id"])
        for rel, lines in expect.items():
            got = (cal_root / rel / "行程.txt").read_text(encoding="utf-8")
            for ln in lines:
                assert ln in got, f"正例 {name} 缺 {ln}"
