import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "modules" / "核心"  # 1.0 起核心是一個模組（D167）
CORE = KERNEL / "core"
CJK = re.compile(r"[一-鿿]")
FORBIDDEN = ("subprocess", "sys.platform", "os.name", "startfile", "ctypes")


def test_bottom_layer_never_imports_tkinter():
    code = ("import sys; sys.modules['tkinter']=None; import core.types, core.text, core.meta, "
            "core.scan, core.errors, core.runner, core.history, core.create, "
            "core.app, core.core")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=KERNEL)
    assert r.returncode == 0, r.stderr


def test_core_has_no_os_code():
    """碰作業系統的事放 modules/作業系統，核心連字都不能出現（含註解、docstring 與新模組的範本：
    0.5.1 的範本回到 0.5.0，不再帶「互通」那一小段，所以不再有例外）。
    唯一的例外：core/worker.py 用 subprocess 開工作程序（D161）。開程序是「執行」本身，不分平台，只用 sys.executable。
    core/guard.py 的 ROUTE、SYMBOL、FORK、NATIVE_LOAD 這四個賦值列出要擋的事件名與模組名（D196：從工作坊裝來的模組另開程序、直接叫系統底層會繞過守門）；
    只有那四個賦值的字串可以出現（同一行後面接的程式照樣比），檔裡別的地方照樣不行。guard.py 的 fd_path 問 fd 在哪要碰 /proc、/dev/fd、fcntl（沒有禁字，登記在 exceptions.json 的 D196）。"""
    for p in sorted(CORE.glob("*.py")):
        src = p.read_text(encoding="utf-8")
        if p.name == "guard.py":
            src = _without_event_names(src)
        for word in FORBIDDEN:
            if p.name == "worker.py" and word == "subprocess":
                continue
            # 若有誤判（例如某個識別字剛好含 os.name），改用 re 加字界，不要放寬清單
            assert word not in src, f"core/{p.name} 出現 {word}"


def _without_event_names(src):
    """拿掉 guard.py 頂層 ROUTE、SYMBOL、FORK、NATIVE_LOAD 這四個賦值本身（只有值是字串常數才算）；同一行後面接的別的程式照樣比對（審查 PR #55 第十輪）。"""
    import ast
    tree = ast.parse(src)
    cut = [n for n in tree.body if isinstance(n, ast.Assign) and [getattr(t, "id", None) for t in n.targets] in (["ROUTE"], ["SYMBOL"], ["FORK"], ["NATIVE_LOAD"])
           and all(isinstance(c, ast.Constant) and isinstance(c.value, str) for c in ast.walk(n.value) if not isinstance(c, (ast.Tuple, ast.Load)))]
    assert len(cut) == 4, "guard.py 的 ROUTE、SYMBOL、FORK、NATIVE_LOAD 要是只放字串的頂層賦值"
    for node in sorted(cut, key=lambda n: n.lineno, reverse=True):
        src = src.replace(ast.get_source_segment(src, node), "", 1)
    return src


def test_event_names_exemption_does_not_cover_code_on_the_same_line():
    src = 'ROUTE = ("os.system", "subprocess.Popen"); import subprocess\nSYMBOL = "ctypes.dlsym"\nFORK = "_posixsubprocess"\nNATIVE_LOAD = ("ctypes.dlopen",)\n'
    assert "subprocess" in _without_event_names(src) and "ctypes" not in _without_event_names(src)


def test_actions_module_is_gone():
    assert not (CORE / "actions.py").exists()


