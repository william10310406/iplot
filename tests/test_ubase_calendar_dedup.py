"""行事曆事件去重 TDD 測試：重複選檔、部分重複、精確比對、同批去重與位元組保留復原。"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

from conftest import FakeView

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
MODULES_SRC = ROOT / "modules"


def _boot(tmp_path: Path):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True, exist_ok=True)
    for name in ("事件工作台", "行事曆"):
        shutil.copytree(MODULES_SRC / name, home / "modules" / name)
    cal_root = tmp_path / "cal"
    cal_root.mkdir()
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
    assert card2["changes"][0]["target"].endswith("2027/03/07/行程.txt")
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
