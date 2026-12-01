"""角色契約表（D181，分散式第 2 階段）：tools/contracts.json 要跟模組對得上，發佈過的形狀不准改。"""

import ast
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("contracts", ROOT / "tools" / "contracts.py")
contracts = importlib.util.module_from_spec(spec)
sys.modules["contracts"] = contracts
spec.loader.exec_module(contracts)


def test_the_table_matches_the_modules():
    provided, used, _ = contracts.survey()
    found = contracts.problems(contracts.load(), provided, used, contracts.bundled(), contracts.app_names())
    assert found == [], "\n".join(found)


def test_the_table_is_what_write_would_produce():
    """有人改了模組卻沒跑 --write（提供者、使用者對不上），或手改了表上的形狀。"""
    provided, used, names = contracts.survey()
    table = contracts.load()
    assert contracts.regenerate(table, provided, used, names) == table, "跑 python3 tools/contracts.py --write"


def test_released_contracts_keep_their_shape():
    """最新 tag 上的契約表是發佈過的：形狀不准改、不准拿掉還有人用的；連 --write 也改不了。"""
    table = contracts.load()
    for role, entry in contracts.released().items():
        if role in table:
            assert table[role]["shape"] == entry["shape"], f"{role} 發佈過，形狀不准改：請提供新的一版"
        else:
            assert not entry["users"], f"{role} 發佈過、還有人用（{entry['users']}），不准拿掉"


def test_local_contracts_say_why():
    for role, entry in contracts.load().items():
        if entry["kind"] == "local":
            assert entry.get("why"), f"{role} 只能在同一個程序，要寫為什麼"


def _module(tmp: Path, name: str, src: str, **files: str) -> None:
    (tmp / name).mkdir(parents=True)
    (tmp / name / "iplot.py").write_text(src, encoding="utf-8")
    for file, text in files.items():
        (tmp / name / f"{file}.py").write_text(text, encoding="utf-8")


def _problems(tmp: Path, table: dict | None = None, ours: set[str] = frozenset()) -> list[str]:
    provided, used, _ = contracts.survey(tmp)
    return contracts.problems(table or {}, provided, used, set(ours), contracts.app_names())


def test_shape_is_what_callers_can_pass_positionally():
    fn = ast.parse("def f(app, a, b=1, *rest, c, d=2, **kw): pass").body[0]
    assert contracts.shape(fn) == "a, b=, *rest, **kw"


def test_two_providers_of_one_role_are_reported(tmp_path):
    _module(tmp_path, "A", 'PROVIDES = {"x.y": "f"}\ndef f(app): pass\n')
    _module(tmp_path, "B", 'PROVIDES = {"x.y": "g"}\ndef g(app): pass\n')
    assert any("x.y 有 2 個模組提供（A、B）" in p for p in _problems(tmp_path))
    many = {"x.y": {"version": 1, "shape": "", "kind": "value", "providers": ["A", "B"], "users": [], "many": True}}
    assert not any("個模組提供" in p for p in _problems(tmp_path, many))  # app.each 問每一個的角色本來就要好幾個


def test_reserved_roles_are_only_for_bundled_modules(tmp_path):
    _module(tmp_path, "aaa", 'PROVIDES = {"main": "f", "os.trash": "f"}\ndef f(app, x=None): pass\n')
    found = _problems(tmp_path)
    assert any("main 是指令集" in p for p in found) and any("os.trash 是指令集" in p for p in found)
    assert not any("指令集" in p for p in _problems(tmp_path, ours={"aaa"}))


def test_an_app_role_that_clashes_with_app_itself_is_reported(tmp_path):
    _module(tmp_path, "A", 'PROVIDES = {"app.log": "f", "app.page": "f", "app.weather": "f"}\ndef f(app, *a): pass\n')
    found = _problems(tmp_path)
    assert any("app.log 叫不到" in p for p in found)
    assert not any("app.page 叫不到" in p or "app.weather 叫不到" in p for p in found)  # app.page 是 app 自己轉過去的


def test_a_changed_shape_must_become_a_new_version(tmp_path):
    _module(tmp_path, "A", 'PROVIDES = {"x.y": "f"}\ndef f(app, a, b): pass\n')
    table = {"x.y": {"version": 1, "shape": "a", "kind": "value", "providers": ["A"], "users": []}}
    assert any("x.y@1 的形狀改了" in p and "x.y@2" in p for p in _problems(tmp_path, table))


def test_an_unregistered_role_and_a_missing_provider_are_reported(tmp_path):
    _module(tmp_path, "A", 'PROVIDES = {"x.y": "f"}\nNEEDS = ("z.z",)\ndef f(app): pass\n')
    table = {"z.z": {"version": 1, "shape": "", "kind": "value", "providers": [], "users": ["A"]}}
    found = _problems(tmp_path, table)
    assert any("新角色 x.y" in p for p in found) and any("z.z 有人用" in p for p in found)


def test_helpers_in_sibling_files_must_agree(tmp_path):
    _module(tmp_path, "A", 'from mac import f\nPROVIDES = {"x.y": "f"}\n',
            mac="def f(app, pid, run=None): pass\n", win="def f(app, pid): pass\n")
    assert any("形狀不一樣" in p for p in _problems(tmp_path))


def test_write_keeps_what_people_wrote_and_drops_what_nobody_uses(tmp_path):
    _module(tmp_path, "A", 'PROVIDES = {"x.y": "f"}\nROLE_NAMES = {"x.y": "某件事"}\ndef f(app, a): pass\n')
    provided, used, names = contracts.survey(tmp_path)
    old = {"x.y": {"kind": "local", "why": "要傳視窗"}, "gone": {"kind": "value", "shape": ""}}
    out = contracts.regenerate(old, provided, used, names)
    assert out == {"x.y": {"version": 1, "shape": "a", "kind": "local", "meaning": "某件事", "providers": ["A"],
                           "users": [], "why": "要傳視窗"}}
    assert contracts.version("x.y@3") == ("x.y", 3)


def test_the_panel_is_told_once_when_call_finds_two_providers(home):
    """D181：app.call 只用第一個；以前靜默，現在在訊息區說用哪一個，同一組只說一次。each 本來就問每一個，不說。"""
    from conftest import FakeView, make_module

    from core.core import Core
    from core.types import DEFAULT_CONFIG

    make_module(home / "modules", "aaa", 'PROVIDES = {"x.y": "f"}\ndef f(app): return 1\n')
    make_module(home / "modules", "bbb", 'PROVIDES = {"x.y": "f"}\ndef f(app): return 2\n')
    view = FakeView()
    core = Core(home, DEFAULT_CONFIG, view)
    assert [v for _, v in core.each("x.y")] == [1, 2] and view.logs == []
    assert core.call("x.y") == 1 and core.call("x.y") == 1
    assert view.logs == ["『aaa』和『bbb』都說自己提供「x.y」：會用『aaa』，其他的不會被用到。要換：在想用的那個模組上按右鍵，選「讓『…』負責「x.y」」。"]
