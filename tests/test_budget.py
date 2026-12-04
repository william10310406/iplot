"""行數預算（規格「全域限制」、D68）：核心邏輯與 main.py、ui/ 各檔的上限在 tools/limits.json，只降不升，破例在 tools/exceptions.json（D160；核心的歷史：2026-10-07 由 500 調到 505，D83；2026-11-14 體驗打磨 2-10 調到 510；2026-11-15 導覽列 516 → 530，D152；2026-11-16 面板上的改名與移到垃圾桶 → 595，D155；隨附模組跟著更新 → 700，D156；2026-11-23 依角色找模組 → 699，從此只降不升，D159）。

有效行（Python）＝非空白、非純註解、非 docstring 所在的行。
有效行（HTML／CSS／JS）＝非空白、非整行註解（//、/* … */、<!-- … -->）的行。"""

import ast
import io
import json
import re
import subprocess
import tokenize
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "modules" / "核心"  # 1.0 起核心是一個模組（D167）
CORE = KERNEL / "core"
CORE_KEY = "modules/核心/core"  # limits.json 裡核心邏輯總和的那一項
SKIP = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
        tokenize.ENCODING, tokenize.ENDMARKER}
# 上限在 tools/limits.json，破例在 tools/exceptions.json（D160）：歷史記在 git 與 docs/03，不再記在這裡的註解
LIMITS = {k: v for k, v in json.loads((ROOT / "tools" / "limits.json").read_text(encoding="utf-8")).items() if k != "說明"}
EXCEPTIONS = json.loads((ROOT / "tools" / "exceptions.json").read_text(encoding="utf-8"))
UI_BUDGETS = {k: v for k, v in LIMITS.items() if k.startswith("modules/核心/ui/")}
BLOCKS = (("/*", "*/"), ("<!--", "-->"))


def effective_lines(path: Path) -> int:
    src = path.read_text(encoding="utf-8")
    doc = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                doc.update(range(first.lineno, first.end_lineno + 1))
    lines = set()
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type not in SKIP:
            lines.update(range(tok.start[0], tok.end[0] + 1))
    return len(lines - doc)


def web_lines(path: Path) -> int:
    """HTML／CSS／JS 的有效行。註解後面同一行還有程式碼就算一行。"""
    count, closer = 0, None  # closer：還在多行註解裡的時候，等的是哪一種結尾
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if closer:
            if closer in line:
                line, closer = line.split(closer, 1)[1].strip(), None
                count += bool(line)
            continue
        if not line or line.startswith("//"):
            continue
        opener, end = next((b for b in BLOCKS if line.startswith(b[0])), (None, None))
        if opener is None:
            count += 1
        elif end not in line[len(opener):]:
            closer = end
        elif line.split(end, 1)[1].strip():
            count += 1
    return count


def core_logic() -> dict[str, int]:
    """核心邏輯：core/ 的每個 .py，扣掉只放文字的 text.py。"""
    return {p.name: effective_lines(p) for p in sorted(CORE.glob("*.py")) if p.name != "text.py"}


def test_effective_lines_definition(tmp_path):
    f = tmp_path / "x.py"
    f.write_text('"""doc\n\nmore"""\n\n# comment\nx = 1  # trailing\ny = (\n    2,\n)\n', encoding="utf-8")
    assert effective_lines(f) == 4


def test_web_lines_definition(tmp_path):
    f = tmp_path / "x.css"
    f.write_text("/* 一行註解 */\n\n* { margin: 0 }\n/* 多行\n * 第二行\n 沒有星號的第三行\n */\n"
                 "a { b: c }  /* 行尾註解 */\n/* 前面有註解 */ d { e: f }\n// js 的註解\n"
                 "<!-- html 註解 -->\n<!-- 多行\n結束 --> <p>\n", encoding="utf-8")
    assert web_lines(f) == 4  # * { }、a { }、d { }、<p>


CORE_LIMIT = LIMITS[CORE_KEY]


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in text.split("."))


def current_version() -> tuple[int, ...]:
    found = re.search(r'__version__ = "([\d.]+)"', (CORE / "__init__.py").read_text(encoding="utf-8"))
    return _version(found.group(1))


