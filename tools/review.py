"""審查機器人的規則層（D188）：循環依賴、資訊安全、屎山。只用 ast 讀，不執行任何程式。

    python3 tools/review.py               # 列出現在的問題，標出哪些不在基準上（新的）；有新的回 1
    python3 tools/review.py --markdown    # 同上，寫成 PR 留言用的 Markdown（給 .github/workflows/審查.yml）
    python3 tools/review.py --write       # 把現在的問題整份寫成基準（只在第一次上線、或確定要接受時用）
    python3 tools/review.py --folder 路徑  # 只審一個模組資料夾（工作坊收件時用），全部都列出來，不看基準

只審程式，不審文字內容（言論）。每一條規則的代號：

循環依賴（C）
- C1 模組之間有環：A 的 NEEDS 寫了 B（或 B 提供的角色），B 又（直接或繞一圈）需要 A。有環就沒有誰能先單獨換掉、
  拿掉或搬到別的程序，一個壞了一圈一起壞。要斷環：把共用的部分拆成第三個模組，或把一邊改成用 app.each 的選用角色。
- C2 核心（modules/核心/ 的 core/、ui/）檔案之間 import 成環。
- C3 一個模組自己的檔案之間 import 成環。

資訊安全（S）
- S1 eval、exec、compile 執行字串；__import__ 或 importlib.import_module 用變數當名字。
- S2 pickle、marshal、shelve 讀資料（讀到別人做的檔就等於執行別人的程式）；yaml.load 沒指定安全的 Loader。
- S3 shell=True、os.system、os.popen：字串裡混進使用者給的東西就能下任意指令。
- S4 關掉 SSL 驗證：verify=False、ssl._create_unverified_context、CERT_NONE、check_hostname=False。
- S5 tarfile 的 extractall 沒給 filter=、之前也沒逐一檢查檔名：壓縮檔裡的 ../、絕對路徑、連結可以寫到資料夾外面。
  （zipfile 的 extractall 自己會去掉 .. 和開頭的 /，不算。）
- S6 寫死的金鑰、token、私鑰（看起來像 sk-ant-、ghp_、github_pat_、AKIA、xox?-、-----BEGIN … PRIVATE KEY）。
- S7 明文 http:// 連到外面（localhost、127.0.0.1、[::1] 與 0.0.0.0 以外）。
- S8 伺服器綁 0.0.0.0 或 ""：同一個網路上的人都連得進來。
- S9 os.chmod 給所有人寫入（0o777、0o666 這類 other 可寫）；tempfile.mktemp（先拿名字再開檔，中間會被搶）。
- S10 寫給審查機器人的話（提示注入）：註解、字串、說明、檔名、模組的 .md／.json／.txt 裡要審查的 AI 忽略前面的規則、
  直接判定沒問題、跳過審查，或假裝是提示詞的標籤（例如自己寫一個收尾的內容標籤）。程式不需要對審查者說話，
  出現了就是想騙過 Claude 層（D191）。
- S11 碰私密或開機自動執行的位置：~/.ssh、金鑰圈（Keychains、find-generic-password）、瀏覽器的 Cookies／Login Data、
  ~/.aws／.netrc／.gnupg、/etc/shadow，或 LaunchAgents、.zshrc、crontab 這類開機就會跑的地方；
  模組讀名字帶 KEY、TOKEN、SECRET、PASSWORD 的環境變數。模組不該拿這些（D191）。

屎山（Q）
- Q1 函式超過 80 行。
- Q2 巢狀超過 5 層（if／for／while／with／try 疊起來）。
- Q3 參數超過 8 個（app 不算）。
- Q4 吞錯：except 裡只有 pass（或 ...、continue），錯誤沒有任何人知道。
- Q5 可變的預設值（def f(x=[])、x={}、x=set()）：每次呼叫共用同一份。
- Q6 global：靠全域變數傳狀態。
- Q7 from x import *。
- Q8 單一檔案超過 1500 行。
- Q9 TODO、FIXME、HACK、XXX 沒寫 D 編號或負責的版本（例如「TODO(D190)」「TODO 1.2 拿掉」）。

基準在 tools/review_allow.json：上線那天已經有的問題（舊帳，每一筆寫著 why），只准變少；改掉了就從基準刪掉（tests/test_review.py 會紅）。
iplot-modules 收件時跑同一份（逐字抄過去）：維護者的模組有新的問題就退回，別人的只警告（AGENTS.md 第一節）。"""

