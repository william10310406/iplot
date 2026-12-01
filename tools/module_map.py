"""模組地圖（D189）：每個模組做什麼、畫面上佔哪一塊、提供和需要哪些角色、東西存哪、跟誰互動。

    python3 tools/module_map.py            # 照現在的模組重寫 docs/模組地圖.md
    python3 tools/module_map.py --check    # 不寫檔；地圖跟模組對不上就印出來、回 1（tests/test_module_map.py 擋）
    python3 tools/module_map.py --modules 資料夾 --out 檔案   # 別的模組資料夾（iplot-modules 用同一支）

全部從模組的程式用 ast 讀出來，不執行任何模組，所以模組改了地圖就跟著改，不會過時：
- 用途：iplot.py 開頭的說明字串（docstring）的第一段。隨附模組一定要寫（tests/test_module_map.py）。
- 畫面：程式裡呼叫了什麼（app.page、app.ask、tkinter、webbrowser…），加上提供的角色的意思。
  模組可以在 iplot.py 頂層寫 SCREEN = "…" 自己講清楚；有寫就排在最前面。
- 角色：PROVIDES、NEEDS、程式裡的 app.call／app.each／app.providers，以及 app 上轉給角色的方法（APP_ROLES）。
  角色的意思從各模組的 ROLE_NAMES 與 tools/contracts.json 來。
- 狀態：用了 app.memory、.local/、設定.json、使用者的家目錄、iPLoT 的 logs/。
修 bug、審查、模擬之前先讀這份：畫面上的一塊東西不一定是你打開的那個模組畫的。"""

import argparse
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "modules"
OUT = ROOT / "docs" / "模組地圖.md"
CONTRACTS = ROOT / "tools" / "contracts.json"

# app 上這些方法其實是交給提供角色的模組做（modules/核心/core/app.py；tests/test_module_map.py 拿 app.py 核對）
APP_ROLES = {"edit": "os.edit", "open": "os.open", "page": "app.page", "reveal": "os.reveal",
             "terminal": "os.terminal", "trash": "os.trash"}
ROLE_CALLS = {"call", "each", "providers", "call_here", "run_role"}
DIALOGS = {"ask", "confirm", "choose_files", "choose_folder"}
NETWORK = ("urllib.request", "http.client", "socket", "requests", "ssl", "smtplib")
TITLE = "# 模組地圖"
HEAD = """{title}

這份是 iPLoT 的 `tools/module_map.py` 從模組的程式自動產生的，不要手改；模組改了就重新產生。
修 bug、審查、模擬、寫新模組之前先看這份：畫面上的一塊東西不一定是你打開的那個模組畫的，
例如頁面視窗是「提供 app.page 的模組」開的，視窗最上面那一排是「提供 page.top 的模組」畫的。

每個模組的「用途」是它 `iplot.py` 開頭說明的第一段；「畫面」「存東西」是從程式裡看到的呼叫推出來的，
模組可以在 `iplot.py` 頂層寫 `SCREEN = "…"` 自己講清楚。

"""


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


def clean(text: object, limit: int = 200) -> str:
    """模組作者寫的字：不是字串當空的；接成一行、| 換成全形、太長截掉，寫進地圖時不能假造別的段落或弄亂表格。"""
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split()).replace("|", "｜").replace("`", "'")
    return text if len(text) <= limit else text[:limit] + "…"


def purpose(tree: ast.Module) -> str:
    """說明字串的第一段，接成一行。"""
    doc = (ast.get_docstring(tree) or "").strip()
    return clean(doc.split("\n\n")[0], 600)


