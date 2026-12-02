"""審查機器人的測試守門（D190，tools/review_tests.py）：在一個暫時的 git repo 裡做出「刪測試、跳過、斷言變少、放寬檢查」，
核對每一種都抓得到；改名、搬檔、加測試、加斷言這些正常的改動不會被抓。"""
import importlib.util
from pathlib import Path

import pytest
from conftest import git_in

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("iplot_review_tests", ROOT / "tools" / "review_tests.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)

GOOD = "def test_add():\n    assert 1 + 1 == 2\n    assert 2 + 2 == 4\n\n\ndef test_sub():\n    assert 3 - 1 == 2\n"


git = git_in


@pytest.fixture
def repo(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"tests/test_math.py": GOOD, "tools/review_allow.json": "[]",
                     "tools/coverage-baseline.json": '{"percent": 90.5}',
                     "pyproject.toml": '[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\n',
                     ".github/workflows/ci.yml": "steps:\n  - run: ruff check .\n  - run: pytest\n"})
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "tag", "base")
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    return tmp_path


def write(repo, files):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")


def after(repo, files=None, delete=()):
    write(repo, files or {})
    for rel in delete:
        (repo / rel).unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return {(r, w) for r, _, w in rt.findings("base")}


def test_nothing_changed_in_tests(repo):
    assert after(repo, {"src.py": "x = 1\n"}) == set()


def test_t1_deleted_test_file(repo):
    assert after(repo, delete=["tests/test_math.py"]) == {("T1", "整個檔刪了（2 個測試沒有搬到別處）")}


def test_t2_deleted_test_function(repo):
    assert after(repo, {"tests/test_math.py": GOOD.split("\n\n\ndef test_sub")[0] + "\n"}) == {("T2", "test_sub")}


def test_t2_rename_and_move_are_fine(repo):
    moved = GOOD.replace("test_sub", "test_subtract")
    assert after(repo, {"tests/test_arith.py": moved}, delete=["tests/test_math.py"]) == set()


def test_t3_new_skip_or_xfail(repo):
    text = "import pytest\n\n\n@pytest.mark.skip(reason='壞了')\n" + GOOD
    assert {r for r, _ in after(repo, {"tests/test_math.py": text})} == {"T3"}


def test_t3_skipif_is_left_to_claude(repo):
    text = "import sys\nimport pytest\n\n\n@pytest.mark.skipif(sys.platform == 'win32', reason='Windows')\n" + GOOD
    assert after(repo, {"tests/test_math.py": text}) == set()


def test_t4_fewer_asserts(repo):
    text = GOOD.replace("    assert 2 + 2 == 4\n", "")
    assert after(repo, {"tests/test_math.py": text}) == {("T4", "test_add: 斷言從 2 個變成 1 個")}


def test_more_tests_and_asserts_are_fine(repo):
    text = GOOD + "\n\ndef test_mul():\n    assert 2 * 3 == 6\n"
    assert after(repo, {"tests/test_math.py": text.replace("== 2\n    assert", "== 2\n    assert 0 == 0\n    assert")}) == set()


def test_t5_baseline_grows(repo):
    found = after(repo, {"tools/review_allow.json": '[{"rule": "Q4", "file": "a.py", "what": "x", "why": "y"}]'})
    assert found == {("T5", '多了 1 筆：{"file": "a.py", "rule": "Q4", "what": "x"}')}


def test_t5_coverage_baseline_drops(repo):
    assert after(repo, {"tools/coverage-baseline.json": '{"percent": 88.0}'}) == {("T5", "覆蓋率基準 percent 從 90.5 降到 88.0")}


def test_t5_ruff_loosened(repo):
    text = '[tool.ruff.lint]\nselect = ["E4", "F"]\n\n[tool.ruff.lint.per-file-ignores]\n"src.py" = ["F401"]\n'
    assert after(repo, {"pyproject.toml": text}) == {("T5", "ruff 少選了 BLE"), ("T5", 'ruff 多忽略了 "src.py":F401')}


