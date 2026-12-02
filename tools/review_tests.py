"""審查機器人的測試守門（D190）：比一個 PR 前後的測試，抓「為了讓 CI 變綠而動測試」。只用 git 與 ast，不執行任何程式。

    python3 tools/review_tests.py BASE          # 比 BASE...HEAD，列出問題；有就回 1
    python3 tools/review_tests.py BASE --markdown

CI 全綠只代表現有的測試都過；把測試刪掉、跳過、放寬，CI 一樣會綠，問題卻沒有解決。所以這幾種改動一律擋，
確定是對的（例如測的功能整個拿掉了）由 William 在 PR 貼「審查-已確認」標籤放行：

- T1 刪掉測試檔（裡面的測試沒有原封不動搬到別的檔）。
- T2 刪掉測試函式（test_ 開頭）。改名或搬到別的檔不算：同樣的本體在新的那一側還找得到。
- T3 整個 PR 的測試檔（含 conftest.py，改名也算）裡 skip／xfail 的總數變多（pytest.mark.skip、pytest.mark.xfail、pytest.skip(…)、
  pytest.xfail(…)、pytest.importorskip(…)、unittest.skip…、collect_ignore）。skipif 不在這裡算（各作業系統本來就有），交給 Claude 層判斷是不是拿來躲失敗。
- T4 留著的測試函式裡，斷言變少（assert、pytest.raises、pytest.warns、pytest.approx 都算一個）。
- T5 放寬檢查：基準或白名單多了新的一筆（刪一筆換一筆也算）或整個檔刪了（tools/review_allow.json、tools/deps_allow.json、tools/copies.json）、
  覆蓋率基準降低（tools/coverage-baseline.json）、pyproject.toml 的 ruff 少選了規則或多忽略了規則、
  pytest 設定多了少收測試的選項（--deselect、--ignore、-k）、CI 設定（.github/workflows/）少了 run: 步驟
  或多了失敗也當成功（continue-on-error、|| true）。

「測試有沒有真的測到修的東西」（只測假的、預期值改成跟錯的輸出一樣、mock 掉要測的東西）程式判斷不了，交給 Claude 層。"""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("IPLOT_REVIEW_ROOT") or Path(__file__).resolve().parents[1])  # 審查 job 用 base 的這支審 PR
TEST_FILE = re.compile(r"(^|/)(tests?/.*\.py|test_[^/]*\.py|[^/]*_test\.py|conftest\.py)$")
SKIPS = {"skip", "xfail", "importorskip", "SkipTest", "expectedFailure"}  # 名字的最後一段；skipif、skipUnless 不算
ASSERT_CALLS = ("pytest.raises", "pytest.warns", "pytest.approx", "raises", "warns", "approx")
PYTEST_CONFIGS = {"pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"}
RUFF_FILES = {"pyproject.toml", "ruff.toml", ".ruff.toml"}
NARROWING = re.compile(r"--deselect\b|--ignore(-glob)?\b|(^|[\s\"'])-[km]\b|-p\s*no:|--co\b")  # pytest 少收測試的選項
COLLECT_KEYS = re.compile(r"^\s*(testpaths|python_files|python_functions|python_classes|norecursedirs)\s*=.*$", re.M)
SOFTENED = re.compile(r"continue-on-error:\s*true|\|\|\s*true\b|\|\|\s*exit 0\b"  # CI 步驟失敗也當成功、或整步不跑
                      r"|^\s*if:\s*(false|0|\$\{\{\s*false\s*\}\})\s*$", re.M)
HOOKS = {"pytest_collection_modifyitems", "pytest_ignore_collect", "pytest_collect_file", "pytest_deselected"}
SELF = {"tools/review.py", "tools/review_tests.py", "tools/claude_review.py", ".github/workflows/審查.yml"}
COUNTED = {"tools/review_allow.json", "tools/deps_allow.json", "tools/copies.json"}
TITLES = {"T1": "刪掉測試檔", "T2": "刪掉測試函式", "T3": "skip／xfail 變多", "T4": "斷言變少", "T5": "放寬檢查"}