def _string_constants(path):
    """path 裡不是 docstring 的字串常數。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def test_no_chinese_string_constants_outside_text():
    """D32：畫面文字都在 core/text.py；core/ 其他檔、ui/*.py、ui/start.py 的字串常數沒有中文（註解與 docstring 不算）。
    凍結的開機程式 main.py 是例外：它要在核心壞掉時也說得出那兩句話（D167）。"""
    files = [p for p in CORE.glob("*.py") if p.name != "text.py"] + list((KERNEL / "ui").glob("*.py"))
    for p in sorted(files + [KERNEL / "ui" / "start.py"]):
        found = [s for s in _string_constants(p) if CJK.search(s)]
        assert not found, f"{p.relative_to(ROOT)} 有中文字串常數：{found}"


def test_core_never_imports_webview():
    """只有面板與「頁面」模組可以用 lib/ 裡的 pywebview；core/ 一行都不能 import 它。"""
    for p in sorted(CORE.glob("*.py")):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n.split(".")[0] in ("webview", "ui") for n in names), f"core/{p.name} import 了 {names}"


# 面板本體（「主控面板」裡的 index.html、app.js、style.css，D162）：前端沒有自動測試，這裡只釘住它跟 Python 那一頭對得上

UI = ROOT / "modules" / "主控面板"
PAGE = ("index.html", "app.js", "style.css")
JS_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)


def _page(name):
    assert (UI / name).exists(), f"主控面板/{name} 還沒有"
    return (UI / name).read_text(encoding="utf-8")


def test_ui_has_no_external_urls():
    """零外部資源：沒有 CDN、沒有網路字型、沒有函式庫，不需要網路。"""
    for name in PAGE:
        text = _page(name)
        for word in ("http://", "https://", "@import", "url(//"):
            assert word not in text, f"主控面板/{name} 出現 {word}"


def test_app_js_has_no_chinese_outside_comments():
    """畫面文字由 Python 整份送進去（iplot.init），app.js 只用 key；註解可以是中文。"""
    code = JS_COMMENT.sub("", _page("app.js"))
    assert not CJK.search(code), CJK.findall(code)


def test_app_js_uses_only_text_keys_that_exist():
    from panel_text import T
    used = set(re.findall(r"\bT\.([a-z_]+)\b", JS_COMMENT.sub("", _page("app.js"))))
    assert used and used <= set(T), used - set(T)
    assert {"menu_run", "menu_enter", "menu_edit", "menu_reveal", "menu_terminal", "menu_add_child", "add_tile",
            "ask_name", "bad_name", "empty_group", "status_hint", "open_file", "details", "hide_details",
            "report_issue", "ok", "cancel"} <= used


def test_app_js_calls_exactly_the_bridge_methods():
    """頁面呼叫的 pywebview.api.<方法> 都是 Bridge 有的；Bridge 的方法（state 除外）頁面也都用到。"""
    from panel_web import Bridge
    bridge = {n for n in vars(Bridge) if not n.startswith("_")}
    called = set(re.findall(r"\bapi\(\)\.(\w+)\(", JS_COMMENT.sub("", _page("app.js"))))
    assert called <= bridge, called - bridge
    assert bridge - called <= {"state"}, bridge - called


def test_app_js_defines_every_entry_python_calls():
    """panel_web.py 用 evaluate_js 呼叫的 iplot.<名字>，app.js 都有定義，而且沒有多的。"""
    web = (UI / "panel_web.py").read_text(encoding="utf-8")
    called = set(re.findall(r"self\._(?:js|dialog)\(\"(\w+)\"", web))
    defined = set(re.findall(r"^iplot\.(\w+) = ", _page("app.js"), re.M))
    assert called == defined == {"init", "show", "log", "report", "ask", "confirm", "offer", "busy", "menu", "signal"}


def test_index_html_loads_style_then_custom_css_then_script():
    """custom.css 在 style.css 之後載入，使用者的覆寫才蓋得過去；JS 全在 app.js，HTML 裡沒有行內的事件處理。"""
    html = _page("index.html")
    style, custom, script = (html.index(s) for s in ('href="style.css"', 'href="../../custom.css"', 'src="app.js"'))
    assert style < custom < script
    assert not re.search(r"\son\w+\s*=", html) and not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not CJK.search(re.sub(r"<!--.*?-->", "", html, flags=re.S)), "index.html 的文字也由 Python 送進去（註解除外）"


def test_style_css_keeps_colors_in_the_variables_at_the_top():
    """style.css 開頭是色彩與尺寸的變數；其餘只用變數，改顏色只改那一段。"""
    css = _page("style.css")
    code = [line.strip() for line in JS_COMMENT.sub("", css).splitlines() if line.strip()]
    assert code[0].startswith(":root"), code[0]
    literal = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\((?!var)")
    stray = [line for line in code if literal.search(line) and not line.startswith("--")]
    assert not stray, stray
    assert "prefers-color-scheme: dark" in css


def test_app_js_gives_the_here_group_a_plus_even_when_its_folder_is_missing():
    """modules/ 被刪掉時「這一層」有 note，仍要有 ＋（create 會建立它）；其他讀不到的根目錄照舊不給。"""
    code = JS_COMMENT.sub("", _page("app.js"))
    assert 'g.note == null || g.level === "here"' in code
