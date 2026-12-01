"""面板介面（D175；panel_api 2 拿掉 scope、all_modules、enter、back，加 top、children_of，D177）：面板（主控面板、互通的小視窗）拿到的是核心本身，只准用 docs/api.md「面板介面」那張表上的成員。
核心內部（_blobs、running、home、safe……）面板不准碰：碰了，核心一改面板就壞，而且沒有版本可以擋。"""

import ast
from pathlib import Path

import pytest

from core.core import Core

ROOT = Path(__file__).resolve().parents[1]
PANELS = ("主控面板", "互通")  # 提供 main、run.outside 的模組
PANEL_API = {"panel_api", "view", "config", "top", "children_of", "rescan", "press", "create", "action",
             "providers", "call", "each", "call_here", "describe", "report_internal", "spawner", "prefer"}


def _is_core(node: ast.expr) -> bool:
    """core、self.core、self._panel.core 這種：最後一段叫 core 的名字。"""
    return (isinstance(node, ast.Name) and node.id == "core") or (isinstance(node, ast.Attribute) and node.attr == "core")


def used(path: Path) -> dict[str, list[int]]:
    """path 裡對核心物件用了哪些成員：{成員: [行, …]}。"""
    found: dict[str, list[int]] = {}
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Attribute) and _is_core(node.value):
            found.setdefault(node.attr, []).append(node.lineno)
    return found


@pytest.mark.parametrize("panel", PANELS)
def test_panels_use_only_the_panel_api(panel):
    extra = {}
    for path in sorted((ROOT / "modules" / panel).glob("*.py")):
        for name, lines in used(path).items():
            if name not in PANEL_API:
                extra[f"{path.name}:{name}"] = lines
    assert extra == {}, f"面板只准用面板介面（docs/api.md，D175）：{extra}。要多一個，先加進表、文件，核心只加不減"


def test_the_scan_sees_what_the_web_panel_uses():
    """掃描本身沒壞：網頁面板確實用到按下、重掃、下一層有什麼。"""
    assert {"press", "rescan", "children_of", "view"} <= set(used(ROOT / "modules" / "主控面板" / "panel_web.py")) | set(
        used(ROOT / "modules" / "主控面板" / "iplot.py"))


def test_the_web_panel_refuses_an_older_core():
    """主控面板自己記在哪一層，要 panel_api 2 的 top、children_of；舊核心就丟出來，開機程式退到救援面板。"""
    import sys
    sys.path.insert(0, str(ROOT / "modules" / "主控面板"))
    try:
        import iplot as panel_module
        with pytest.raises(RuntimeError):
            panel_module.start(None, type("OldCore", (), {"panel_api": 1})())
    finally:
        sys.path.remove(str(ROOT / "modules" / "主控面板"))
        sys.modules.pop("iplot", None)


def test_every_member_of_the_panel_api_exists_and_is_documented():
    doc = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    section = doc[doc.index("## 面板介面"):]
    assert f"panel_api = {Core.panel_api}" in section
    for name in PANEL_API:
        assert f"core.{name}" in section, f"docs/api.md 的面板介面沒寫 core.{name}"
        assert name in ("view", "config", "panel_api", "spawner") or callable(getattr(Core, name, None)), name