def _git(*args: str) -> str:
    """二進位檔（圖示等）解碼不了的字元換成 �，不讓整個守門崩潰。"""
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def _show(rev: str, path: str) -> str | None:
    """rev 那一側的檔；沒有這個檔回 None。"""
    try:
        return _git("show", f"{rev}:{path}")
    except subprocess.CalledProcessError:
        return None


def _now(path: str) -> str | None:
    try:
        return (ROOT / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def changed(base: str) -> list[tuple[str, str]]:
    """（狀態, 路徑）：A 新增、M 改、D 刪；改名拆成 D 舊 ＋ A 新，T2 再用本體比對認出來。"""
    parts = _git("diff", "--name-status", "--no-renames", "-z", f"{base}...HEAD").split("\0")
    return [(status[:1], path) for status, path in zip(parts[0::2], parts[1::2], strict=False) if status]  # -z：中文路徑不加引號


def tests_in(text: str | None) -> dict[str, ast.FunctionDef]:
    """「類別.函式」→ 函式節點，只拿 test_ 開頭的。讀不了回空的。"""
    try:
        tree = ast.parse(text or "")
    except (SyntaxError, ValueError):
        return {}
    found = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            found[node.name] = node
        elif isinstance(node, ast.ClassDef):
            found |= {f"{node.name}.{n.name}": n for n in node.body
                      if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")}
    return found


def _body_hash(fn: ast.AST) -> str:
    """本體＋parametrize 的案例數：搬檔時順便刪案例，就不算原封不動搬走。"""
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    text = ast.unparse(ast.Module(body=body, type_ignores=[])) + f"\n#cases={cases(fn)}"
    return hashlib.sha256(text.encode()).hexdigest()


def cases(fn: ast.AST) -> int:
    """parametrize 展開後的案例數（只算寫成清單或 tuple 的；算不出來的那一層當 1）。"""
    total = 1
    for d in getattr(fn, "decorator_list", []):
        if isinstance(d, ast.Call) and _last(d.func) == "parametrize" and len(d.args) >= 2 \
                and isinstance(d.args[1], (ast.List, ast.Tuple)):
            total *= len(d.args[1].elts)
    return total


def _last(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def asserts(fn: ast.AST) -> int:
    return sum(1 for node in ast.walk(fn) if isinstance(node, ast.Assert)
               or (isinstance(node, ast.Call) and ast.unparse(node.func) in ASSERT_CALLS))


def skips(text: str | None) -> int:
    """用 ast 數：裝飾器、pytestmark、pytest.skip(…) 這類呼叫、raise SkipTest、collect_ignore。字串和註解不算。"""
    try:
        tree = ast.parse(text or "")
    except (SyntaxError, ValueError):
        return 0
    marks = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            marks += [d.func if isinstance(d, ast.Call) else d for d in node.decorator_list]
        elif isinstance(node, ast.Assign) and any(_last(t) == "pytestmark" for t in node.targets):
            marks += node.value.elts if isinstance(node.value, (ast.List, ast.Tuple)) else [node.value]
    seen = {id(m) for m in marks}
    calls = [n.func for n in ast.walk(tree) if isinstance(n, ast.Call) and id(n.func) not in seen]
    count = sum(1 for m in marks + calls if _last(m.func if isinstance(m, ast.Call) else m) in SKIPS)
    count += sum(1 for n in ast.walk(tree) if isinstance(n, ast.Call) and _last(n.func) in ("skipif", "skipIf", "skipUnless")
                 and n.args and isinstance(n.args[0], ast.Constant))  # skipif(True)、skipif("1") 等於無條件跳過
    count += sum(1 for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in HOOKS)
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AugAssign)) and any(
                _last(t).startswith("collect_ignore") for t in getattr(node, "targets", [getattr(node, "target", None)])):
            count += len(node.value.elts) if isinstance(node.value, (ast.List, ast.Tuple)) else 1
    return count


def _weaker(path: str, before: dict, after: dict) -> list[tuple[str, str, str]]:
    """T4：留著的測試，斷言或 parametrize 的案例變少。"""
    out = []
    for name, fn in before.items():
        if name in after and asserts(after[name]) < asserts(fn):
            out.append(("T4", path, f"{name}: 斷言從 {asserts(fn)} 個變成 {asserts(after[name])} 個"))
        if name in after and cases(after[name]) < cases(fn):
            out.append(("T4", path, f"{name}: parametrize 案例從 {cases(fn)} 個變成 {cases(after[name])} 個"))
    return out


def _more_skips(counts: dict[str, tuple[int, int]]) -> list[tuple[str, str, str]]:
    """T3 比整個 PR 的總數：測試檔改名（git 看成刪＋加）再加 skip 也算；一邊少一邊多、總數沒變的不算。"""
    if sum(b for _, b in counts.values()) <= sum(a for a, _ in counts.values()):
        return []
    return [("T3", path, f"skip／xfail 從 {a} 個變成 {b} 個") for path, (a, b) in counts.items() if b > a]


def _entries(text: str | None) -> set[str]:
    """白名單的每一筆，拿掉 why／until 之後的樣子；抄本表的一組拆成一個一個位置（往組裡多塞一個也看得到）。"""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return set()
    rows = data if isinstance(data, list) else [{"key": k, "value": v} for k, v in data.items()] if isinstance(data, dict) else []
    out = set()
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("places"), list):
            out |= {f"places:{p}" for p in row["places"]}
        elif isinstance(row, dict):
            out.add(json.dumps({k: v for k, v in row.items() if k not in ("why", "until")}, ensure_ascii=False, sort_keys=True))
        else:
            out.add(json.dumps(row, ensure_ascii=False, sort_keys=True))
    return out


