"""tools/simulate/variety.py：同一個 seed 抽到同一組狀況；壞掉的模組只壞第一次；手滑按到旁邊；考卷 run 讀得出來。"""

import json
import random
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools/simulate"))
import variety  # noqa: E402

PERSONA = {"id": "x", "today": "看行事曆", "tasks": ["看行事曆", "新增作業", "回報問題"]}


class Rec:
    def __init__(self):
        self.steps = []

    def step(self, **kw):
        self.steps.append(kw)


def test_same_seed_same_situation_and_persona_sees_it():
    a, b = variety.Variety(7, PERSONA, 30), variety.Variety(7, PERSONA, 30)
    assert a.describe() == b.describe()
    seen = a.persona(PERSONA)["這次的狀況"]
    assert seen["什麼時候"] in variety.WHEN and seen["熟不熟"] in variety.FAMILIAR
    assert {variety.Variety(s, PERSONA, 30).style for s in range(200)} == {s[0] for s in variety.STYLES}


def test_broken_module_fails_only_the_first_time(tmp_path):
    mod = tmp_path / "modules" / "小工具"
    mod.mkdir(parents=True)
    (mod / "iplot.py").write_text('def run(app):\n    return "好了"\n', encoding="utf-8")
    v = variety.Variety(1, PERSONA, 30)
    v.fail, rec = True, Rec()
    v.break_one(tmp_path, rec)
    assert rec.steps[0]["what"] == "fail" and rec.steps[0]["module"] == "小工具"
    run = runpy.run_path(str(mod / "iplot.py"))["run"]
    app = SimpleNamespace(module=SimpleNamespace(folder=str(mod)))
    with pytest.raises(RuntimeError, match=rec.steps[0]["message"][:6]):
        run(app)
    assert run(app) == "好了"


def _symlink(link: Path, to: Path) -> bool:
    """Windows 沒開開發者模式時建不了符號連結：回 False，測試只測得到硬連結那一半。"""
    try:
        link.symlink_to(to, target_is_directory=True)
    except OSError:
        return False
    return True


def test_never_writes_through_a_link_out_of_the_sandbox(tmp_path):
    real = tmp_path / "repo" / "小工具"  # 假裝是 repo 裡真正的隨附模組
    real.mkdir(parents=True)
    (real / "iplot.py").write_text('def run(app):\n    return "好了"\n', encoding="utf-8")
    home = tmp_path / "sandbox"
    (home / "modules").mkdir(parents=True)
    linked = _symlink(home / "modules" / "小工具", real)
    hard = home / "modules" / "硬連結"
    hard.mkdir()
    (hard / "iplot.py").hardlink_to(real / "iplot.py")
    v = variety.Variety(1, PERSONA, 30)
    v.fail, rec = True, Rec()
    v.break_one(home, rec)
    assert rec.steps == [] and variety.MARK not in (real / "iplot.py").read_text(encoding="utf-8")
    assert not variety.own(hard / "iplot.py", home)
    assert not linked or not variety.own(home / "modules" / "小工具" / "iplot.py", home)
    assert variety.own(home / "modules", home)


def test_new_module_not_made_when_modules_is_a_link(tmp_path):
    outside = tmp_path / "repo-modules"
    outside.mkdir()
    home = tmp_path / "sandbox"
    home.mkdir()
    if not _symlink(home / "modules", outside):
        (home / "modules").mkdir()  # 建不了連結：改測一般資料夾照常建得出新模組
    v = variety.Variety(5, PERSONA, 30)
    v.new_at, v.interrupt_at, rec = 0, None, Rec()
    v.tick(SimpleNamespace(rescan=lambda: None), SimpleNamespace(logs=[]), rec, home, 1)
    assert list(outside.iterdir()) == []
    assert (rec.steps == []) == (home / "modules").is_symlink()


def test_module_already_broken_is_not_patched_again(tmp_path):
    """--keep-home：第 2 段沿用同一個資料夾，已經接過壞掉補丁的模組不會再接一次（trace 才不會記了 fail 卻沒壞）。"""
    mod = tmp_path / "modules" / "小工具"
    mod.mkdir(parents=True)
    (mod / "iplot.py").write_text('def run(app):\n    return "好了"\n', encoding="utf-8")
    first, again = variety.Variety(1, PERSONA, 30), variety.Variety(2, PERSONA, 30)
    first.fail = again.fail = True
    rec = Rec()
    first.break_one(tmp_path, rec)
    again.break_one(tmp_path, rec)
    assert [x["what"] for x in rec.steps] == ["fail"]
    assert (mod / "iplot.py").read_text(encoding="utf-8").count(variety.MARK) == 1


def test_styles_follow_the_grid_words():
    import grid

    for (k, v), _ in grid.STYLE_OF.items():
        assert v in grid.ATTRS[k], (k, v)  # grid.py 改了字卻沒改對照表，這裡紅
    r = random.Random(0)
    got = {variety.from_attrs({k: v}, r) for (k, v) in grid.STYLE_OF}
    assert got == {"被打斷", "好奇", "手快"}


def test_slip_presses_a_neighbour_and_records_it():
    v = variety.Variety(3, PERSONA, 30)
    v.slip_rate, rec = 1.0, Rec()
    mods = [SimpleNamespace(name=n) for n in ("甲", "乙", "丙")]
    got = v.slip(mods, mods[0], rec)
    assert got is mods[1]
    assert rec.steps == [{"screen": "variety", "what": "slip", "intended": "甲", "actual": "乙"}]
    v.slip_rate = 0.0
    assert v.slip(mods, mods[2], rec) is mods[2]


def test_new_module_appears_once(tmp_path):
    (tmp_path / "modules").mkdir()
    v = variety.Variety(5, PERSONA, 30)
    v.new_at, v.interrupt_at, rec = 2, 2, Rec()
    view, core = SimpleNamespace(logs=[]), SimpleNamespace(rescan=lambda: None)
    v.tick(core, view, rec, tmp_path, 1)
    assert rec.steps == []
    v.tick(core, view, rec, tmp_path, 2)
    v.tick(core, view, rec, tmp_path, 3)
    whats = [s["what"] for s in rec.steps]
    assert whats == ["interrupt", "new_module"]
    assert (tmp_path / "modules" / rec.steps[1]["module"] / "iplot.py").is_file()
    assert any("叫走" in x for x in view.logs)


def test_excluded_runs(tmp_path):
    f = tmp_path / "runs.json"
    f.write_text(json.dumps({"runs": ["ang1/abc", "n5/def123"]}), encoding="utf-8")
    assert variety.excluded(f) == {"abc", "def123"}
    assert variety.excluded(None) == set()
