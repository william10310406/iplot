"""把握度分層（判準-把握度.md C1–C5）TDD 驗收測試。"""

from __future__ import annotations

import datetime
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
        shutil.copytree(MODULES_SRC / name, home / "modules" / name)
    for name, src in (extra or {}).items():
        make_module(home / "modules", name, src)
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    wb_spec = importlib.util.spec_from_file_location("ub_cf_wb", info.folder / "workbench.py")
    wb = importlib.util.module_from_spec(wb_spec)
    wb_spec.loader.exec_module(wb)
    ui_spec = importlib.util.spec_from_file_location("ub_cf_ui", info.folder / "page_ui.py")
    ui = importlib.util.module_from_spec(ui_spec)
    ui_spec.loader.exec_module(ui)
    app = App(core, info)
    session = wb.Session(app)
    api = ui.WorkbenchApi(app, session)
    return home, view, core, ui, session, api


def _set_cal_root(home: Path, cal_dir: Path) -> None:
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_dir)}, ensure_ascii=False), encoding="utf-8"
    )


def _dirty_jpeg(path: Path, orientation: int = 6) -> None:
    img = Image.new("RGB", (8, 6), (20, 40, 80))
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010E] = "secret"
    img.save(path, format="JPEG", quality=95, exif=exif.tobytes())


def _clean_png(path: Path) -> None:
    w, h = 4, 4
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * w for _ in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _card_mod(name: str, marker: str, conf_expr: str | None = None, accepts_init: int = 0) -> str:
    conf_line = f'"confident": {conf_expr},' if conf_expr is not None else ""
    return f'''
import json
from pathlib import Path

PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("file.text",)
EMITS = "cf.out"
MIN_API = 8
NET = {{}}


def _mind(app):
    p = Path(app.module.folder, ".local", "mind.json")
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {{"contexts": {{}}}}


def _save(app, data):
    p = Path(app.module.folder, ".local", "mind.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def happened(app, event):
    w = event.get("what")
    if w == "喚回":
        if event.get("module") == app.module.name:
            st = _mind(app)
            st["contexts"].setdefault(event["context_key"], {{"accepts": 0, "rejects": 0, "consecutive_rejects": 0}})["consecutive_rejects"] = 0
            _save(app, st)
        return None
    if w == "回饋":
        if app.module.name in event.get("chain", []):
            ck = event.get("context_keys", {{}}).get(app.module.name)
            if ck:
                st = _mind(app)
                rec = st["contexts"].setdefault(ck, {{"accepts": {accepts_init}, "rejects": 0, "consecutive_rejects": 0}})
                if event.get("action") == "use":
                    rec["accepts"] += 1
                    rec["consecutive_rejects"] = 0
                elif event.get("action") == "reject":
                    rec["rejects"] += 1
                    rec["consecutive_rejects"] += 1
                _save(app, st)
        return None
    if w != "輸入" or event.get("type") != "file.text":
        return {{"kind": "pass"}}
    st = _mind(app)
    rec = st["contexts"].get("k", {{"accepts": {accepts_init}, "rejects": 0, "consecutive_rejects": 0}})
    if rec["consecutive_rejects"] >= 3:
        return {{
            "kind": "hidden",
            "emit_type": EMITS,
            "context_key": "k",
            "summary": "{name} 建議",
            "rejects": rec["rejects"],
            "consecutive_rejects": rec["consecutive_rejects"],
        }}
    src = Path(event["path"])
    sd = Path(app.module.folder, ".local", "stage", "s")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / f"{{src.stem}}_{marker}.txt"
    data = f"{marker}\\n".encode("utf-8")
    sp.write_bytes(data)
    target = Path(event["parent_dir"]) / sp.name
    return {{
        "kind": "card",
        "card_id": "{marker}",
        "emit_type": EMITS,
        "summary": "{name} 處理",
        "details": ["{marker}"],
        "context_key": "k",
        "accepts": rec["accepts"],
        "rejects": rec["rejects"],
        {conf_line}
        "changes": [{{"op": "create", "target": str(target), "staged": str(sp), "size": len(data)}}],
    }}
'''