def _coverage(text: str | None) -> dict[str, float]:
    """覆蓋率基準的每一個數字欄位（整個檔是一個數字就叫 percent）。"""
    try:
        data = json.loads(text or "")
    except ValueError:
        return {}
    if isinstance(data, (int, float)) and not isinstance(data, bool):
        return {"percent": float(data)}
    if isinstance(data, dict):
        return {k: float(v) for k, v in data.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return {}


def _ruff(text: str | None) -> tuple[set[str], set[str]]:
    """ruff 設定的（select／extend-select 的規則, 所有被忽略或排除的東西）。陣列可以跨行，inline table、dotted key 也認。
    不用 tomllib：CI 還跑 Python 3.10。"""
    selected, ignored = set(), set()
    for key, body in re.findall(r'("[^"]+"|[\w.-]+)\s*=\s*\[([^\]]*)\]', text or ""):
        name = key.rsplit(".", 1)[-1]
        if name in ("select", "extend-select"):
            selected |= set(re.findall(r'"([A-Z]+\d*)"', body))
        elif name in ("exclude", "extend-exclude"):
            ignored |= {f"{name}:{x}" for x in re.findall(r'"([^"]+)"', body)}
        elif "ignore" in name or name == "unfixable" or key.startswith('"'):
            ignored |= {f"{key}:{c}" for c in re.findall(r'"([A-Z]+\d*)"', body)}
    return selected, ignored


def _runs(text: str | None) -> int:
    return len(re.findall(r"^\s*-?\s*run:", text or "", re.M))


def _count(pattern: re.Pattern, text: str | None) -> int:
    return len(pattern.findall(text or ""))


def _loosened(path: str, old: str | None, new: str | None) -> list[tuple[str, str, str]]:
    """T5：這個檔的改動有沒有放寬檢查。"""
    out = []
    if path in COUNTED | {"tools/coverage-baseline.json"} and old is not None and new is None:
        return [("T5", path, "整個檔刪了")]
    added = sorted(_entries(new) - _entries(old)) if path in COUNTED else []
    if added:
        out.append(("T5", path, f"多了 {len(added)} 筆：" + "；".join(a[:120] for a in added[:3])))
    if path == "tools/coverage-baseline.json":
        a, b = _coverage(old), _coverage(new)
        out += [("T5", path, f"覆蓋率基準 {k} 從 {a[k]} 降到 {b[k]}") for k in sorted(a) if k in b and b[k] < a[k]]
        out += [("T5", path, f"覆蓋率基準 {k} 拿掉了") for k in sorted(a) if k not in b and new is not None]
    if path in RUFF_FILES and path != "pyproject.toml" and old is None and new is not None:
        out.append(("T5", path, "新增 ruff 設定檔（會蓋過 pyproject.toml 的設定）"))
    if path in RUFF_FILES:
        (sel_a, ign_a), (sel_b, ign_b) = _ruff(old), _ruff(new)
        out += [("T5", path, "ruff 少選了 " + "、".join(sorted(sel_a - sel_b)))] if sel_a - sel_b else []
        out += [("T5", path, "ruff 多忽略了 " + "、".join(sorted(ign_b - ign_a)))] if ign_b - ign_a else []
    if path in SELF and old is not None and old != new:
        out.append(("T5", path, "改到審查機器人自己：PR 可以藉這個放寬審查，要 William 看過"))
    workflow = path.startswith(".github/workflows/")
    if workflow and _runs(new) < _runs(old):
        out.append(("T5", path, f"run: 步驟從 {_runs(old)} 個變成 {_runs(new)} 個"))
    if workflow and _count(SOFTENED, new) > _count(SOFTENED, old):
        out.append(("T5", path, "步驟失敗也當成功或不跑（continue-on-error、|| true、if: false）變多"))
    if path in PYTEST_CONFIGS and _count(NARROWING, new) > _count(NARROWING, old):
        out.append(("T5", path, "pytest 少收測試的選項（--deselect、--ignore、-k…）變多"))
    if path in PYTEST_CONFIGS and set(COLLECT_KEYS.findall(old or "")) != set(COLLECT_KEYS.findall(new or "")):
        out.append(("T5", path, "pytest 收哪些測試的設定（testpaths、python_files、norecursedirs…）改了"))
    return out


def _watched(path: str) -> bool:
    return (path in SELF or path in COUNTED or path in PYTEST_CONFIGS or path in RUFF_FILES or path == "tools/coverage-baseline.json"
            or path.startswith(".github/workflows/"))


def findings(base: str) -> list[tuple[str, str, str]]:
    base = _git("merge-base", base, "HEAD").strip()  # changed 用 base...HEAD（從分岔點比），舊的那一側也要從分岔點拿
    files = changed(base)
    found = []
    before_tests, after_tests, deleted, skip_counts = {}, {}, set(), {}
    for status, path in files:
        if not TEST_FILE.search(path):
            continue
        old = _show(base, path) if status in ("M", "D") else None
        new = _now(path) if status in ("M", "A") else None
        before_tests[path], after_tests[path] = tests_in(old), tests_in(new)
        if status == "D":
            deleted.add(path)
            skip_counts[path] = (skips(old), 0)
            continue
        skip_counts[path] = (skips(old), skips(new))
        found += _weaker(path, before_tests[path], after_tests[path])
    found += _more_skips(skip_counts)
    still = {_body_hash(fn) for tests in after_tests.values() for fn in tests.values()}
    for path, tests in before_tests.items():
        gone = [name for name, fn in tests.items() if name not in after_tests.get(path, {}) and _body_hash(fn) not in still]
        if path in deleted and gone:
            found.append(("T1", path, f"整個檔刪了（{len(gone)} 個測試沒有搬到別處）"))
        elif path not in deleted:
            found += [("T2", path, name) for name in gone]
    found += [f for _status, path in files if _watched(path) for f in _loosened(path, _show(base, path), _now(path))]
    return sorted(set(found))


def markdown(found: list[tuple[str, str, str]]) -> str:
    lines = ["## 審查機器人：測試守門", ""]
    if not found:
        return "\n".join(lines + ["沒有刪測試、跳過測試、斷言變少或放寬檢查。"]) + "\n"
    lines += [f"**有 {len(found)} 個改動會讓 CI 比較容易綠、卻不代表問題解決了，先不合併。** "
              "確定是對的（例如測的功能整個拿掉了），由 William 貼「審查-已確認」標籤放行。", "",
              "| 規則 | 檔案 | 哪裡 |", "|---|---|---|"]
    lines += [f"| {r} {TITLES[r]} | `{f}` | {w.replace('|', '¦')} |" for r, f, w in found]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    base = next((a for a in argv if not a.startswith("--")), None)
    if base is None:
        print("用法：python3 tools/review_tests.py BASE [--markdown]")
        return 2
    found = findings(base)
    if "--markdown" in argv:
        print(markdown(found), end="")
    else:
        for r, f, w in found:
            print(f"{r} {TITLES[r]} {f}: {w}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 的主控台預設不是 UTF-8，印中文會崩
    sys.exit(main(sys.argv[1:]))