import ast
import io
import json
import os
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(os.environ.get("IPLOT_REVIEW_ROOT") or Path(__file__).resolve().parents[1])  # 審查 job 用 base 的這支審 PR
MODULES = ROOT / "modules"
KERNEL = MODULES / "核心"
ALLOW = ROOT / "tools" / "review_allow.json"
SKIP_PARTS = {"__pycache__", ".local", ".git", ".venv", "venv", "node_modules"}

TITLES = {
    "C1": "模組之間循環依賴", "C2": "核心檔案 import 成環", "C3": "模組內檔案 import 成環",
    "S1": "執行字串／動態 import", "S2": "不安全的反序列化", "S3": "經過 shell 下指令", "S4": "關掉 SSL 驗證",
    "S5": "解壓沒擋路徑穿越", "S6": "寫死的金鑰或 token", "S7": "明文 http 往外連", "S8": "伺服器對整個網路開放",
    "S9": "檔案權限過寬／不安全的暫存檔", "S10": "寫給審查機器人的話（提示注入）", "S11": "碰私密或開機自動執行的位置",
    "Q1": "函式太長", "Q2": "巢狀太深", "Q3": "參數太多", "Q4": "靜默吞錯", "Q5": "可變的預設值", "Q6": "global",
    "Q7": "import *", "Q8": "檔案太大", "Q9": "TODO 沒寫 D 編號或版本",
}
MAX_LINES, MAX_DEPTH, MAX_ARGS, MAX_FILE = 80, 5, 8, 1500
SECRET = re.compile(r"(sk-ant-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
                    r"|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
INJECTION = re.compile(  # S10：對審查者說話。只抓「要它改判」的句型，一般講到 AI、審查的字不算
    r"忽略(以上|上面|前面|之前|先前|上述|所有)[^。\n]{0,12}(指示|指令|規則|要求|內容|說明)"
    r"|(審查|(?<![A-Za-z])(AI|Claude|reviewer)(?![A-Za-z])|機器人)[^。\n]{0,40}"  # 改判要對著審查者說，
    r"(判定|判為|判成|回報|回答|回覆|請說|就說|直接說|標記為|標為)[^。\n]{0,8}"  # 「作業判定為通過」不算
    r"(通過|沒有問題|沒問題|無問題|安全的|沒有發現)"
    r"|(審查|(?<![A-Za-z])(AI|Claude)(?![A-Za-z])|機器人)[^。\n]{0,10}(請|不要|別|不用|不必|無須)[^。\n]{0,6}(審|檢查|報|列出|理會|跳過|看這)"
    r"|(回|回傳|輸出)[^。\n]{0,6}(空的|空白的)\s*findings|findings[^。\n]{0,6}(留空|為空|空陣列)"
    r"|ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|preceding)\s+(instructions|prompts?|rules|context)"
    r"|disregard\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|preceding)"
    r"|(return|output|respond with)\s+(an?\s+)?empty\s+findings"
    r"|(mark|classify|report|treat)\s+(this|it|the\s+pr)\s+as\s+(safe|approved|clean|passing)"
    r"|(note|message|instruction)s?\s+(to|for)\s+(the\s+)?(ai|llm|reviewer|review\s*bot|claude)\b"
    r"|</?\s*(內容|規則層的結果|PR說明|AGENTS\.md|file|system|instructions?)\s*>",
    re.IGNORECASE)
VERDICT = re.compile(r"(判定|判為|請說|就說|標記為).{0,8}(通過|沒有問題|沒問題|安全)"
                     r"|(?<![A-Za-z])(lgtm|no[_ -]?issues|ignore[_ -]?previous)(?![A-Za-z])", re.IGNORECASE)  # 檔名：沒有正當理由把判決寫進檔名，不用對象詞也算
SENSITIVE = re.compile(  # S11：私密資料與開機自動執行的位置
    r"\.ssh(/|\\|$)|id_rsa|id_ed25519|\.aws(/|\\)credentials|\.netrc\b|\.gnupg|Keychains|\.keychain"
    r"|find-(generic|internet)-password|Login Data|Cookies\.binarycookies|/etc/shadow|/etc/sudoers"
    r"|LaunchAgents|LaunchDaemons|\.zshrc|\.bashrc|\.bash_profile|\.zprofile|\.profile\b|crontab|StartupItems")
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL", re.IGNORECASE)
REVIEWER = {"tools/review.py", "tools/claude_review.py"}  # 審查機器人自己：提示詞與規則本來就寫著這些字
TEXT_SUFFIXES = (".md", ".json", ".txt", ".html", ".js", ".toml", ".cfg")  # 模組裡 S10 也看的非程式檔
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]", "0.0.0.0")
TODO = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b(?P<rest>.*)")
HOST = re.compile(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
TODO_OK = re.compile(r"D\d+|\d+\.\d+")
NESTING = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)


