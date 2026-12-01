"""角色契約表（D185，分散式第 2 階段）：只用 ast 讀，不執行任何模組。

    python3 tools/contracts.py            # 列出問題（沒問題就不印東西，回 0）
    python3 tools/contracts.py --write    # 照現在的模組重寫 tools/contracts.json（新角色登記進去；人寫的 kind、why 留著）

每一個角色（PROVIDES 的鍵）是一條契約：名字、版本、形狀、可不可以跨程序。規則：
- 形狀不准改。形狀＝提供的函式在 app 之後的參數（名字、哪些有預設值、*args、**kw；只能用名字傳的不算，那是測試用的）。
  要改就提供新的一版「名字@2」，舊的那一版留著轉接到新的，沒人用了才拿掉。已經發佈過的（最新 vX.Y.Z tag 上的契約表）
  連 --write 都改不了：tests/test_contracts.py 拿 tag 上的表比。
- kind：value＝參數和回傳只有可以複製的值（文字、數字、清單、字典、路徑、ModuleInfo、ErrorInfo），以後可以搬到別的程序、
  別的電腦；local＝要傳活的東西（視窗的 api 物件、核心本身），只能在同一個程序。新角色預設 value。
- 同一個角色不准有兩個模組提供（app.call 只用掃描順序第一個，另一個不會被用到）；表上寫 "many": true 的除外，
  那是用 app.each 問每一個的角色（例如右鍵選單 menu.module），本來就要好幾個。
- main、app.、os. 是指令集和作業系統的角色，只有隨附模組能提供。
- app.<名字> 不准跟 app 本身的屬性同名：app 有的名字不會轉給角色，提供了也叫不到。
- 有人用、卻沒人提供的契約是錯；沒人用也沒人提供的，--write 時拿掉。
iplot-modules 收件時跑同一份。"""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "modules"
TABLE = ROOT / "tools" / "contracts.json"
APP = MODULES / "核心" / "core" / "app.py"
HASHES = MODULES / "核心" / "core" / "bundled_hashes.json"
RESERVED = ("main", "app.", "os.")
ROLE_CALLS = {"call", "each", "providers", "call_here", "run_role"}


def _tree(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, ValueError):
        return None


def _literal(tree: ast.Module, name: str) -> object:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try:
                return ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError, RecursionError):  # 例如 {[]}：寫錯的字面值當沒寫
                return None
    return None


def shape(fn: ast.FunctionDef) -> str:
    """app 之後的參數，例如 "title, html, api=, owner="；只能用名字傳的不算。"""
    a = fn.args
    plain = a.posonlyargs + a.args
    first = len(plain) - len(a.defaults)
    parts = [p.arg + ("=" if i >= first else "") for i, p in enumerate(plain)][1:]
    parts += [f"*{a.vararg.arg}"] if a.vararg else []
    parts += [f"**{a.kwarg.arg}"] if a.kwarg else []
    return ", ".join(parts)


def _defs(folder: Path, func: str) -> set[str]:
    """func 的形狀：先找 iplot.py 頂層，沒有就找同一資料夾的其他 .py（例如作業系統的 mac.py、win.py、linux.py）。"""
    for files in ([folder / "iplot.py"], sorted(p for p in folder.glob("*.py") if p.name != "iplot.py")):
        found = set()
        for path in files:
            tree = _tree(path)
            found |= {shape(n) for n in (tree.body if tree else []) if isinstance(n, ast.FunctionDef) and n.name == func}
        if found:
            return found
    return set()