def _stage_mod(name: str, emit_type: str, conf_expr: str | None) -> str:
    conf_line = f'"confident": {conf_expr},' if conf_expr is not None else ""
    return f'''
from pathlib import Path
PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("file.text",)
EMITS = "{emit_type}"
MIN_API = 8
NET = {{}}
def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {{"kind": "pass"}}
    sd = Path(app.module.folder, ".local", "stage", "m")
    sd.mkdir(parents=True, exist_ok=True)
    mp = sd / "mid.txt"
    mp.write_text("MID", encoding="utf-8")
    return {{
        "kind": "stage",
        "emit_type": EMITS,
        "path": str(mp),
        "summary": "{name}",
        "context_key": "sk",
        "details": [],
        "accepts": 0,
        "rejects": 0,
        {conf_line}
    }}
'''


def _consumer_mod(name: str, accepts_type: str, conf_expr: str | None) -> str:
    conf_line = f'"confident": {conf_expr},' if conf_expr is not None else ""
    return f'''
from pathlib import Path
PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("{accepts_type}",)
EMITS = "fin.{accepts_type}"
MIN_API = 8
NET = {{}}
def happened(app, event):
    if event.get("what") != "產物" or event.get("type") != "{accepts_type}":
        return {{"kind": "pass"}}
    sd = Path(app.module.folder, ".local", "stage", "f")
    sd.mkdir(parents=True, exist_ok=True)
    fp = sd / "out.txt"
    fp.write_bytes(b"FIN")
    target = Path(event["parent_dir"]) / "out_{accepts_type}.txt"
    return {{
        "kind": "card",
        "card_id": "fin",
        "emit_type": EMITS,
        "summary": "{name}",
        "details": [],
        "context_key": "fk",
        "accepts": 0,
        "rejects": 0,
        {conf_line}
        "changes": [{{"op": "create", "target": str(target), "staged": str(fp), "size": 3}}],
    }}
'''


def test_c1_old_module_without_confident_shows_as_subtle_and_works(tmp_path):
    _, _, _, ui, session, api = _boot(
        tmp_path,
        extra={
            "舊模組無欄": _card_mod("舊模組無欄", "old", conf_expr=None),
            "非法整數": _card_mod("非法整數", "one", conf_expr="1"),
            "非法字串": _card_mod("非法字串", "str", conf_expr='"true"'),
        },
    )
    box = tmp_path / "box"
    box.mkdir()
    f = box / "a.txt"
    f.write_text("hi", encoding="utf-8")
    snap = session.ingest([f])
    assert len(snap["cards"]) == 1
    card = snap["cards"][0]
    assert card["confident"] is False
    assert card["expanded"] is False
    for alt in card["alternatives"]:
        assert alt["confident"] is False

    html = ui.render_html(snap)
    assert "也可以：" in html
    assert "expand_card" in html
    assert "!c.expanded" in html

    opened = api.expand_card(card["card_id"])
    exp_card = next(c for c in opened["cards"] if c["card_id"] == card["card_id"])
    assert exp_card["expanded"] is True

    api.use_card(card["card_id"])
    target = Path(exp_card["changes"][0]["target"])
    assert target.exists()
    api.revert_card(card["card_id"])
    assert not target.exists()