def version(folder: Path) -> str:
    """CHANGELOG.md 最上面那一節有版本號的；沒有就空的。"""
    try:
        text = (folder / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    found = re.search(r"^## \[(\d+\.\d+\.\d+)\]", text, re.M)
    return found[1] if found else ""


def _first_str(node: ast.Call) -> str | None:
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        return node.args[0].value
    return None


def _attr_call(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _role(node: ast.AST, name: str | None, kernel: bool) -> str | None:
    """這個呼叫用到的角色：app.call("角色")、core.call("角色")、self.core.action("x")（交給 os.x）；
    subprocess.call("ls") 這種不算。核心自己的程式（self._core.call…）都算。"""
    text = _first_str(node) if name in (*ROLE_CALLS, "action") else None
    who = node.func.value if text else None
    end = who.id if isinstance(who, ast.Name) else who.attr if isinstance(who, ast.Attribute) else ""
    if not text or not (kernel or end in ("app", "core")):  # app.call、core.call、self.core.action
        return None
    return ("os." if name == "action" else "") + clean(text, 80)


def _imports(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Import):
        return {a.name for a in node.names}
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        return {node.module} | {f"{node.module}.{a.name}" for a in node.names}
    return set()


def _strings(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "Path":
        return {f"Path.{node.attr}"}
    return set()


def _files(folder: Path, pattern: str, keep: set[Path] | None = None) -> list[Path]:
    """folder 底下符合 pattern 的檔。點資料夾（.venv、.history、.backup、.local：每台電腦自己的、舊版）整個不走進去。"""
    found = []
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        found += [Path(here) / n for n in names if fnmatch.fnmatch(n, pattern)
                  and (keep is None or Path(here) / n in keep)]
    return sorted(found, key=lambda p: p.relative_to(folder).as_posix())  # 照字串排：Windows 的 Path 比較不分大小寫


def facts(folder: Path, keep: set[Path] | None = None) -> dict:
    """模組資料夾裡所有 .py（不含下一層模組）用到的東西。"""
    found = {"roles": set(), "own": set(), "app": set(), "imports": set(), "strings": set(), "popen": False}
    nested = {p.parent for p in _files(folder, "iplot.py", keep) if p.parent != folder}
    # 核心的 core/、ui/ 是替每個模組做事的（app.page、app.edit 都經過它）：用到的角色照算，畫面、存東西只看它的 iplot.py。
    # 認名字「核心」（工作坊保留、誰都不能上傳這個名字），不只認目錄結構：別的模組放一個 core/app.py 也藏不住自己做的事
    kernel = folder.name == "核心" and (folder / "core" / "app.py").is_file()
    for path in _files(folder, "*.py", keep):
        if any(n in path.parents for n in nested):
            continue
        for node in ast.walk(_tree(path) or ast.Module([], [])):
            name = _attr_call(node)
            own = not kernel or path == folder / "iplot.py"  # 核心內部替別的模組轉手的，不算核心自己的畫面
            role = _role(node, name, kernel)
            found["roles"] |= {role} if role else set()
            if not own:
                continue
            found["own"] |= {role} if role else set()
            if name and isinstance(node.func.value, ast.Name) and node.func.value.id == "app":
                found["app"].add(name)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "app":
                found["app"].add(node.attr)
            found["popen"] |= name in ("Popen", "spawn")
            found["imports"] |= _imports(node)
            found["strings"] |= _strings(node)
    found["roles"] |= {APP_ROLES[n] for n in found["app"] if n in APP_ROLES}
    found["own"] |= {APP_ROLES[n] for n in found["app"] if n in APP_ROLES}
    return found


def read(folder: Path, keep: set[Path] | None = None) -> dict | None:
    tree = _tree(folder / "iplot.py")
    if tree is None:
        print(f"讀不懂 {folder.name}/iplot.py（語法錯誤或打不開），沒放進地圖", file=sys.stderr)
        return None
    provides = _literal(tree, "PROVIDES")
    needs = _literal(tree, "NEEDS")
    role_names = _literal(tree, "ROLE_NAMES")
    min_api = _literal(tree, "MIN_API")
    return {"name": clean(folder.name, 80), "title": clean(_literal(tree, "TITLE")) or clean(folder.name, 80),
            "icon": clean(_literal(tree, "ICON"), 16), "purpose": purpose(tree), "screen": clean(_literal(tree, "SCREEN")),
            "min_api": min_api if isinstance(min_api, int) else None,
            "version": version(folder),
            "provides": sorted(clean(r, 80) for r in provides if isinstance(r, str)) if isinstance(provides, dict) else [],
            "needs": [clean(n, 80) for n in needs if isinstance(n, str)] if isinstance(needs, (tuple, list, set)) else [],
            "role_names": role_names if isinstance(role_names, dict) else {}, "facts": facts(folder, keep),
            "children": [clean(p.parent.relative_to(folder).as_posix(), 80) for p in _files(folder, "iplot.py", keep)
                         if p.parent != folder]}


def tracked(modules: Path) -> set[Path] | None:
    """git 追蹤的檔（絕對路徑）；不是 git repo、git 不能用、一個都沒有就回 None，全部都算。
    沒追蹤的模組、模組裡沒追蹤的檔都不進地圖：每台電腦自己的東西不進要提交的檔（規則 9），地圖在哪台電腦產生都一樣。"""
    try:
        done = subprocess.run(["git", "ls-files", "-z", "--", "."], cwd=modules, capture_output=True, check=False)
    except OSError as exc:
        print(f"叫不動 git（{exc}）：modules/ 底下全部的模組都會進地圖，提交前看一眼有沒有自己的東西", file=sys.stderr)
        return None
    paths = {modules / p for p in done.stdout.decode("utf-8", "replace").split("\0") if p}
    if done.returncode != 0 or not paths:
        why = done.stderr.decode("utf-8", "replace").strip().splitlines()[:1] or ["沒有追蹤的檔"]
        print(f"讀不到 git 追蹤的檔（{why[0]}）：modules/ 底下全部的模組都會進地圖，提交前看一眼有沒有自己的東西",
              file=sys.stderr)
        return None
    return paths


def survey(modules: Path) -> list[dict]:
    keep = tracked(modules)
    found = [p for p in sorted(modules.iterdir(), key=lambda p: p.name) if (p / "iplot.py").is_file() and not p.name.startswith(".")]
    left = [p.name for p in found if keep is not None and p / "iplot.py" not in keep]
    if left:
        print(f"這些模組不在 git 裡，沒放進地圖（新模組要放的話先 git add）：{'、'.join(left)}", file=sys.stderr)
    return [m for p in found if p.name not in left and (m := read(p, keep)) is not None]


def meanings(mods: list[dict], contracts: Path) -> dict[str, str]:
    """角色的意思：tools/contracts.json 有寫的優先；沒寫的，才用提供它的模組自己的 ROLE_NAMES（不准改寫別人的角色）。"""
    out = {}
    if contracts.is_file():
        out = {k: v.get("meaning", "") for k, v in json.loads(contracts.read_text(encoding="utf-8")).items()}
    for m in mods:
        for role in m["provides"]:
            if not out.get(role) and clean(m["role_names"].get(role)):
                out[role] = clean(m["role_names"][role])
    return out


def uses(m: dict, names: set[str]) -> tuple[list[str], list[str]]:
    """（用到的角色, 用到的模組名）。NEEDS 裡是模組名的算模組，其他都算角色。"""
    roles = (set(m["needs"]) - names) | m["facts"]["roles"]
    return sorted(roles - set(m["provides"])), sorted(set(m["needs"]) & names)


def screen(m: dict, mean: dict[str, str], prov: dict[str, list[str]]) -> list[str]:
    f, app = m["facts"], m["facts"]["app"]
    out = [m["screen"]] if m["screen"] else []
    out += [f"提供 `{r}`：{mean.get(r) or '（沒寫意思）'}" for r in m["provides"]]
    if "app.page" in f["own"]:
        out.append(f"開頁面視窗（`app.page`）：視窗是「{_who(prov.get('app.page', []))}」開的，"
                   f"視窗最上面那一排是「{_who(prov.get('page.top', []))}」畫的（`page.top`），不是這個模組")
    if app & DIALOGS:
        out.append("跳對話框（" + "、".join(f"`app.{n}`" for n in sorted(app & DIALOGS)) + "）")
    if "log" in app:
        out.append("在面板下方的訊息區寫字（`app.log`）")
    tops = {i.split(".")[0] for i in f["imports"]}
    if "tkinter" in tops:
        out.append("自己開 tkinter 視窗")
    if "webview" in tops:
        out.append("直接用 pywebview")
    if "webbrowser" in tops:
        out.append("用瀏覽器打開網頁")
    return out or ["沒有自己的畫面"]


def storage(m: dict) -> list[str]:
    s, out = m["facts"]["strings"], []
    if "memory" in m["facts"]["app"]:
        out.append("`app.memory`（模組資料夾的 `.local/memory.json`）")
    if any(x == ".local" or x.startswith(".local/") for x in s):
        out.append("`.local/`")
    if any("設定.json" in x for x in s):
        out.append("`設定.json`")
    if s & {"Path.home", "~"} or any(x.startswith("~/") for x in s):
        out.append("使用者的家目錄（`~`）")
    if any(x == "logs" or x.startswith("logs/") for x in s):
        out.append("iPLoT 的 `logs/`")
    return out


def others(m: dict) -> list[str]:
    out = []
    if m["facts"]["popen"]:
        out.append("另開程序")
    net = sorted(n for n in NETWORK if n in m["facts"]["imports"])
    if net:
        out.append("會連網（" + "、".join(net) + "）")
    if "run" in m["facts"]["app"] or "start" in m["facts"]["app"]:
        out.append("會叫別的模組（`app.run`／`app.start`）")
    return out


def providers_of(mods: list[dict]) -> dict[str, list[str]]:
    out = {}
    for m in mods:
        for r in m["provides"]:
            out.setdefault(r, []).append(m["name"])
    return out


def users_of(mods: list[dict], names: set[str]) -> dict[str, list[str]]:
    out = {}
    for m in mods:
        for r in uses(m, names)[0]:
            out.setdefault(r, []).append(m["name"])
    return out


def _who(names: list[str]) -> str:
    return "、".join(names) if names else "（沒有）"


def role_table(prov: dict, used: dict, mean: dict[str, str]) -> list[str]:
    lines = ["## 角色：誰提供、誰用", "", "| 角色 | 意思 | 提供的模組 | 用它的模組 |", "|---|---|---|---|"]
    for r in sorted(set(prov) | set(used)):
        lines.append(f"| `{r}` | {mean.get(r, '')} | {_who(prov.get(r, []))} | {_who(used.get(r, []))} |")
    return lines + [""]


def section(m: dict, prov: dict, used: dict, mean: dict[str, str], names: set[str]) -> list[str]:
    roles, needs = uses(m, names)
    stored, more = storage(m), others(m)
    meta = [x for x in (m["version"] and f"版本 {m['version']}", m["min_api"] and f"MIN_API {m['min_api']}") if x]
    head = "## " + " ".join(x for x in (m["icon"], m["title"]) if x)
    head += f"（資料夾 `{m['name']}`）" if m["title"] != m["name"] else ""
    lines = [head, "", f"- 用途：{m['purpose'] or '（iplot.py 開頭沒寫說明）'}"]
    lines += ["- 畫面：" + "；".join(screen(m, mean, prov))]
    for r in m["provides"]:
        lines.append(f"- 提供 `{r}`，用它的：{_who([u for u in used.get(r, []) if u != m['name']])}")
    lines += [f"- 用 `{r}`（{mean.get(r, '')}）→ {_who(prov.get(r, []))}" for r in roles]
    lines += [f"- 用模組「{n}」（寫在 NEEDS）" for n in needs]
    lines += ["- 存東西：" + "、".join(stored)] if stored else []
    lines += ["- 其他：" + "、".join(more)] if more else []
    lines += ["- 下一層：" + "、".join(m["children"])] if m["children"] else []
    lines += ["- " + "，".join(meta)] if meta else []
    return lines + [""]


def render(modules: Path = MODULES, contracts: Path = CONTRACTS, title: str = TITLE) -> str:
    mods = survey(modules)
    mean, names = meanings(mods, contracts), {m["name"] for m in mods}
    prov, used = providers_of(mods), users_of(mods, names)
    lines = [HEAD.format(title=title).rstrip("\n"), "", *role_table(prov, used, mean), "## 每個模組", ""]
    for m in mods:
        lines += section(m, prov, used, mean, names)
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="產生模組地圖")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--modules", type=Path, default=MODULES)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--contracts", type=Path, default=CONTRACTS)
    parser.add_argument("--title", default=TITLE)
    args = parser.parse_args(argv)
    text = render(args.modules, args.contracts, args.title)
    if args.check:
        old = args.out.read_text(encoding="utf-8") if args.out.is_file() else ""
        if old != text:
            print(f"{args.out} 跟現在的模組對不上：跑 python3 tools/module_map.py 重新產生")
            return 1
        return 0
    args.out.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
