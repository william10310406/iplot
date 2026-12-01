"""隨附模組「版本」（D184）：回到舊版再改會長出新的一支、好幾支並存、換用哪一支；族譜照模擬 batch3 的格式。"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "modules" / "版本"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"_ver_{name}", HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HERE))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(HERE))
    return mod


vb = _load("vbranch")
mod = _load("iplot")


def _module(tmp_path, code="def run(app):\n    app.log('v1')\n", version="1.0.0"):
    folder = tmp_path / "modules" / "天氣"
    folder.mkdir(parents=True)
    (folder / "iplot.py").write_text(code, encoding="utf-8")
    (folder / "CHANGELOG.md").write_text(f"# Changelog\n\n## [{version}]\n\n- 第一版\n", encoding="utf-8")
    return folder


def _edit(folder, code, stamp):
    """像模擬使用者改程式：舊的存進 .history/，升一個個人版本，記族譜（含內容雜湊）。"""
    hist = folder / ".history"
    hist.mkdir(exist_ok=True)
    old = (folder / "iplot.py").read_bytes()
    (hist / f"{stamp}.py").write_bytes(old)
    parent = vb.version(folder)
    new = vb.next_personal(folder, parent)
    log = (folder / "CHANGELOG.md").read_text(encoding="utf-8")
    head, _, rest = log.partition("\n")
    (folder / "CHANGELOG.md").write_text(f"{head}\n\n## [{new}]\n\n- 改了\n{rest}", encoding="utf-8")
    (folder / "iplot.py").write_text(code, encoding="utf-8")
    vb._append(folder, {"version": new, "parent": parent, "trigger": None, "kind": "edit", "sha": vb.sha(code.encode()),
                         "parent_sha": vb.sha(old)})
    return new


def test_fork_from_old_version_makes_a_second_child(tmp_path):
    f = _module(tmp_path)
    v1 = _edit(f, "def run(app):\n    app.log('v2')\n", "2026-12-01_100000")
    v2 = _edit(f, "def run(app):\n    1/0\n", "2026-12-01_110000")
    assert (v1, v2) == ("1.0.0+本機.1", "1.0.0+本機.2")
    snaps = vb.snapshots(f)
    assert [s["version"] for s in snaps] == ["1.0.0+本機.1", "1.0.0"]  # 新到舊；內容認得出是哪一版
    row = vb.fork(f, snaps[0]["name"], trigger="abc")
    assert row["parent"] == "1.0.0+本機.1" and row["version"] == "1.0.0+本機.3"  # 不會跟 本機.2 撞號
    assert row["kind"] == "fork" and row["from"] == v2 and row["trigger"] == "abc"
    assert "v2" in (f / "iplot.py").read_text(encoding="utf-8") and vb.version(f) == row["version"]
    parents = [r["parent"] for r in vb.lineage(f)]
    assert parents.count("1.0.0+本機.1") == 2  # 版本樹分岔了：本機.1 有兩個孩子
    assert [b["version"] for b in vb.branches(f)] == ["1.0.0+本機.3", v2]


def test_switch_back_and_forth_keeps_both_branches(tmp_path):
    f = _module(tmp_path)
    _edit(f, "def run(app):\n    app.log('a')\n", "2026-12-01_100000")
    (f / "helper.py").write_text("X = 1\n", encoding="utf-8")
    broken = vb.version(f)
    vb.fork(f, vb.snapshots(f)[0]["name"])
    assert (f / "helper.py").exists()  # 快照只有 iplot.py：其他程式檔照現在的
    (f / "helper.py").unlink()
    (f / "data").mkdir()
    (f / "data" / "x.txt").write_text("資料", encoding="utf-8")
    key = next(b["key"] for b in vb.branches(f) if not b["current"])
    assert vb.switch(f, key) == broken
    assert (f / "helper.py").read_text(encoding="utf-8") == "X = 1\n" and "'a'" in (f / "iplot.py").read_text(encoding="utf-8")
    assert (f / "data" / "x.txt").exists()  # 資料夾不動
    other = next(b for b in vb.branches(f) if not b["current"])
    assert other["version"] == "1.0.0+本機.2"
    vb.switch(f, other["key"])
    assert vb.version(f) == "1.0.0+本機.2" and len(vb.branches(f)) == 2


def test_unknown_snapshot_parent_is_its_time_and_bad_names_refused(tmp_path):
    f = _module(tmp_path, version="0.3.0")
    (f / ".history").mkdir()
    (f / ".history" / "2026-11-30_090000.py").write_text("def run(app):\n    pass\n", encoding="utf-8")
    (f / ".history" / "notes.py").write_text("不是快照", encoding="utf-8")
    assert [s["name"] for s in vb.snapshots(f)] == ["2026-11-30_090000.py"]
    row = vb.fork(f, "2026-11-30_090000.py")
    assert row["parent"] == "@2026-11-30_090000" and row["version"] == "0.3.0+本機.1"
    for bad in ("../iplot.py", "notes.py"):
        with pytest.raises(ValueError):
            vb.fork(f, bad)
    for bad in ("../x", ".tmp", "沒有這一支"):
        with pytest.raises(ValueError):
            vb.switch(f, bad)


def test_same_version_on_both_sides_is_refused_without_touching_files(tmp_path):
    f = _module(tmp_path)
    (f / ".local" / "branches" / "1.0.0").mkdir(parents=True)
    (f / ".local" / "branches" / "1.0.0" / "iplot.py").write_text("別的", encoding="utf-8")
    before = (f / "iplot.py").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        vb.switch(f, "1.0.0")
    assert (f / "iplot.py").read_text(encoding="utf-8") == before
    assert (f / ".local" / "branches" / "1.0.0" / "iplot.py").read_text(encoding="utf-8") == "別的"


def test_lineage_skips_broken_lines_and_no_changelog_is_unversioned(tmp_path):
    f = tmp_path / "m"
    f.mkdir()
    (f / "iplot.py").write_text("pass\n", encoding="utf-8")
    (f / ".local").mkdir()
    (f / ".local" / "lineage.jsonl").write_text('壞掉\n{"version": "0.0.0+本機.4"}\n[1]\n', encoding="utf-8")
    assert [r["version"] for r in vb.lineage(f)] == ["0.0.0+本機.4"]
    assert vb.next_personal(f, None) == "0.0.0+本機.5"
    assert vb.branches(f)[0]["version"] == vb.UNVERSIONED and vb.snapshots(f) == []
    assert vb.save_head(f) == vb.UNVERSIONED


class FakeApp:
    def __init__(self, home):
        self.home, self.logs, self.edited, self.pages, self.rescans = home, [], [], [], 0

    def log(self, text):
        self.logs.append(text)

    def edit(self, path):
        self.edited.append(path)

    def rescan(self):
        self.rescans += 1

    def page(self, title, html, api):
        self.pages.append((title, html, api))


class Info:
    def __init__(self, folder):
        self.folder, self.file, self.name, self.title = folder, folder / "iplot.py", folder.name, folder.name


def test_menu_page_fork_and_use_with_the_mouse(tmp_path):
    f = _module(tmp_path)
    _edit(f, "def run(app):\n    app.log('v2')\n", "2026-12-01_100000")
    app = FakeApp(tmp_path)
    mod.run(app)
    assert app.logs[-1] == mod.T["hello"]
    assert mod.items(app, Info(f)) == [(mod.T["menu"], "open_versions")]
    mod.open_versions(app, Info(f))
    title, page, api = app.pages[-1]
    assert "天氣" in title and "從這一版再改" in page and "1.0.0+本機.1" in page and "__" not in page
    r = api.fork("1.0.0")  # 傳畫面上看得到的版本也行（模擬使用者看的是字）
    assert r["ok"] == "1.0.0+本機.2" and app.edited == [f / "iplot.py"] and app.rescans == 1
    assert vb.lineage(f)[-1]["parent"] == "1.0.0"
    r = api.use("1.0.0+本機.1")
    assert r["ok"] == "1.0.0+本機.1" and "現在用的是" in app.logs[-1]
    assert api.use("沒有這一支")["error"] and api.fork("2099-01-01_000000.py")["error"]


def test_same_key_message_and_empty_page(tmp_path):
    f = _module(tmp_path)
    (f / ".local" / "branches" / "1.0.0").mkdir(parents=True)
    app = FakeApp(tmp_path)
    assert mod.Api(app, Info(f)).use("1.0.0") == {"error": mod.T["same_key"]}
    mod.open_versions(app, Info(f))
    assert mod.T["no_snaps"] in app.pages[-1][1]


def test_bundled_modules_get_no_menu_and_are_refused(tmp_path):
    f = tmp_path / "modules" / "互通"
    f.mkdir(parents=True)
    app = FakeApp(tmp_path)
    assert mod.items(app, Info(f)) == []
    mod.open_versions(app, Info(f))
    assert app.pages == [] and "隨附" in app.logs[-1]


def test_bundled_list_matches_tidy():
    tidy = _load_tidy()
    assert set(mod.BUNDLED) == set(tidy.BUNDLED)


def _load_tidy():
    spec = importlib.util.spec_from_file_location("_tidy", ROOT / "modules" / "整理" / "iplot.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_lineage_format_matches_batch3(tmp_path):
    """math/tools/lineage.py 讀的欄位：version、parent、trigger、kind 都在。"""
    f = _module(tmp_path)
    _edit(f, "x = 1\n", "2026-12-01_100000")
    vb.fork(f, vb.snapshots(f)[0]["name"])
    row = json.loads((f / ".local" / "lineage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert {"version", "parent", "trigger", "kind"} <= set(row)