def app_names() -> set[str]:
    """App 本身有的名字：app.<這些> 不會轉給角色。App 自己的方法明寫轉給 "app.<同名>" 的（例如 app.page）不算撞名。"""
    tree = _tree(APP)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "App")
    forwards = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)
                and any(isinstance(c, ast.Constant) and c.value == f"app.{n.name}" for c in ast.walk(n))}
    names = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)} - forwards
    names |= {t.id for n in cls.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    return names | {n.target.id for n in cls.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}


def bundled() -> set[str]:
    return {k for k in json.loads(HASHES.read_text(encoding="utf-8")) if not k.startswith(".")}


def survey(modules: Path = MODULES) -> tuple[dict, dict, dict]:
    """（角色 → [(模組, {形狀})], 角色 → {用到的模組}, 角色 → 給人看的名字）。"""
    provided, used, names = {}, {}, {}
    for top in sorted(p for p in modules.iterdir() if (p / "iplot.py").is_file()):
        tree = _tree(top / "iplot.py")
        if tree is None:
            continue
        roles = _literal(tree, "PROVIDES")
        for role, func in (roles.items() if isinstance(roles, dict) else ()):
            provided.setdefault(role, []).append((top.name, _defs(top, func)))
        role_names = _literal(tree, "ROLE_NAMES")
        names.update(role_names if isinstance(role_names, dict) else {})
        needs = _literal(tree, "NEEDS")
        for role in (needs if isinstance(needs, (tuple, list, set)) else ()):
            used.setdefault(role, set()).add(top.name)
        for path in top.rglob("*.py"):
            for node in ast.walk(_tree(path) or ast.Module([], [])):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ROLE_CALLS
                        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                    used.setdefault(node.args[0].value, set()).add(top.name)
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "action"
                        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                    used.setdefault("os." + node.args[0].value, set()).add(top.name)  # core.action("x") 交給 os.x
    return provided, used, names


def version(role: str) -> tuple[str, int]:
    m = re.fullmatch(r"(.+)@(\d+)", role)
    return (m[1], int(m[2])) if m else (role, 1)


def problems(table: dict, provided: dict, used: dict, ours: set[str], app: set[str]) -> list[str]:
    found = []
    for role, providers in sorted(provided.items()):
        who = [m for m, _ in providers]
        if len(who) > 1 and not table.get(role, {}).get("many"):
            found.append(f"角色 {role} 有 {len(who)} 個模組提供（{'、'.join(who)}）：app.call 只會用第一個；"
                         f"要問每一個（app.each）的角色，表上寫 \"many\": true")
        if role.startswith(RESERVED) and any(m not in ours for m in who):
            found.append(f"角色 {role} 是指令集或作業系統的，只有隨附模組能提供（{'、'.join(m for m in who if m not in ours)} 不是）")
        if role.startswith("app.") and version(role)[0][4:] in app:
            found.append(f"角色 {role} 叫不到：app 本身就有 {version(role)[0][4:]}，換一個名字")
        shapes = {s for _, ss in providers for s in ss}
        if len(shapes) != 1:
            found.append(f"角色 {role} 的函式找不到或各處形狀不一樣：{sorted(shapes)}")
            continue
        now = shapes.pop()
        entry = table.get(role)
        if entry is None:
            found.append(f"新角色 {role} 還沒登記：python3 tools/contracts.py --write，再補 kind（value／local）")
        elif entry["shape"] != now:
            name, v = version(role)
            found.append(f"{name}@{v} 的形狀改了：表上是 ({entry['shape']})，現在是 ({now})。發佈過的契約不准改："
                         f"新的寫法請提供 {name}@{v + 1}，{role} 留著轉接")
    for role, entry in sorted(table.items()):
        if entry.get("kind") not in ("value", "local"):
            found.append(f"契約 {role} 的 kind 要寫 value 或 local")
        if role not in provided and used.get(role, set()) - {"核心"}:
            found.append(f"契約 {role} 有人用（{'、'.join(sorted(used[role]))}），卻沒有模組提供")
    return found


def regenerate(table: dict, provided: dict, used: dict, names: dict) -> dict:
    """照現在的模組重寫：形狀、提供者、使用者照量到的；kind、why 留著人寫的。沒人提供也沒人用的拿掉。"""
    out = {}
    for role in sorted(set(provided) | {r for r in table if used.get(r)}):
        old = table.get(role, {})
        shapes = {s for _, ss in provided.get(role, []) for s in ss}
        out[role] = {"version": version(role)[1], "shape": shapes.pop() if len(shapes) == 1 else old.get("shape", ""),
                     "kind": old.get("kind", "value"), "meaning": names.get(role, old.get("meaning", "")),
                     "providers": sorted(m for m, _ in provided.get(role, [])), "users": sorted(used.get(role, ()))}
        out[role].update({k: old[k] for k in ("many", "why") if k in old})
    return out


def released() -> dict:
    """最新的 vX.Y.Z tag 上的契約表；還沒有就是空的。"""
    tags = subprocess.run(["git", "tag", "--list", "v*", "--sort=-v:refname"], cwd=ROOT, capture_output=True,
                          text=True, check=False).stdout.split()
    for tag in tags:
        got = subprocess.run(["git", "show", f"{tag}:tools/contracts.json"], cwd=ROOT, capture_output=True,
                             text=True, encoding="utf-8", check=False)
        return json.loads(got.stdout) if got.returncode == 0 else {}
    return {}


def load() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8")) if TABLE.exists() else {}


def main() -> int:
    provided, used, names = survey()
    if "--write" in sys.argv:
        TABLE.write_text(json.dumps(regenerate(load(), provided, used, names), ensure_ascii=False, indent=1) + "\n",
                         encoding="utf-8")
    found = problems(load(), provided, used, bundled(), app_names())
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