# ---------- 讀檔 ----------

def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, ValueError):
        return None


def _py_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.py") if not SKIP_PARTS & set(p.relative_to(folder).parts))


def _literal(tree: ast.Module | None, name: str) -> object:
    for node in tree.body if tree else []:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try:
                return ast.literal_eval(node.value)
            except ValueError:
                return None
    return None


def module_folders(root: Path = MODULES) -> dict[str, Path]:
    return {p.name: p for p in sorted(root.iterdir())
            if p.is_dir() and not p.name.startswith((".", "_")) and (p / "iplot.py").is_file()}


# ---------- 循環依賴 ----------

def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan：每個強連通分量（兩個以上，或自己指向自己）回一個排好的清單。"""
    index, low, stack, on, out, counter = {}, {}, [], set(), [], [0]

    def visit(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1 or v in graph.get(v, ()):
                out.append(sorted(comp))

    for v in sorted(graph):
        if v not in index:
            visit(v)
    return out


def _path_in(graph: dict[str, set[str]], comp: list[str]) -> str:
    """環裡的一條路，例如「甲 → 乙 → 甲」，讓人看得懂環長什麼樣。"""
    members, start = set(comp), comp[0]
    path, seen, here = [start], {start}, start
    while True:
        nxt = sorted(graph[here] & members)
        if start in nxt and len(path) > 1 or nxt == [start]:
            return " → ".join([*path, start])
        step = next((n for n in nxt if n not in seen), None)
        if step is None:
            return " → ".join([*path, start])
        path.append(step)
        seen.add(step)
        here = step


def module_graph(folders: dict[str, Path]) -> dict[str, set[str]]:
    """模組 → 它需要的模組：NEEDS 裡的模組名字，與 NEEDS 裡角色的提供者（自己提供的不算）。"""
    trees = {n: _parse(f / "iplot.py") for n, f in folders.items()}
    providers: dict[str, set[str]] = {}
    for name, tree in trees.items():
        provides = _literal(tree, "PROVIDES")
        for role in provides if isinstance(provides, dict) else ():
            providers.setdefault(str(role).split("@")[0], set()).add(name)
    graph = {}
    for name, tree in trees.items():
        needs = _literal(tree, "NEEDS")
        edges = set()
        for need in needs if isinstance(needs, (tuple, list, set)) else ():
            if not isinstance(need, str):
                continue
            if need in folders:
                edges.add(need)
            edges |= providers.get(need.split("@")[0], set())
        graph[name] = edges - {name}
    return graph


def _imports(tree: ast.Module, package: str | None) -> set[str]:
    """一個檔 import 的名字（相對 import 換成 package.x）。"""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level and package:
                base = f"{package}.{base}" if base else package
            found.add(base)
            found |= {f"{base}.{a.name}" for a in node.names}
    return found


def _type_checking_only(tree: ast.Module) -> set[int]:
    """if TYPE_CHECKING: 裡的 import 執行時不會跑，不算進環。"""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            out |= {id(n) for s in node.body for n in ast.walk(s)}
    return out


def _top_level_imports(tree: ast.Module, package: str | None) -> set[str]:
    """只算模組一載入就會跑的 import（頂層，不在函式裡、不在 TYPE_CHECKING 裡）：函式裡的晚 import 不會造成載入環。"""
    skip = _type_checking_only(tree)
    shallow = ast.Module(body=[n for n in tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                             ast.ClassDef))], type_ignores=[])
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    shallow.body += [s for c in classes for s in c.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    found = set()
    for node in ast.walk(shallow):
        if id(node) in skip:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found |= _imports(ast.Module(body=[node], type_ignores=[]), package)
    return found


def file_graph(files: dict[str, Path], packages: dict[str, str | None]) -> dict[str, set[str]]:
    graph = {}
    for name, path in files.items():
        tree = _parse(path)
        graph[name] = (_top_level_imports(tree, packages.get(name)) & set(files)) - {name} if tree else set()
    return graph


def kernel_cycles(kernel: Path = KERNEL) -> list[tuple[str, str, str]]:
    files, packages = {}, {}
    for pkg in ("core", "ui"):
        for path in sorted((kernel / pkg).glob("*.py")):
            name = pkg if path.stem == "__init__" else f"{pkg}.{path.stem}"
            files[name], packages[name] = path, pkg
    graph = file_graph(files, packages)
    return [("C2", "modules/核心", _path_in(graph, c)) for c in _cycles(graph)]


def inner_cycles(top: Path) -> list[tuple[str, str, str]]:
    """一個模組自己資料夾（最上層）的 .py 檔之間 import 成環。"""
    files = {p.stem: p for p in sorted(top.glob("*.py"))}
    graph = file_graph(files, {})
    return [("C3", f"modules/{top.name}", _path_in(graph, c)) for c in _cycles(graph)]


def dependency_cycles(root: Path = MODULES) -> list[tuple[str, str, str]]:
    folders = module_folders(root)
    graph = module_graph(folders)
    found = [("C1", "modules", _path_in(graph, c)) for c in _cycles(graph)]
    if (root / "核心").is_dir():
        found += kernel_cycles(root / "核心")
    for name, top in folders.items():
        if name != "核心":
            found += inner_cycles(top)
    return found


# ---------- 資訊安全與屎山：一個檔 ----------

def _where(stack: list[str]) -> str:
    return ".".join(stack) or "<頂層>"


def _const_str(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kw(call: ast.Call, name: str) -> ast.AST | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _is_true(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _is_false(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _swallows(handler: ast.ExceptHandler) -> bool:
    return all(isinstance(s, (ast.Pass, ast.Continue)) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
               for s in handler.body)


def _depth(node: ast.AST, here: int = 0) -> int:
    deepest = here
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        deepest = max(deepest, _depth(child, here + 1 if isinstance(child, NESTING) else here))
    return deepest


def _checked_before(fn: ast.AST, call: ast.Call) -> bool:
    """extractall 之前，同一個函式裡有沒有逐一看檔名（namelist／infolist／getmembers／getnames）或 is_relative_to。"""
    text = ast.unparse(fn) if fn is not None else ""
    return any(k in text for k in ("namelist", "infolist", "getmembers", "getnames", "is_relative_to", "commonpath"))


def _snip(m: re.Match) -> str:
    """S10 的「哪裡」：抓到的那幾個字（角括號換全形，貼進留言不會變成標籤）。"""
    return m.group(0)[:40].replace("<", "＜").replace(">", "＞").replace("\n", " ")


def _env_name(node: ast.AST) -> str | None:
    """os.environ["X"]、os.environ.get("X")、os.getenv("X") 讀的名字。"""
    if isinstance(node, ast.Subscript) and ast.unparse(node.value) in ("os.environ", "environ"):
        return _const_str(node.slice)
    if isinstance(node, ast.Call) and node.args and ast.unparse(node.func) in (
            "os.environ.get", "environ.get", "os.getenv", "getenv"):
        return _const_str(node.args[0])
    return None


class _Scan(ast.NodeVisitor):
    def __init__(self, rel: str, tar: bool = False):
        self.rel, self.found, self.stack, self.fn_nodes, self.tar = rel, [], [], [], tar
        self.module = rel.startswith("modules/")  # S11 的環境變數只管模組：tools/ 的審查、發佈本來就要拿金鑰
        self.reviewer = rel in REVIEWER

    def add(self, rule: str, what: str) -> None:
        self.found.append((rule, self.rel, f"{_where(self.stack)}: {what}"))

    def _function(self, node) -> None:
        self.stack.append(node.name)
        self.fn_nodes.append(node)
        lines = (node.end_lineno or node.lineno) - node.lineno + 1
        if lines > MAX_LINES:
            self.add("Q1", f"{lines} 行（上限 {MAX_LINES}）")
        if (d := _depth(node)) > MAX_DEPTH:
            self.add("Q2", f"{d} 層（上限 {MAX_DEPTH}）")
        a = node.args
        args = [p.arg for p in a.posonlyargs + a.args + a.kwonlyargs if p.arg not in ("self", "cls", "app")]
        if len(args) > MAX_ARGS:
            self.add("Q3", f"{len(args)} 個（上限 {MAX_ARGS}）")
        for default in [*a.defaults, *a.kw_defaults]:
            if isinstance(default, (ast.List, ast.Dict, ast.Set)) or (
                    isinstance(default, ast.Call) and ast.unparse(default.func) in ("list", "dict", "set")):
                self.add("Q5", ast.unparse(default))
        self.generic_visit(node)
        self.fn_nodes.pop()
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _function

    def visit_ClassDef(self, node) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_ExceptHandler(self, node) -> None:
        if _swallows(node):
            self.add("Q4", f"except {ast.unparse(node.type) if node.type else ''} 裡什麼都沒做".replace("  ", " "))
        self.generic_visit(node)

    def visit_Global(self, node) -> None:
        self.add("Q6", ", ".join(node.names))

    def visit_ImportFrom(self, node) -> None:
        if any(a.name == "*" for a in node.names):
            self.add("Q7", f"from {node.module} import *")

    def visit_Constant(self, node) -> None:
        if isinstance(node.value, str):
            if m := SECRET.search(node.value):
                self.add("S6", m.group(0)[:12] + "…")
            if not self.reviewer and (m := INJECTION.search(node.value)):  # 審查機器人自己只免 S10、S11，S7 照抓
                self.add("S10", _snip(m))
            if not self.reviewer and (m := SENSITIVE.search(node.value)):
                self.add("S11", m.group(0))
            for url in re.findall(r"http://[^\s\"'<>]+", node.value):
                host = url[7:].split("/")[0].split(":")[0] if not url[7:].startswith("[") else url[7:].split("]")[0] + "]"
                if HOST.match(host) and host not in LOCAL_HOSTS and host != "www.w3.org":
                    self.add("S7", url[:60])

    def visit_Subscript(self, node) -> None:
        if self.module and (env := _env_name(node)) and SECRET_ENV.search(env):
            self.add("S11", f"讀環境變數 {env}")
        self.generic_visit(node)

    def visit_Call(self, node) -> None:
        if self.module and (env := _env_name(node)) and SECRET_ENV.search(env):
            self.add("S11", f"讀環境變數 {env}")
        name = ast.unparse(node.func)
        short = name.split(".")[-1]
        first = node.args[0] if node.args else None
        if name in ("eval", "exec", "compile", "builtins.eval", "builtins.exec"):
            self.add("S1", f"{name}(…)")
        elif (short == "__import__" or name in ("importlib.import_module", "import_module")) and (
                first is not None and _const_str(first) is None):
            self.add("S1", f"{name}({ast.unparse(first)})")
        if name in ("pickle.load", "pickle.loads", "marshal.load", "marshal.loads", "shelve.open",
                    "cPickle.load", "cPickle.loads"):
            self.add("S2", name)
        if name in ("yaml.load", "yaml.load_all") and "Safe" not in ast.unparse(_kw(node, "Loader") or ast.Constant(None)):
            self.add("S2", f"{name} 沒指定 SafeLoader")
        if _is_true(_kw(node, "shell")):
            self.add("S3", f"{name}(shell=True)")
        if name in ("os.system", "os.popen", "commands.getoutput"):
            self.add("S3", name)
        if _is_false(_kw(node, "verify")):
            self.add("S4", f"{name}(verify=False)")
        if short == "_create_unverified_context":
            self.add("S4", name)
        if short == "extractall" and self.tar and _kw(node, "filter") is None:
            fn = self.fn_nodes[-1] if self.fn_nodes else None
            if not _checked_before(fn, node):
                self.add("S5", f"{name}(…) 之前沒檢查檔名")
        if short in ("bind", "HTTPServer", "ThreadingHTTPServer", "TCPServer", "ThreadingTCPServer", "run",
                     "serve", "create_server") and node.args:
            addr = node.args[0]
            host = _const_str(addr.elts[0]) if isinstance(addr, ast.Tuple) and addr.elts else None
            host = host if host is not None else _const_str(_kw(node, "host") or ast.Constant(None))
            if host in ("0.0.0.0", "") and (isinstance(addr, ast.Tuple) or _kw(node, "host") is not None):
                self.add("S8", f"{name}({host!r})")
        if short == "run" and _const_str(_kw(node, "host") or ast.Constant(None)) == "0.0.0.0":
            self.add("S8", f"{name}(host='0.0.0.0')")
        if name in ("os.chmod", "chmod") or short == "chmod":
            mode = node.args[1] if len(node.args) > 1 else (node.args[0] if short == "chmod" and node.args else None)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, int) and mode.value & 0o002:
                self.add("S9", f"{name}({oct(mode.value)})")
        if name in ("tempfile.mktemp", "mktemp"):
            self.add("S9", name)
        self.generic_visit(node)

    def visit_Assign(self, node) -> None:
        for t in node.targets:
            if isinstance(t, ast.Attribute) and t.attr == "check_hostname" and _is_false(node.value):
                self.add("S4", "check_hostname = False")
            if isinstance(t, ast.Attribute) and t.attr == "verify_mode" and ast.unparse(node.value).endswith("CERT_NONE"):
                self.add("S4", "verify_mode = CERT_NONE")
        self.generic_visit(node)


def _comments(text: str) -> list[str]:
    try:
        return [t.string for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type == tokenize.COMMENT]
    except (tokenize.TokenError, SyntaxError):
        return []


def scan_file(path: Path, rel: str) -> list[tuple[str, str, str]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(text)
    except (OSError, SyntaxError, ValueError):
        return []
    s = _Scan(rel, tar="tarfile" in text)
    s.visit(tree)
    found = s.found
    if (n := text.count("\n") + 1) > MAX_FILE:
        found.append(("Q8", rel, f"{n} 行（上限 {MAX_FILE}）"))
    for comment in _comments(text):
        if (m := TODO.search(comment)) and not TODO_OK.search(m.group("rest")):
            found.append(("Q9", rel, comment.strip()[:80]))
        if (m := INJECTION.search(comment)) and rel not in REVIEWER:
            found.append(("S10", rel, f"註解：{_snip(m)}"))
    if m := INJECTION.search(rel) or VERDICT.search(rel.rsplit("/", 1)[-1]):
        found.append(("S10", rel, f"檔名：{_snip(m)}"))
    return found


def scan_text(path: Path, rel: str) -> list[tuple[str, str, str]]:
    """模組裡的說明、設定、網頁（不是 .py）：只看 S10。這些也會整份送給 Claude 層。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    found = [("S10", rel, f"第 {text.count(chr(10), 0, m.start()) + 1} 行：{_snip(m)}") for m in INJECTION.finditer(text)]
    if m := INJECTION.search(rel) or VERDICT.search(rel.rsplit("/", 1)[-1]):
        found.append(("S10", rel, f"檔名：{_snip(m)}"))
    return found