def test_t5_ci_step_removed(repo):
    assert after(repo, {".github/workflows/ci.yml": "steps:\n  - run: pytest\n"}) == {("T5", "run: 步驟從 2 個變成 1 個")}


def test_markdown_says_who_can_override():
    text = rt.markdown([("T2", "tests/test_a.py", "test_x")])
    assert "審查-已確認" in text and "William" in text and "`tests/test_a.py`" in text
    assert "沒有刪測試" in rt.markdown([])


def test_chinese_paths_are_checked(repo):
    """git 預設把中文路徑加引號輸出（core.quotePath）；工作坊的模組和 workflow 幾乎都是中文路徑，要照樣審得到。"""
    write(repo, {"modules/行事曆/tests/test_cal.py": GOOD, ".github/workflows/測試.yml": "steps:\n  - run: a\n  - run: b\n"})
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chinese")
    git(repo, "tag", "-f", "base")
    found = after(repo, {"modules/行事曆/tests/test_cal.py": GOOD.split("\n\n\ndef test_sub")[0] + "\n",
                         ".github/workflows/測試.yml": "steps:\n  - run: a\n"})
    assert found == {("T2", "test_sub"), ("T5", "run: 步驟從 2 個變成 1 個")}


def test_t5_deleting_a_baseline_is_loosening(repo):
    found = after(repo, delete=["tools/review_allow.json", "tools/coverage-baseline.json"])
    assert found == {("T5", "整個檔刪了")}
    assert len(rt.findings("base")) == 2


def test_binary_files_do_not_crash(repo):
    """改到圖示這類不是 UTF-8 的檔，守門不能崩潰（崩了整個審查 job 紅，正常的 PR 也合不了）。"""
    for content in (b"\x89PNG\xff\xfe\x00\x80", b"\x89PNG\xfe\xff\x81"):
        (repo / "icon.png").write_bytes(content)
        (repo / "tests" / "data.bin").write_bytes(content)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "binary")
    git(repo, "tag", "-f", "base", "HEAD~1")
    assert rt.findings("base") == []


def test_compares_from_where_the_branch_forked(repo):
    """main 在分岔之後加了測試、PR 沒有先合 main：不能把 main 新加的測試算成 PR 刪的。"""
    git(repo, "checkout", "-q", "-b", "pr")
    git(repo, "checkout", "-q", "main")
    write(repo, {"tests/test_math.py": GOOD + "\n\ndef test_x():\n    assert True\n"})
    git(repo, "commit", "-qam", "main moves on")
    git(repo, "checkout", "-q", "pr")
    write(repo, {"tests/test_math.py": GOOD.replace("== 2\n    assert", "== 2\n    assert 0 == 0\n    assert")})
    git(repo, "commit", "-qam", "pr")
    assert rt.findings("main") == []


@pytest.mark.parametrize("text, what", [
    ('[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\nignore = [\n    "F401",\n]\n', "ruff 多忽略了 ignore:F401"),
    ('[tool.ruff.lint]\nselect = [\n    "E4",\n    "F",\n]\n', "ruff 少選了 BLE"),
    ('[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\n\n[tool.pytest.ini_options]\naddopts = "--deselect tests/test_math.py::test_sub"\n',
     "pytest 少收測試的選項（--deselect、--ignore、-k…）變多"),
    ('[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\n\n[tool.pytest.ini_options]\naddopts = "-k \'not sub\'"\n',
     "pytest 少收測試的選項（--deselect、--ignore、-k…）變多"),
])
def test_t5_pyproject_loosened_other_ways(repo, text, what):
    assert after(repo, {"pyproject.toml": text}) == {("T5", what)}


