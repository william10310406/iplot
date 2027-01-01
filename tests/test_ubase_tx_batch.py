"""通用底座驗收測試：U3 安全預覽、多檔批次（5 張與 100 張 <30s）、同目標衝突拆分與完整復原。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import time
from pathlib import Path

from conftest import FakeView
from PIL import Image

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
MODULES_SRC = ROOT / "modules"


def _init_bench(tmp_path: Path):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True)
    for name in ("事件工作台", "量測統計", "照片清理", "行事曆"):
        shutil.copytree(MODULES_SRC / name, home / "modules" / name)
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    spec = importlib.util.spec_from_file_location("ub_tx_wb", info.folder / "workbench.py")
    wb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wb)
    return home, view, wb.Session(App(core, info))


def _dir_digest(folder: Path) -> dict[str, str]:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(folder))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _tiny_jpeg(path: Path, color: tuple[int, int, int]) -> None:
    img = Image.new("RGB", (4, 4), color)
    exif = Image.Exif()
    exif[0x010E] = "private"
    img.save(path, format="JPEG", exif=exif.tobytes())


def _set_cal_root(home: Path, cal_dir: Path) -> None:
    (home / "modules" / "行事曆" / "設定.json").write_text(
        json.dumps({"資料夾": str(cal_dir)}, ensure_ascii=False), encoding="utf-8"
    )


def test_u3_preview_no_touch_dismiss_isolated_and_full_revert(tmp_path):
    home, view, session = _init_bench(tmp_path)
    box = tmp_path / "box"
    box.mkdir()
    cal_dir = tmp_path / "cal"
    cal_dir.mkdir()
    _set_cal_root(home, cal_dir)

    day_file = cal_dir / "2027" / "05" / "10" / "行程.txt"
    day_file.parent.mkdir(parents=True)
    day_file.write_text("舊行程：讀書會\n", encoding="utf-8")
    old_hash = hashlib.sha256(day_file.read_bytes()).hexdigest()

    meas = box / "m.csv"
    meas.write_text("condition,value\na,1.1\na,1.2\na,1.0\nb,2.1\nb,2.2\nb,2.0\n", encoding="utf-8")
    pic = box / "p.jpg"
    _tiny_jpeg(pic, (10, 20, 30))
    ev = box / "e.txt"
    ev.write_text("2027-05-10 下午牙醫\n", encoding="utf-8")

    before_box = _dir_digest(box)
    before_cal = _dir_digest(cal_dir)

    snap = session.ingest([meas, pic, ev])
    assert len(snap["cards"]) == 3
    # 預覽前零變動
    assert _dir_digest(box) == before_box
    assert _dir_digest(cal_dir) == before_cal

    # 不要只影響該張卡片
    pic_card = next(c for c in snap["cards"] if c["chain"] == ["照片清理"])
    session.reject(pic_card["card_id"])
    assert _dir_digest(box) == before_box

    # 套用另外兩張，再復原
    meas_card = next(c for c in snap["cards"] if c["chain"] == ["量測統計"])
    cal_card = next(c for c in snap["cards"] if c["chain"] == ["行事曆"])
    session.use(meas_card["card_id"])
    session.use(cal_card["card_id"])
    assert Path(meas_card["changes"][0]["target"]).exists()
    assert "下午牙醫" in day_file.read_text(encoding="utf-8")

    session.revert(meas_card["card_id"])
    session.revert(cal_card["card_id"])
    assert not Path(meas_card["changes"][0]["target"]).exists()
    assert hashlib.sha256(day_file.read_bytes()).hexdigest() == old_hash
    assert _dir_digest(box) == before_box
    assert view.reports == []


def test_u3_same_target_conflict_splits_and_keeps_both_contents(tmp_path):
    home, _, session = _init_bench(tmp_path)
    box = tmp_path / "box"
    box.mkdir()
    cal_dir = tmp_path / "cal"
    cal_dir.mkdir()
    _set_cal_root(home, cal_dir)

    f1 = box / "a.txt"
    f2 = box / "b.txt"
    f1.write_text("2027-06-01 早上開會\n", encoding="utf-8")
    f2.write_text("2027-06-01 晚上聚餐\n", encoding="utf-8")

    snap = session.ingest([f1, f2])
    assert len(snap["cards"]) == 2, "同批寫到同一目標必須拆成不同卡片"
    first, second = snap["cards"][0], snap["cards"][1]
    session.use(first["card_id"])

    # 套用第二張時因預覽過期自動重產，再套用新卡片
    after = session.use(second["card_id"])
    rebuilt = [c for c in after["cards"] if c["status"] == "proposed"]
    assert rebuilt, "前張套用後，後張應因預覽過期重新產生"
    session.use(rebuilt[0]["card_id"])

    target = cal_dir / "2027" / "06" / "01" / "行程.txt"
    text = target.read_text(encoding="utf-8")
    assert "早上開會" in text and "晚上聚餐" in text


def test_u3_batch_5_and_100_photos_single_card_under_30s(tmp_path):
    _, view, session = _init_bench(tmp_path)
    box5 = tmp_path / "b5"
    box5.mkdir()
    pics5 = []
    for i in range(5):
        p = box5 / f"img_{i}.jpg"
        _tiny_jpeg(p, (i * 40, 10, 20))
        pics5.append(p)
    snap5 = session.ingest(pics5)
    assert len(snap5["cards"]) == 1
    c5 = snap5["cards"][0]
    assert c5["file_count"] == 5 and len(c5["changes"]) == 5
    session.use(c5["card_id"])
    for ch in c5["changes"]:
        assert Path(ch["target"]).exists()
    session.revert(c5["card_id"])
    for ch in c5["changes"]:
        assert not Path(ch["target"]).exists()

    box100 = tmp_path / "b100"
    box100.mkdir()
    pics100 = []
    for i in range(100):
        p = box100 / f"p_{i:03d}.jpg"
        _tiny_jpeg(p, (i % 250, (i * 3) % 250, 90))
        pics100.append(p)
    t0 = time.monotonic()
    snap100 = session.ingest(pics100)
    elapsed = time.monotonic() - t0
    assert elapsed < 30.0, f"100 張小照片超過 30 秒：{elapsed:.2f}s"
    assert len(snap100["cards"]) == 1
    assert snap100["cards"][0]["file_count"] == 100
    assert view.reports == []