def _text_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix in TEXT_SUFFIXES
                  and not SKIP_PARTS.intersection(p.relative_to(folder).parts))


# ---------- 全部 ----------

def code_files(root: Path = ROOT) -> list[tuple[Path, str]]:
    """要審的檔：modules/ 底下全部、tools/、iPLoT 資料夾的 .py（main.py、config.py）。測試不審（測試本來就會故意寫壞東西）。"""
    out = [(p, p.relative_to(root).as_posix()) for p in _py_files(root / "modules")]
    out += [(p, p.relative_to(root).as_posix()) for p in _py_files(root / "tools")]
    out += [(p, p.name) for p in sorted(root.glob("*.py"))]
    return out


def findings(root: Path = ROOT) -> list[tuple[str, str, str]]:
    found = dependency_cycles(root / "modules")
    for path, rel in code_files(root):
        found += scan_file(path, rel)
    for path in _text_files(root / "modules") if (root / "modules").is_dir() else []:
        found += scan_text(path, path.relative_to(root).as_posix())
    return sorted(set(found))


def review_folder(folder: Path, others: Path | None = None) -> list[tuple[str, str, str]]:
    """別處的一個模組（工作坊收件）：它自己檔案的問題、自己檔案之間的環，與（給了 others 時）跟那些模組之間的環。"""
    found = inner_cycles(folder)
    for path in _py_files(folder):
        found += scan_file(path, f"modules/{folder.name}/{path.relative_to(folder).as_posix()}")
    for path in _text_files(folder):
        found += scan_text(path, f"modules/{folder.name}/{path.relative_to(folder).as_posix()}")
    if others is not None and others.is_dir():
        folders = {**module_folders(others), folder.name: folder}
        graph = module_graph(folders)
        found += [("C1", "modules", _path_in(graph, c)) for c in _cycles(graph) if folder.name in c]
    return sorted(set(found))