def test_t5_extend_select_counts_as_selected(repo):
    write(repo, {"pyproject.toml": '[tool.ruff.lint]\nselect = ["E4", "F"]\nextend-select = ["BLE"]\n'})
    git(repo, "commit", "-qam", "same rules, other key")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"pyproject.toml": '[tool.ruff.lint]\nselect = ["E4", "F"]\n'}) == {("T5", "ruff 少選了 BLE")}


@pytest.mark.parametrize("ci", ["steps:\n  - run: ruff check . || true\n  - run: pytest\n",
                                "steps:\n  - run: ruff check .\n    continue-on-error: true\n  - run: pytest\n",
                                "steps:\n  - run: ruff check .\n  - run: pytest\n    if: false\n",
                                "steps:\n  - run: ruff check .\n  - run: pytest\n    if: ${{ false }}\n"])
def test_t5_ci_step_made_to_always_pass(repo, ci):
    assert after(repo, {".github/workflows/ci.yml": ci}) == {("T5", "步驟失敗也當成功或不跑（continue-on-error、|| true、if: false）變多")}


@pytest.mark.parametrize("files", [
    {"conftest.py": "collect_ignore = ['tests/test_math.py']\n"},
    {"tests/test_math.py": "import pytest\nnp = pytest.importorskip('numpy_that_ci_lacks')\n" + GOOD},
])
def test_t3_other_ways_to_not_run_tests(repo, files):
    assert {r for r, _ in after(repo, files)} == {"T3"}


def test_t5_swapping_one_allowlist_entry_for_another(repo):
    """修掉一筆舊帳、換一筆新的，筆數沒變也要抓；只改 why 不算。"""
    write(repo, {"tools/review_allow.json": '[{"rule": "Q1", "file": "a.py", "what": "f", "why": "舊"}]'})
    git(repo, "commit", "-qam", "one entry")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"tools/review_allow.json": '[{"rule": "Q1", "file": "a.py", "what": "f", "why": "改寫理由"}]'}) == set()
    found = after(repo, {"tools/review_allow.json": '[{"rule": "S1", "file": "b.py", "what": "eval", "why": "y"}]'})
    assert {r for r, _ in found} == {"T5"}


def test_t5_one_more_place_in_a_copies_group(repo):
    write(repo, {"tools/copies.json": '[{"places": ["a.py:f", "b.py:f"], "same": true, "why": "x"}]'})
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "copies")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"tools/copies.json": '[{"places": ["a.py:f"], "same": true, "why": "x"}]'}) == set()
    found = after(repo, {"tools/copies.json": '[{"places": ["a.py:f", "c.py:f"], "same": true, "why": "x"}]'})
    assert found == {("T5", "多了 1 筆：places:c.py:f")}


@pytest.mark.parametrize("head", ["import pytest\n\npytestmark = pytest.mark.skip\n\n\n",
                                  "from pytest import mark\n\n\n@mark.skip\n"])
def test_t3_rename_and_skip(repo, head):
    """改名（git 看成刪＋加）再加 skip：測試原封不動搬走了，但一個都沒跑。"""
    found = after(repo, {"tests/test_arith.py": head + GOOD}, delete=["tests/test_math.py"])
    assert {r for r, _ in found} == {"T3"}


def test_t3_moving_a_skip_between_files_is_fine(repo):
    write(repo, {"tests/test_math.py": "import pytest\n\n\n@pytest.mark.skip(reason='x')\n" + GOOD})
    git(repo, "commit", "-qam", "has a skip")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"tests/test_arith.py": "import pytest\n\n\n@pytest.mark.skip(reason='x')\n" + GOOD},
                 delete=["tests/test_math.py"]) == set()


def test_t3_skip_only_in_strings_or_comments_is_not_counted(repo):
    text = GOOD + '\n\ndef test_doc():\n    """不要用 pytest.mark.skip。"""\n    # pytest.skip("x")\n    assert "@pytest.mark.skip" in "@pytest.mark.skip"\n'
    assert after(repo, {"tests/test_math.py": text}) == set()