def measured() -> dict[str, int]:
    """limits.json 每一項現在量到的行數；列了的檔不見了就是 None（測試會紅，不 skip）。"""
    out = {CORE_KEY: sum(core_logic().values())}
    for name in LIMITS:
        if name != CORE_KEY:
            path = ROOT / name
            out[name] = (None if not path.exists()
                         else effective_lines(path) if path.suffix == ".py" else web_lines(path))
    return out


def test_core_logic_within_limit():
    logic = core_logic()
    total = sum(logic.values())
    assert total <= CORE_LIMIT, f"核心邏輯 {total} 行 > {CORE_LIMIT}：{logic}"


@pytest.mark.parametrize("name", [k for k in LIMITS if k != CORE_KEY])
def test_file_within_limit(name):
    """列在 limits.json 的檔不見了也算紅：改名、搬家要一起改上限表，上限才不會靜靜失效。"""
    n = measured()[name]
    assert n is not None, f"{name} 不見了：搬家或改名要一起改 tools/limits.json"
    assert n <= LIMITS[name], f"{name} {n} 行 > {LIMITS[name]}（tools/limits.json）"


def test_limits_leave_no_slack():
    """量到的比上限低 20 行以上，就該把上限降下來（只提醒，不擋）。"""
    for name, n in measured().items():
        if n is not None and LIMITS[name] - n >= 20:
            warnings.warn(f"{name} 量到 {n}，上限 {LIMITS[name]}：可以把 tools/limits.json 降下來", stacklevel=1)


def _git(*args: str) -> str | None:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return done.stdout if done.returncode == 0 else None


def tagged_limits() -> tuple[str, dict[str, int]] | None:
    """最新一個 vX.Y.Z tag 的上限：有 tools/limits.json 就讀它；更早的版本從 tests/test_budget.py 的 CORE_LIMIT、UI_BUDGETS 讀。
    不是 git 的工作目錄、沒有 tag（淺 clone）就回 None。"""
    tags = [t for t in (_git("tag", "--list", "v*") or "").split() if re.fullmatch(r"v\d+\.\d+\.\d+", t)]
    if not tags:
        return None
    last = max(tags, key=lambda t: _version(t[1:]))
    if (data := _git("show", f"{last}:tools/limits.json")) is not None:
        return last, {k: v for k, v in json.loads(data).items() if k != "說明"}
    old = _git("show", f"{last}:tests/test_budget.py") or ""
    limits = {}
    if found := re.search(r"^CORE_LIMIT = (\d+)", old, re.M):
        limits["core"] = int(found.group(1))
    if found := re.search(r"^UI_BUDGETS = (\{.*?\})", old, re.M | re.S):
        limits.update(ast.literal_eval(found.group(1)))
    return last, limits


def test_limits_never_go_up():
    """D159、D160：上限只降不升。比最新的 tag 高，就要有一筆沒到期的例外，raises 寫著這個數字。"""
    tagged = tagged_limits()
    if tagged is None:
        pytest.skip("沒有 tag 可以比（淺 clone、或不是 git 的工作目錄）")
    tag, before = tagged
    raised = {}
    for e in EXCEPTIONS:
        for name, n in e.get("raises", {}).items():
            raised[name] = max(raised.get(name, 0), n)
    up = [f"{name}：{tag} 是 {before[name]}，現在 {n}" for name, n in LIMITS.items()
          if name in before and n > before[name] and raised.get(name, 0) < n]
    assert up == [], "上限只降不升；真的要升，在 tools/exceptions.json 加一筆例外（D 編號、為什麼、要換成什麼、remove_by、raises）：" + "；".join(up)


def test_exceptions_are_complete_and_not_expired():
    """每一筆例外都寫齊；版本號到了 remove_by 還沒回收就紅：要嘛回收，要嘛改 remove_by 明著延期（D160）。"""
    now = current_version()
    for e in EXCEPTIONS:
        assert all(e.get(k) for k in ("id", "where", "why", "replace_with", "remove_by")), e
        assert set(e.get("raises", {})) <= set(LIMITS), e
        if e["remove_by"] != "不回收":
            assert now < _version(e["remove_by"]), f"例外 {e['id']} 說 {e['remove_by']} 前回收，現在是 {'.'.join(map(str, now))}"