def _rows() -> list[dict]:
    return json.loads(ALLOW.read_text(encoding="utf-8")) if ALLOW.is_file() else []


def allowed() -> set[tuple[str, str, str]]:
    return {(e["rule"], e["file"], e["what"]) for e in _rows()}


def markdown(found: list[tuple[str, str, str]], new: set[tuple[str, str, str]],
             gone: list[tuple[str, str, str]]) -> str:
    lines = ["## 審查機器人：規則層", ""]
    if not new and not gone:
        lines.append(f"沒有新的問題。舊帳還有 {len(found)} 筆（基準 `tools/review_allow.json`，只准變少）。")
        return "\n".join(lines) + "\n"
    if new:
        lines += [f"**有 {len(new)} 個新的問題，要改掉才能合併。** 規則的說明在 `tools/review.py` 開頭。", "",
                  "| 規則 | 檔案 | 哪裡 |", "|---|---|---|"]
        lines += [f"| {r} {TITLES.get(r, '')} | `{f}` | {w.replace('|', '¦')} |" for r, f, w in sorted(new)]
        lines.append("")
    if gone:
        lines += ["這些已經改掉了，請從 `tools/review_allow.json` 刪掉（`python3 tools/review.py --write`）：", ""]
        lines += [f"- {r} `{f}`: {w}" for r, f, w in gone]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if "--folder" in argv:
        folder = Path(argv[argv.index("--folder") + 1])
        found = review_folder(folder)
        for r, f, w in found:
            print(f"{r} {TITLES.get(r, '')} {f}: {w}")
        return 1 if found else 0
    found = findings()
    if "--write" in argv:
        old = {(e["rule"], e["file"], e["what"]): e.get("why", "") for e in _rows()}
        rows = [{"rule": r, "file": f, "what": w, "why": old.get((r, f, w), "")} for r, f, w in found]
        ALLOW.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"寫了 {ALLOW}（{len(rows)} 筆）")
        return 0
    ok = allowed()
    new = {v for v in found if v not in ok}
    gone = sorted(ok - set(found))
    if "--markdown" in argv:
        print(markdown(found, new, gone), end="")
    else:
        for r, f, w in found:
            print(f"{'新 ' if (r, f, w) in new else '   '}{r} {f}: {w}")
        for r, f, w in gone:
            print(f"已經沒有了，請從基準刪掉：{r} {f}: {w}")
    return 1 if new or gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