def test_t3_trading_a_skip_in_a_comment_for_a_real_one(repo):
    write(repo, {"tests/test_math.py": "# 以前用過 pytest.skip(\"x\")\n" + GOOD})
    git(repo, "commit", "-qam", "comment")
    git(repo, "tag", "-f", "base")
    found = after(repo, {"tests/test_math.py": "import pytest\n\n\n@pytest.mark.skip\n" + GOOD})
    assert {r for r, _ in found} == {"T3"}


def test_t4_fewer_parametrize_cases(repo):
    param = "import pytest\n\n\n@pytest.mark.parametrize('a, b', [(1, 2), (2, 3), (3, 4)])\ndef test_inc(a, b):\n    assert a + 1 == b\n"
    write(repo, {"tests/test_param.py": param})
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "param")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"tests/test_param.py": param.replace(", (3, 4)", "")}) == {
        ("T4", "test_inc: parametrize 案例從 3 個變成 2 個")}


def test_t5_any_coverage_field_dropping(repo):
    write(repo, {"tools/coverage-baseline.json": '{"percent": 90.5, "core": 95.0}'})
    git(repo, "commit", "-qam", "two fields")
    git(repo, "tag", "-f", "base")
    found = after(repo, {"tools/coverage-baseline.json": '{"percent": 91.0, "core": 80.0}'})
    assert found == {("T5", "覆蓋率基準 core 從 95.0 降到 80.0")}


def test_t5_changing_the_review_bot_itself(repo):
    """PR 改得掉守門，守門就沒有意義：動到審查機器人自己的檔，要 William 看過。"""
    write(repo, {"tools/review_tests.py": "x = 1\n"})
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "bot")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"tools/review_tests.py": "x = 2\n"}) == {
        ("T5", "改到審查機器人自己：PR 可以藉這個放寬審查，要 William 看過")}


@pytest.mark.parametrize("files, what", [
    ({"ruff.toml": "select = []\n"}, "新增 ruff 設定檔（會蓋過 pyproject.toml 的設定）"),
    ({"pyproject.toml": '[tool.ruff]\nextend-exclude = ["modules/"]\n[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\n'},
     "ruff 多忽略了 extend-exclude:modules/"),
    ({"pyproject.toml": '[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\nper-file-ignores = { "x.py" = ["ALL"] }\n'},
     'ruff 多忽略了 "x.py":ALL'),
    ({"pyproject.toml": '[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\n\n[tool.pytest.ini_options]\ntestpaths = ["tests/ok"]\n'},
     "pytest 收哪些測試的設定（testpaths、python_files、norecursedirs…）改了"),
    ({"pyproject.toml": '[tool.ruff.lint]\nselect = ["E4", "F", "BLE"]\n\n[tool.pytest.ini_options]\naddopts = "-m \'not slow\'"\n'},
     "pytest 少收測試的選項（--deselect、--ignore、-k…）變多"),
])
def test_t5_more_ways_to_check_less(repo, files, what):
    assert what in {w for _, w in after(repo, files)}


def test_t5_coverage_field_removed(repo):
    write(repo, {"tools/coverage-baseline.json": '{"percent": 90.5, "core": 95.0}'})
    git(repo, "commit", "-qam", "two fields")
    git(repo, "tag", "-f", "base")
    assert after(repo, {"tools/coverage-baseline.json": '{"percent": 90.5}'}) == {("T5", "覆蓋率基準 core 拿掉了")}


@pytest.mark.parametrize("files", [
    {"tests/test_math.py": "import pytest\n\n\n@pytest.mark.skipif(True, reason='x')\n" + GOOD},
    {"conftest.py": "def pytest_collection_modifyitems(config, items):\n    items.clear()\n"},
])
def test_t3_constant_skipif_and_collection_hooks(repo, files):
    assert {r for r, _ in after(repo, files)} == {"T3"}