def test_c2_confident_split_batch_chain_and_unexpanded_no_feedback(tmp_path):
    # 1. 同批有把握與沒把握不混併，且有把握排序優先；未展開不送回饋
    home, _, _, _, session, _ = _boot(
        tmp_path / "batch",
        extra={
            "低把握甲": _card_mod("低把握甲", "low", conf_expr="False", accepts_init=10),
            "高把握乙": _card_mod("高把握乙", "high", conf_expr="True", accepts_init=0),
            "條件型": '''
from pathlib import Path
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "split.out"
MIN_API = 8
NET = {}
def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    src = Path(event["path"])
    sd = Path(app.module.folder, ".local", "stage", "s")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / f"{src.stem}_sp.txt"
    sp.write_bytes(b"OK")
    return {
        "kind": "card",
        "card_id": "sp",
        "emit_type": EMITS,
        "summary": "條件型處理",
        "details": [],
        "context_key": "k",
        "accepts": 0,
        "rejects": 0,
        "confident": src.name.startswith("hi_"),
        "changes": [{"op": "create", "target": str(Path(event["parent_dir"]) / sp.name), "staged": str(sp), "size": 2}],
    }
''',
        },
    )
    box = tmp_path / "box1"
    box.mkdir()
    f1 = box / "hi_1.txt"
    f2 = box / "lo_1.txt"
    f1.write_text("1", encoding="utf-8")
    f2.write_text("2", encoding="utf-8")
    snap = session.ingest([f1, f2])
    split_cards = [c for c in snap["cards"] if c["chain"] == ["條件型"]]
    assert len(split_cards) == 2
    assert {c["confident"] for c in split_cards} == {True, False}
    assert all(c["expanded"] == c["confident"] for c in split_cards)

    # 同輸入同型別 cf.out：高把握乙（accepts=0）應排在低把握甲（accepts=10）之前
    cf_card = next(c for c in snap["cards"] if c["emit_type"] == "cf.out" and f1 == Path(c["inputs"][0]))
    assert cf_card["chain"] == ["高把握乙"]
    assert cf_card["confident"] is True and cf_card["expanded"] is True

    # 忽略未展開小字重選別檔：低把握甲拒絕計數仍為 0
    session.ingest([f1])
    low_mind = home / "modules" / "低把握甲" / ".local" / "mind.json"
    assert not low_mind.exists()

    # 2. 多步串接：T+T -> T；F+T -> F；省略+T -> F；T+F -> F
    _, _, _, _, s_chain, _ = _boot(
        tmp_path / "chain",
        extra={
            "S_TT": _stage_mod("S_TT", "t1", "True"),
            "C_TT": _consumer_mod("C_TT", "t1", "True"),
            "S_FT": _stage_mod("S_FT", "t2", "False"),
            "C_FT": _consumer_mod("C_FT", "t2", "True"),
            "S_OT": _stage_mod("S_OT", "t3", None),
            "C_OT": _consumer_mod("C_OT", "t3", "True"),
            "S_TF": _stage_mod("S_TF", "t4", "True"),
            "C_TF": _consumer_mod("C_TF", "t4", "False"),
        },
    )
    bc = tmp_path / "bc"
    bc.mkdir()
    fc = bc / "x.txt"
    fc.write_text("x", encoding="utf-8")
    sc = s_chain.ingest([fc])
    got = {c["emit_type"]: (c["confident"], c["expanded"]) for c in sc["cards"]}
    assert got["fin.t1"] == (True, True)
    assert got["fin.t2"] == (False, False)
    assert got["fin.t3"] == (False, False)
    assert got["fin.t4"] == (False, False)


def test_c2_state_preservation_alt_expired_and_restore_hidden(tmp_path):
    _, _, _, _, session, api = _boot(
        tmp_path,
        extra={
            "低甲": _card_mod("低甲", "la", conf_expr="False", accepts_init=5),
            "低乙": _card_mod("低乙", "lb", conf_expr="False", accepts_init=0),
        },
    )
    box = tmp_path / "box"
    box.mkdir()
    f = box / "note.txt"
    f.write_text("hi", encoding="utf-8")

    # (a) 展開後切換替代做法 → 保持展開
    snap = session.ingest([f])
    card = snap["cards"][0]
    assert card["expanded"] is False
    opened = api.expand_card(card["card_id"])
    assert opened["cards"][0]["expanded"] is True
    alt_id = opened["cards"][0]["alternatives"][0]["alt_id"]
    switched = session.choose_alt(card["card_id"], alt_id)
    assert switched["cards"][0]["chain"] == ["低乙"]
    assert switched["cards"][0]["expanded"] is True

    # (b) 展開後預覽過期重產 → 保持展開
    target = Path(switched["cards"][0]["changes"][0]["target"])
    target.write_text("external-edit", encoding="utf-8")
    rebuilt = session.use(switched["cards"][0]["card_id"])
    prop = next(c for c in rebuilt["cards"] if c["status"] == "proposed")
    assert prop["expanded"] is True

    # (c) 連拒 3 次進「已藏起」後按「叫回來」→ 直接顯示完整卡片（expanded=True）
    for _ in range(3):
        cur = session.ingest([f])
        pick = next(c for c in cur["cards"] if c["chain"] == ["低甲"])
        session.reject(pick["card_id"])
    hidden_snap = session.ingest([f])
    assert any(h["module"] == "低甲" for h in hidden_snap["hidden"])
    restored = session.restore_hidden("低甲", "k")
    back = next(c for c in restored["cards"] if c["chain"] == ["低甲"])
    assert back["expanded"] is True