# 核心的任何一個檔都不能把模組的名字當成字串（D159）。0.8 的三個過渡常數都拿掉了：SYSTEM_MODULE（D164）、
# REPORT_MODULE（D162）、BUNDLED（D169，隨附的名單改從雜湊表的鍵讀）。
# 只比「整個字串就是名字」與「modules/名字」：訊息裡的一般用字（「重新啟動 iPLoT」、「從工作坊裝來的」）不是在找模組
TRANSITIONAL: set[str] = set()


def test_core_names_no_module_except_the_transitional_constants():
    names = {p.name for p in (ROOT / "modules").iterdir() if p.is_dir()}
    found = []
    for path in sorted(CORE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # docstring 是說明，不算
        if path.name == "text.py":
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in TRANSITIONAL for t in node.targets):
                    allowed |= {id(n) for n in ast.walk(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in allowed:
                found += [f"{path.name}:{node.lineno} {n}" for n in names if node.value == n or f"modules/{n}" in node.value]
    assert found == []


def test_panel_is_not_in_core():
    """面板在 ui/：core/ 裡沒有 ui.py，核心邏輯才是「一個下午讀得完」的那一塊。iPLoT 資料夾裡沒有 core/、ui/（D167：只有發佈的包帶種子）。"""
    assert not (CORE / "ui.py").exists() and (KERNEL / "ui" / "tk.py").exists()
    assert not (ROOT / "core").exists() and not (ROOT / "ui").exists()


# 規則 12（D174）：核心模組裡不准寫角色名，角色的意思由模組之間約定。只有兩個是指令集本身：
# "main"（開機後把主執行緒交給誰）與 "app."（app 上沒有的名字交給提供 app.<名字> 的模組，D159）。
# 其他還沒拿掉的，登記在 tools/exceptions.json 的 roles，到了 remove_by 就紅。
KERNEL_ROLES = {"main", "app."}


def known_roles() -> set[str]:
    """每個模組的 PROVIDES、ROLE_NAMES 的鍵，與 NEEDS 裡有點的那幾個（點以前是角色的分類，例如 os.）。"""
    roles = set()
    for f in sorted((ROOT / "modules").rglob("iplot.py")):
        if ".history" in f.parts:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8-sig"))
        except (SyntaxError, ValueError):
            continue
        for node in tree.body:
            if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
                continue
            name, value = node.targets[0].id, node.value
            if name in ("PROVIDES", "ROLE_NAMES") and isinstance(value, ast.Dict):
                roles |= {k.value for k in value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            elif name == "NEEDS" and isinstance(value, (ast.Tuple, ast.List)):
                roles |= {e.value for e in value.elts if isinstance(e, ast.Constant) and "." in str(e.value)}
    return roles


def kernel_role_names() -> dict[str, list[str]]:
    """核心模組（core/、ui/）的字串常數裡，是角色名、或是角色分類（「os.」這種，後面接名字）的：{字串: [檔:行, …]}。
    docstring、字典的鍵、下標（job["home"]）不算：那是資料的欄位名，不是在找模組。"""
    roles = known_roles()
    spaces = {r.split(".")[0] + "." for r in roles if "." in r}
    found: dict[str, list[str]] = {}
    for path in sorted(KERNEL.glob("*/*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
        skip |= {id(k) for n in ast.walk(tree) if isinstance(n, ast.Dict) for k in n.keys if k is not None}
        skip |= {id(n.slice) for n in ast.walk(tree) if isinstance(n, ast.Subscript)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                v = node.value
                if v in roles or v in spaces:
                    found.setdefault(v, []).append(f"{path.parent.name}/{path.name}:{node.lineno}")
    return found


def test_the_role_scan_sees_the_known_roles():
    """掃描本身沒壞：隨附模組宣告的角色都認得出來。"""
    assert {"main", "menu.module", "os.open", "app.page", "page.top"} <= known_roles()


def test_kernel_has_no_role_names_except_registered():
    """D174：核心模組裡只准 main 與 app.；其他的要在 tools/exceptions.json 登記（roles、remove_by），拿掉了就從登記刪掉。"""
    registered = {r for e in EXCEPTIONS for r in e.get("roles", ())}
    found = kernel_role_names()
    extra = {r: w for r, w in found.items() if r not in KERNEL_ROLES | registered}
    assert extra == {}, f"核心模組裡不准寫角色名（規則 12）：{extra}。功能放進模組；真的要，在 tools/exceptions.json 登記"
    stale = registered - set(found)
    assert stale == set(), f"這些角色名核心已經不用了，從 tools/exceptions.json 的 roles 拿掉：{sorted(stale)}"


def _neuron_users(src: str, name: str) -> set:
    """一個核心檔裡用到 neuron 規則的函式：先找出指到 neuron 的名字（import、as 別名、from .neuron import x、
    模組頂層 `x = neuron` 這種再取一個名字），再看哪些函式（含巢狀類別的方法）用到它們。"""
    tree = ast.parse(src)
    modules, functions = set(), set()  # 指到 neuron 這個模組的名字；從 neuron 拿出來的函式名字
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "neuron":
            functions |= {a.asname or a.name for a in node.names}
        elif isinstance(node, (ast.ImportFrom, ast.Import)):
            modules |= {a.asname or a.name.split(".")[0] for a in node.names if a.name.split(".")[-1] == "neuron"}
    for node in tree.body:  # 模組頂層再取的別名：_rules = neuron、_fire = neuron.fire
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) and node.value else []
        value = getattr(node, "value", None)
        if isinstance(value, ast.Name) and value.id in modules | functions:
            modules |= {t.id for t in targets if isinstance(t, ast.Name)} if value.id in modules else set()
            functions |= {t.id for t in targets if isinstance(t, ast.Name)} if value.id in functions else set()
        elif isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id in modules:
            functions |= {t.id for t in targets if isinstance(t, ast.Name)}
    found = set()

    def visit(body: list, prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parts = list(ast.walk(node))
                if any(isinstance(x, ast.Name) and x.id in modules | functions for x in parts):
                    found.add(f"{name} {prefix}{node.name}")

    visit(tree.body, "")
    return found


def test_neuron_scope_check_sees_aliases():
    src = "from . import neuron as nr\nfrom .neuron import pull\nclass C:\n    def a(self):\n        nr.fire()\n    def b(self):\n        pull()\n    def c(self):\n        pass\n"
    assert _neuron_users(src, "x.py") == {"x.py C.a", "x.py C.b"}
    src = "from . import neuron\n_rules = neuron\n_f = neuron.fire\nclass C:\n    class D:\n        def a(self):\n            _rules.fire()\n    def b(self):\n        _f()\n    def c(self):\n        self.pull()\n"
    assert _neuron_users(src, "x.py") == {"x.py C.D.a", "x.py C.b"}  # 頂層別名、巢狀類別都看得到；別的東西的 .pull 不算


def test_neuron_rules_only_reach_the_kernel_through_the_registered_functions():
    """D194／D198 的範圍寫死（審查 PR #54）：核心裡用到 neuron 規則的函式，只准是 exceptions.json D194 那一筆 `functions` 列的。"""
    entry = next(e for e in json.loads((ROOT / "tools" / "exceptions.json").read_text(encoding="utf-8")) if e["id"] == "D194")
    found = set()
    for path in sorted((ROOT / "modules" / "核心" / "core").glob("*.py")):
        if path.name != "neuron.py":
            found |= _neuron_users(path.read_text(encoding="utf-8"), path.name)
    assert found <= set(entry["functions"]), f"這些函式用到 neuron 但沒登記在 D194 的 functions：{sorted(found - set(entry['functions']))}"
    assert set(entry["functions"]) <= found, f"從 tools/exceptions.json D194 的 functions 拿掉，程式裡已經不用：{sorted(set(entry['functions']) - found)}"
