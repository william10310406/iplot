"""行事曆事件去重 TDD 測試：重複選檔、部分重複、精確比對、同批去重與位元組保留復原。"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

from conftest import FakeView, make_module

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
MODULES_SRC = ROOT / "modules"


def _boot(tmp_path: Path, *, bundled: tuple[str, ...] = ("事件工作台", "行事曆"), extra: dict[str, str] | None = None):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True, exist_ok=True)
    for name in bundled:
        shutil.copytree(MODULES_SRC / name, home / "modules" / name)
    for name, src in (extra or {}).items():
        make_module(home / "modules", name, src)
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
    if "行事曆" in bundled:
        (home / "modules" / "行事曆" / "設定.json").write_text(
            json.dumps({"資料夾": str(cal_root)}, ensure_ascii=False), encoding="utf-8"
        )
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    wb_spec = importlib.util.spec_from_file_location("ub_dedup_wb", info.folder / "workbench.py")
    wb = importlib.util.module_from_spec(wb_spec)
    wb_spec.loader.exec_module(wb)
    session = wb.Session(App(core, info))
    box = tmp_path / "box"
    box.mkdir()
    return cal_root, box, session


def _proposed(snap: dict) -> list[dict]:
    return [c for c in snap["cards"] if c["status"] == "proposed"]


def test_reselecting_same_or_trimmed_whitespace_entries_produces_no_card(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    cal_root, box, session = _boot(tmp_path)

    src = box / "oral.txt"
    src.write_text("2027-03-05 10:00 論文口試\n", encoding="utf-8")

    # 第一次選取並套用
    s1 = session.ingest([src])
    assert len(_proposed(s1)) == 1
    session.use(_proposed(s1)[0]["card_id"])
    target = cal_root / "2027" / "03" / "05" / "行程.txt"
    orig_bytes = target.read_bytes()
    assert orig_bytes == "10:00 論文口試\n".encode()

    # 第二次選同一份檔 → 不出現 proposed 卡片，檔案位元組不動
    s2 = session.ingest([src])
    assert _proposed(s2) == []
    assert target.read_bytes() == orig_bytes

    # 既有檔與輸入行首尾多空白 → 仍視為重複不出卡，既有檔原封不動
    ws_bytes = "  10:00 論文口試  \n".encode()
    target.write_bytes(ws_bytes)
    src_ws = box / "oral_ws.txt"
    src_ws.write_text("  2027-03-05   10:00 論文口試  \n", encoding="utf-8")
    s3 = session.ingest([src_ws])
    assert _proposed(s3) == []
    assert target.read_bytes() == ws_bytes


def test_exact_match_keeps_different_time_or_content(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    cal_root, box, session = _boot(tmp_path)

    target = cal_root / "2027" / "03" / "05" / "行程.txt"
    target.parent.mkdir(parents=True)
    target.write_text("10:00 論文口試\n", encoding="utf-8")

    src = box / "similar.txt"
    src.write_text(
        "2027-03-05 10:30 論文口試\n"
        "2027-03-05 10:00 論文口試（預演）\n",
        encoding="utf-8",
    )
    snap = session.ingest([src])
    cards = _proposed(snap)
    assert len(cards) == 1
    session.use(cards[0]["card_id"])
    lines = target.read_text(encoding="utf-8").splitlines()
    assert lines == ["10:00 論文口試", "10:30 論文口試", "10:00 論文口試（預演）"]


def test_partial_duplicate_same_day_and_cross_day_skips_existing_and_reports_details(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    cal_root, box, session = _boot(tmp_path)

    d5 = cal_root / "2027" / "03" / "05" / "行程.txt"
    d5.parent.mkdir(parents=True)
    d5.write_text("10:00 論文口試\n", encoding="utf-8")

    # 同日部分重複 + 跨日新增
    src = box / "mix.txt"
    src.write_text(
        "2027-03-05 10:00 論文口試\n"
        "2027-03-05 14:00 討論\n"
        "2027-03-06 09:00 早會\n",
        encoding="utf-8",
    )
    snap = session.ingest([src])
    card = _proposed(snap)[0]
    detail_text = "\n".join(card["details"])
    assert "10:00 論文口試" in detail_text and "略過" in detail_text
    assert "14:00 討論" in detail_text and "09:00 早會" in detail_text
    session.use(card["card_id"])
    assert d5.read_text(encoding="utf-8").splitlines() == ["10:00 論文口試", "14:00 討論"]
    d6 = cal_root / "2027" / "03" / "06" / "行程.txt"
    assert d6.read_text(encoding="utf-8").splitlines() == ["09:00 早會"]

    # 2027-03-05 全部重複、只有 2027-03-07 有新行程 → changes 只含 03-07，summary 寫 2027-03-07
    src2 = box / "only_new_day.txt"
    src2.write_text(
        "2027-03-05 10:00 論文口試\n"
        "2027-03-07 15:00 指導老師會議\n",
        encoding="utf-8",
    )
    snap2 = session.ingest([src2])
    card2 = _proposed(snap2)[0]
    assert len(card2["changes"]) == 1
    assert Path(card2["changes"][0]["target"]).as_posix().endswith("2027/03/07/行程.txt")
    assert "2027-03-07" in card2["summary"]
    assert "10:00 論文口試" in "\n".join(card2["details"]) and "略過" in "\n".join(card2["details"])


def test_duplicate_within_single_file_and_across_same_batch(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    cal_root, box, session = _boot(tmp_path)

    # 單檔內重複兩次 → 只寫 1 次並在 details 標明略過
    single = box / "dup_self.txt"
    single.write_text(
        "2027-03-05 10:00 論文口試\n"
        "2027-03-05 10:00 論文口試\n",
        encoding="utf-8",
    )
    s_single = session.ingest([single])
    c_single = _proposed(s_single)[0]
    assert "略過" in "\n".join(c_single["details"]) and "重複" in "\n".join(c_single["details"])
    session.use(c_single["card_id"])
    target = cal_root / "2027" / "03" / "05" / "行程.txt"
    assert target.read_text(encoding="utf-8").splitlines() == ["10:00 論文口試"]

    # 同一批兩檔重複：先套用 A（含口試），點 B「用」觸發過期重算後只剩「14:00 討論」
    target.unlink()
    fa = box / "a.txt"
    fb = box / "b.txt"
    fa.write_text("2027-03-05 10:00 論文口試\n", encoding="utf-8")
    fb.write_text("2027-03-05 10:00 論文口試\n2027-03-05 14:00 討論\n", encoding="utf-8")
    s_batch = session.ingest([fa, fb])
    cards = _proposed(s_batch)
    assert len(cards) == 2
    card_a = next(c for c in cards if str(fa) in c["inputs"])
    card_b = next(c for c in cards if str(fb) in c["inputs"])
    session.use(card_a["card_id"])
    assert target.read_text(encoding="utf-8").splitlines() == ["10:00 論文口試"]

    rebuilt = session.use(card_b["card_id"])
    re_b = _proposed(rebuilt)
    assert len(re_b) == 1
    assert "10:00 論文口試" in "\n".join(re_b[0]["details"]) and "略過" in "\n".join(re_b[0]["details"])
    session.use(re_b[0]["card_id"])
    assert target.read_text(encoding="utf-8").splitlines() == ["10:00 論文口試", "14:00 討論"]

    # 同一批兩檔完全重複：套用 A 後點 B「用」重算不再出現 proposed 卡片
    target.unlink()
    fc = box / "c.txt"
    fd = box / "d.txt"
    fc.write_text("2027-03-05 10:00 論文口試\n", encoding="utf-8")
    fd.write_text("2027-03-05 10:00 論文口試\n", encoding="utf-8")
    s_batch2 = session.ingest([fc, fd])
    cards2 = _proposed(s_batch2)
    assert len(cards2) == 2
    session.use(cards2[0]["card_id"])
    after_d = session.use(cards2[1]["card_id"])
    assert _proposed(after_d) == []
    assert target.read_text(encoding="utf-8").splitlines() == ["10:00 論文口試"]


def test_existing_file_bytes_preserved_and_revert_restores_exact_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    cal_root, box, session = _boot(tmp_path)

    target = cal_root / "2027" / "03" / "05" / "行程.txt"
    target.parent.mkdir(parents=True)
    # 含首尾空白、CRLF 與無結尾換行
    orig_bytes = "  08:00 早會  \r\n10:00 論文口試".encode()
    target.write_bytes(orig_bytes)

    src = box / "add.txt"
    src.write_text("2027-03-05 10:00 論文口試\n2027-03-05 14:00 討論\n", encoding="utf-8")
    snap = session.ingest([src])
    card = _proposed(snap)[0]
    session.use(card["card_id"])

    new_bytes = target.read_bytes()
    assert new_bytes.startswith(orig_bytes)
    assert new_bytes == orig_bytes + "\n14:00 討論\n".encode()

    session.revert(card["card_id"])
    assert target.read_bytes() == orig_bytes


def test_calendar_all_existing_returns_done_for_confident_and_subtle_but_not_non_utf8(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    cal_root, box, session = _boot(tmp_path)
    mind_path = Path(session.app.home, "modules", "行事曆", ".local", "mind.json")

    # 1. 有把握（帶 HH:MM）全部已記過 → 回 done、不在 unknown、不寫回饋
    d5 = cal_root / "2027" / "03" / "05" / "行程.txt"
    d5.parent.mkdir(parents=True)
    d5.write_text("10:00 論文口試\n", encoding="utf-8")
    f_conf = box / "oral.txt"
    f_conf.write_text("2027-03-05 10:00 論文口試\n", encoding="utf-8")
    s1 = session.ingest([f_conf])
    assert _proposed(s1) == []
    assert s1["unknown_items"] == []
    assert "這個還沒人會" not in s1["notice_text"]
    assert s1["done_items"] == [
        {"name": "oral.txt", "path": str(f_conf), "module": "行事曆", "message": "這些行程已經在行事曆裡"}
    ]
    assert s1["status"] == "done"
    assert not mind_path.exists()

    # 2. 沒把握（缺 HH:MM）全部已記過 → 同樣回 done
    d6 = cal_root / "2027" / "03" / "06" / "行程.txt"
    d6.parent.mkdir(parents=True)
    d6.write_text("社團聚餐\n", encoding="utf-8")
    f_sub = box / "club.txt"
    f_sub.write_text("2027-03-06 社團聚餐\n", encoding="utf-8")
    s2 = session.ingest([f_sub])
    assert _proposed(s2) == []
    assert s2["unknown_items"] == []
    assert s2["done_items"] == [
        {"name": "club.txt", "path": str(f_sub), "module": "行事曆", "message": "這些行程已經在行事曆裡"}
    ]

    # 3. 既有 行程.txt 不是 UTF-8 而沒動 → 不可說成已經有了（不可回 done）
    d7 = cal_root / "2027" / "03" / "07" / "行程.txt"
    d7.parent.mkdir(parents=True)
    raw_bad = b"\xff\xfe\x00not-utf8"
    d7.write_bytes(raw_bad)
    f_bad = box / "bad.txt"
    f_bad.write_text("2027-03-07 10:00 測試\n", encoding="utf-8")
    s3 = session.ingest([f_bad])
    assert _proposed(s3) == []
    assert s3["done_items"] == []
    assert d7.read_bytes() == raw_bad

    # 4. 一部分已記過 → 照常出卡片、done_items 為空、details 說明略過項目
    f_part = box / "part.txt"
    f_part.write_text("2027-03-05 10:00 論文口試\n2027-03-05 15:00 實驗討論\n", encoding="utf-8")
    s4 = session.ingest([f_part])
    assert len(_proposed(s4)) == 1
    assert s4["done_items"] == []
    assert "略過" in "\n".join(_proposed(s4)[0]["details"])


def test_done_coexists_with_other_module_card_and_with_unknown_files(tmp_path, monkeypatch):
    monkeypatch.setenv("IPLOT_CALENDAR_TODAY", "2027-03-01")
    other_mod = '''
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "other.out"
MIN_API = 8
NET = {}


def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    src = Path(event["path"])
    if not src.name.startswith("card_"):
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "o")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / f"{src.stem}.out"
    sp.write_bytes(b"OK")
    return {
        "kind": "card",
        "card_id": "o1",
        "emit_type": EMITS,
        "summary": "別的模組產出",
        "details": [],
        "context_key": "k",
        "accepts": 0,
        "rejects": 0,
        "confident": True,
        "changes": [{"op": "create", "target": str(Path(event["parent_dir"]) / sp.name), "staged": str(sp), "size": 2}],
    }
'''
    cal_root, box, session = _boot(tmp_path, bundled=("事件工作台", "行事曆"), extra={"別的模組": other_mod})
    d5 = cal_root / "2027" / "03" / "05" / "行程.txt"
    d5.parent.mkdir(parents=True)
    d5.write_text("10:00 論文口試\n", encoding="utf-8")

    f_done = box / "already.txt"
    f_done.write_text("2027-03-05 10:00 論文口試\n", encoding="utf-8")
    f_card = box / "card_note.txt"
    f_card.write_text("hello", encoding="utf-8")
    f_unk = box / "mystery.xyz"
    f_unk.write_bytes(b"\x00\x01\x02UNKNOWN\x00")

    snap = session.ingest([f_done, f_card, f_unk])
    assert [c["chain"] for c in _proposed(snap)] == [["別的模組"]]
    assert [d["name"] for d in snap["done_items"]] == ["already.txt"]
    assert snap["done_items"][0]["message"] == "這些行程已經在行事曆裡"
    assert [u["name"] for u in snap["unknown_items"]] == ["mystery.xyz"]
    assert any("這個還沒人會" in n and "mystery.xyz" in n and "already.txt" not in n for n in snap["notices"])

    # 同批兩份完全重複的行程檔：套用 A 後點 B「用」重算，不再出卡且 done_items 顯示 B 已存在
    d8 = cal_root / "2027" / "03" / "08" / "行程.txt"
    fa = box / "dup_a.txt"
    fb = box / "dup_b.txt"
    fa.write_text("2027-03-08 09:00 週會\n", encoding="utf-8")
    fb.write_text("2027-03-08 09:00 週會\n", encoding="utf-8")
    s_dup = session.ingest([fa, fb])
    cards = _proposed(s_dup)
    assert len(cards) == 2
    session.use(cards[0]["card_id"])
    after_b = session.use(cards[1]["card_id"])
    assert _proposed(after_b) == []
    assert d8.read_text(encoding="utf-8").splitlines() == ["09:00 週會"]
    assert any(d["message"] == "這些行程已經在行事曆裡" for d in after_b["done_items"])


def test_done_validation_html_escape_length_limit_and_unknown_module_chain(tmp_path):
    done_mod = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "done.test"
MIN_API = 8
NET = {}


def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {"kind": "pass"}
    name = event["name"]
    if name == "ok.txt":
        return {"kind": "done", "message": "這個已經整理過了"}
    if name == "xss.txt":
        return {"kind": "done", "message": "<script>alert(1)</script><b>hi</b>"}
    if name == "long.txt":
        return {"kind": "done", "message": "甲\\n" + "乙" * 260}
    if name == "missing.txt":
        return {"kind": "done"}
    if name == "num.txt":
        return {"kind": "done", "message": 123}
    if name == "empty.txt":
        return {"kind": "done", "message": ""}
    if name == "spaces.txt":
        return {"kind": "done", "message": "   \\n  "}
    return {"kind": "pass"}
'''
    stage_mod = '''
from pathlib import Path
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "mid.chain"
MIN_API = 8
NET = {}
def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text" or event["name"] != "chain.txt":
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "m")
    sd.mkdir(parents=True, exist_ok=True)
    mp = sd / "mid.txt"
    mp.write_text("M", encoding="utf-8")
    return {
        "kind": "stage",
        "emit_type": EMITS,
        "path": str(mp),
        "summary": "上游",
        "context_key": "s",
        "details": [],
        "accepts": 0,
        "rejects": 0,
        "confident": True,
    }
'''
    chain_done_mod = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("mid.chain",)
EMITS = "mid.done"
MIN_API = 8
NET = {}
def happened(app, event):
    if event.get("what") != "產物" or event.get("type") != "mid.chain":
        return {"kind": "pass"}
    return {"kind": "done", "message": "下游確認已完成"}
'''
    chain_card_mod = '''
from pathlib import Path
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("mid.chain",)
EMITS = "mid.card"
MIN_API = 8
NET = {}
def happened(app, event):
    if event.get("what") != "產物" or event.get("type") != "mid.chain":
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "c")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / "c.txt"
    sp.write_bytes(b"C")
    return {
        "kind": "card",
        "card_id": "cc",
        "emit_type": EMITS,
        "summary": "平行卡片",
        "details": [],
        "context_key": "ck",
        "accepts": 0,
        "rejects": 0,
        "confident": True,
        "changes": [{"op": "create", "target": str(Path(event["parent_dir"]) / "c.txt"), "staged": str(sp), "size": 1}],
    }
'''
    _, box, session = _boot(
        tmp_path,
        bundled=("事件工作台",),
        extra={
            "陌生完成": done_mod,
            "上游": stage_mod,
            "下游完成": chain_done_mod,
            "下游卡片": chain_card_mod,
        },
    )

    # 1. 陌生模組回 done
    f_ok = box / "ok.txt"
    f_ok.write_text("x", encoding="utf-8")
    s_ok = session.ingest([f_ok])
    assert s_ok["unknown_items"] == []
    assert s_ok["done_items"] == [
        {"name": "ok.txt", "path": str(f_ok), "module": "陌生完成", "message": "這個已經整理過了"}
    ]

    # 2. HTML 內容只以純文字渲染（不含 innerHTML、無真實 <script> 標籤）
    f_xss = box / "xss.txt"
    f_xss.write_text("x", encoding="utf-8")
    s_xss = session.ingest([f_xss])
    assert s_xss["done_items"][0]["message"] == "<script>alert(1)</script><b>hi</b>"
    ui_spec = importlib.util.spec_from_file_location("ub_dedup_ui", Path(session.app.module.folder, "page_ui.py"))
    ui = importlib.util.module_from_spec(ui_spec)
    ui_spec.loader.exec_module(ui)
    html = ui.render_html(s_xss)
    assert "innerHTML" not in html
    assert "done-line" in html
    assert "<script>alert(1)</script>" not in html

    # 3. 超長與換行 message → 壓成單行並截斷
    f_long = box / "long.txt"
    f_long.write_text("x", encoding="utf-8")
    s_long = session.ingest([f_long])
    msg = s_long["done_items"][0]["message"]
    assert "\n" not in msg and msg.endswith("…") and len(msg) == 201

    # 4. 非法 message（缺欄、數字、空字串、純空白）→ 不進 done_items、留白話提示
    for bad_name in ("missing.txt", "num.txt", "empty.txt", "spaces.txt"):
        fb = box / bad_name
        fb.write_text("x", encoding="utf-8")
        sb = session.ingest([fb])
        assert sb["done_items"] == [], f"{bad_name} 不應進入 done_items"
        assert any("陌生完成" in n and "格式不合契約" in n for n in sb["notices"]), f"{bad_name} 缺少提示"

    # 5. 串接途中某支線回 done：記錄 done_items，且不影響平行分支出卡片
    f_chain = box / "chain.txt"
    f_chain.write_text("x", encoding="utf-8")
    s_chain = session.ingest([f_chain])
    assert [c["chain"] for c in _proposed(s_chain)] == [["上游", "下游卡片"]]
    assert s_chain["done_items"] == [
        {"name": "chain.txt", "path": str(f_chain), "module": "下游完成", "message": "下游確認已完成"}
    ]
    assert s_chain["unknown_items"] == []