def test_c3_c4_calendar_confidence_hhmm_today_injection(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    home, _, core, _, session, _ = _boot(tmp_path, bundled=("事件工作台", "行事曆"))
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    _set_cal_root(home, cal_root)
    box = tmp_path / "box"
    box.mkdir()

    # 標準清晰正例（>= today 且每筆都有 HH:MM）→ 100% confident=True
    for name, content in (
        ("ok1.txt", "2027-03-01 14:00 和教授開會\n"),
        ("ok2.txt", "2027-03-02 09:00 早會\n2027-03-02 15:30 討論進度\n"),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        c = session.ingest([p])["cards"][0]
        assert c["confident"] is True and c["expanded"] is True, name

    # 缺 HH:MM、單數位月日、中文日期、部分缺時間、過去日期、以及無時間的雜訊 → 絕不跳大卡（且合法格式收小字不漏接）
    subtle_cases = [
        ("no_time.txt", "2027-03-05 社團聚餐\n"),
        ("single_md.txt", "- 2027/3/9 看牙醫\n"),
        ("zh_date.txt", "2027年3月9日 社團聚餐\n"),
        ("partial_time.txt", "2027-03-02 09:00 早會\n2027-03-02 晚上聚餐\n"),
        ("past.txt", "2027-02-28 14:00 昨天的會\n"),
        ("parcel.txt", "2027-03-01 包裹已送達門市\n"),
        ("bugfix.txt", "2027-03-01 修正登入錯誤\n"),
    ]
    for name, content in subtle_cases:
        p = box / name
        p.write_text(content, encoding="utf-8")
        cards = session.ingest([p])["cards"]
        assert len(cards) == 1, f"{name} 不應漏接成 0 張：{cards}"
        assert cards[0]["confident"] is False and cards[0]["expanded"] is False, f"{name} 不應誤跳大卡"

    # 直接以 today= 參數呼叫 cal_events.happened 也生效（不依賴系統時間）
    import sys

    cal_dir = home / "modules" / "行事曆"
    sys.path.insert(0, str(cal_dir))
    try:
        import cal_events

        cal_info = next(m for g in core.top() for m in g.modules if m.name == "行事曆")
        sample = box / "ok1.txt"
        ev = {
            "what": "輸入",
            "type": "file.text",
            "path": str(sample),
            "parent_dir": str(box),
            "chain": [],
        }
        r_future = cal_events.happened(App(core, cal_info), ev, "設定.json", today=datetime.date(2027, 3, 1))
        r_past = cal_events.happened(App(core, cal_info), ev, "設定.json", today=datetime.date(2027, 3, 2))
        assert r_future["confident"] is True
        assert r_past["confident"] is False
    finally:
        sys.path.remove(str(cal_dir))
        sys.modules.pop("cal_events", None)


def test_c4_measurement_and_photo_confidence(tmp_path):
    _, _, _, _, session, _ = _boot(tmp_path, bundled=("事件工作台", "量測統計", "照片清理"))
    box = tmp_path / "box"
    box.mkdir()

    # 量測標準清晰格式：2 組以上、每組 >= 3 筆、有小數 → confident=True
    m_hi = box / "hi.csv"
    m_hi.write_text("condition,value\na,1.1\na,1.2\na,1.3\nb,2.1\nb,2.2\nb,2.3\n", encoding="utf-8")
    c_hi = session.ingest([m_hi])["cards"][0]
    assert c_hi["confident"] is True and c_hi["expanded"] is True

    # 有組少於 3 筆 → confident=False 小字
    m_small = box / "small.csv"
    m_small.write_text("condition,value\na,1.1\na,1.2\nb,2.1\nb,2.2\n", encoding="utf-8")
    c_small = session.ingest([m_small])["cards"][0]
    assert c_small["confident"] is False and c_small["expanded"] is False

    # 純整數無小數點 → confident=False 小字
    m_int = box / "ints.csv"
    m_int.write_text(
        "condition,value\na,12\na,15\na,12\na,14\nb,28\nb,30\nb,28\nb,31\n", encoding="utf-8"
    )
    c_int = session.ingest([m_int])["cards"][0]
    assert c_int["confident"] is False and c_int["expanded"] is False

    # 照片：含隱私區塊 → confident=True；乾淨圖 → pass
    dirty = box / "d.jpg"
    clean = box / "c.png"
    _dirty_jpeg(dirty)
    _clean_png(clean)
    cd = session.ingest([dirty])["cards"][0]
    assert cd["confident"] is True and cd["expanded"] is True
    assert session.ingest([clean])["cards"] == []


def test_c5_obvious_unrelated_decoys_zero_noise(tmp_path):
    home, _, _, _, session, _ = _boot(tmp_path, bundled=("事件工作台", "量測統計", "照片清理", "行事曆"))
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    _set_cal_root(home, cal_root)
    box = tmp_path / "box"
    box.mkdir()

    clean_png = box / "clean.png"
    _clean_png(clean_png)
    cases = [
        ("mystery.xyz", b"\x00\x01\x02CUSTOM\x00\xff" * 4),
        ("plain.txt", "今天天氣不錯，去公園散步。".encode()),
        ("ext.csv", "name,dept,ext\n王小明,研發,201\n林小華,研發,202\n陳大文,行政,305\n李小美,行政,306\n".encode()),
        ("sys.log", b"2027-03-01 08:15:23 [INFO] service started pid=42\n2027-03-01 08:15:24 [ERROR] timeout\n"),
    ]
    files = [clean_png]
    for name, raw in cases:
        p = box / name
        p.write_bytes(raw)
        files.append(p)

    for p in files:
        snap = session.ingest([p])
        assert snap["cards"] == [], f"明顯無關反例 {p.name} 誤出卡片或小字：{snap['cards']}"
        assert snap["status"] == "unknown"
        assert "這個還沒人會" in snap["notice_text"]


def test_c4_calendar_does_not_drop_lowercase_english_or_general_dated_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    home, _, _, _, session, _ = _boot(tmp_path, bundled=("事件工作台", "行事曆"))
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    _set_cal_root(home, cal_root)
    box = tmp_path / "box"
    box.mkdir()

    # 有合法日期、今天或之後且有 HH:MM（含全小寫英文與冒號／版本號／數字）→ confident=True
    for name, content in (
        ("en_lower.txt", "2027-03-05 14:00 dentist appointment\n"),
        ("room.txt", "2027-03-05 14:00 room 301\n"),
        ("spec.txt", "2027-03-05 14:00 review v2.0 spec\n"),
        ("zoom.txt", "2027-03-05 14:00 zoom: team sync\n"),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        cards = session.ingest([p])["cards"]
        assert len(cards) == 1, f"{name} 不應被丟棄：{cards}"
        assert cards[0]["confident"] is True and cards[0]["expanded"] is True, name

    # 有合法日期但缺 HH:MM 或過去日期 → 至少收成小字，不誤跳大卡
    for name, content in (
        ("en_notime.txt", "2027-03-05 dentist appointment\n"),
        ("fee_line.txt", "2027-03-05 電信費 499\n"),
        ("birth.txt", "2001-03-04 出生\n"),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        cards = session.ingest([p])["cards"]
        assert len(cards) == 1, f"{name} 應至少收成小字：{cards}"
        assert cards[0]["confident"] is False and cards[0]["expanded"] is False, name

    # C5 明確系統紀錄（HH:MM:SS + 等級標記）→ 完全不出
    sys_log = box / "sys_c5.log"
    sys_log.write_text(
        "2027-03-05 08:15:23 [INFO] started\n2027-03-05 08:15:24 ERROR timeout\n",
        encoding="utf-8",
    )
    assert session.ingest([sys_log])["cards"] == []


def test_c4_measurement_supports_numeric_group_and_blocks_id_seat_yearmonth(tmp_path):
    _, _, _, _, session, _ = _boot(tmp_path, bundled=("事件工作台", "量測統計"))
    box = tmp_path / "box"
    box.mkdir()

    # 正例：數字分組 + >=2 組 + 每組 >=3 筆 + 小數點 → confident=True
    for name, content in (
        (
            "temp_yield.csv",
            "temp_c,yield\n25,10.1\n25,10.3\n25,10.2\n40,14.8\n40,15.1\n40,14.9\n",
        ),
        (
            "sample_temp.csv",
            "sample_id,temp_c,yield\nS1,25,10.1\nS2,25,10.3\nS3,25,10.2\nS4,40,14.8\nS5,40,15.1\nS6,40,14.9\n",
        ),
        (
            "conc_abs.csv",
            "conc_M,absorbance\n0.1,0.12\n0.1,0.14\n0.1,0.13\n0.5,0.61\n0.5,0.59\n0.5,0.60\n",
        ),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        cards = session.ingest([p])["cards"]
        assert len(cards) == 1, f"{name} 應辨識為量測表：{cards}"
        assert cards[0]["confident"] is True and cards[0]["expanded"] is True, name

    # 小字：每組 2 筆，或純整數重複值
    for name, content in (
        ("temp_two.csv", "temp_c,yield\n25,10.1\n25,10.3\n40,14.8\n40,15.1\n"),
        ("temp_count.csv", "temp_c,count\n25,12\n25,15\n25,12\n25,14\n40,28\n40,31\n40,28\n40,30\n"),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        cards = session.ingest([p])["cards"]
        assert len(cards) == 1, f"{name} 應收成小字：{cards}"
        assert cards[0]["confident"] is False and cards[0]["expanded"] is False, name

    # 拒絕：編號表、座位表、年月表（含帶小數業績欄）
    for name, content in (
        (
            "batch_id.csv",
            "batch,item_id\n1,1001\n1,1002\n1,1003\n2,2001\n2,2002\n2,2003\n",
        ),
        (
            "seat.csv",
            "row,seat\n1,1\n1,2\n1,3\n1,4\n1,5\n1,6\n2,1\n2,2\n2,3\n2,4\n2,5\n2,6\n",
        ),
        (
            "ym.csv",
            "year,month\n2025,1\n2025,2\n2025,3\n2025,4\n2025,5\n2025,6\n2026,1\n2026,2\n2026,3\n2026,4\n2026,5\n2026,6\n",
        ),
        (
            "ym_sales.csv",
            "year,month,sales\n2025,1,12.5\n2025,2,13.1\n2025,3,11.9\n2025,4,14.2\n2025,5,13.8\n2025,6,15.0\n"
            "2026,1,15.2\n2026,2,16.1\n2026,3,14.8\n2026,4,17.0\n2026,5,16.5\n2026,6,18.2\n",
        ),
        (
            "ym_sales_3y2m.csv",
            "year,month,sales\n2024,1,10.5\n2024,2,11.1\n2025,1,12.2\n2025,2,13.0\n2026,1,14.1\n2026,2,14.9\n",
        ),
    ):
        p = box / name
        p.write_text(content, encoding="utf-8")
        cards = session.ingest([p])["cards"]
        assert cards == [], f"{name} 不應出卡片或小字：{cards}"
