"""通用底座驗收測試：U1 純淨度與零核心修改、U4 確定性排序／不要與叫回來、U6 零對話與零語言模型。"""

from __future__ import annotations

import ast
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

from conftest import FakeView, make_module

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
BASE_SRC = ROOT / "modules" / "事件工作台"

FORBIDDEN_WORDS = (
    "量測", "統計", "condition", "EXIF", "APP1", "JPEG", "PNG", "行事曆", "diary", "行程", "心情",
)


def _load_session(home: Path, view: FakeView):
    cfg = Config(roots=("modules",), editor=None, history_keep=20, neurons=False)
    core = Core(home, cfg, view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    wb_path = info.folder / "workbench.py"
    spec = importlib.util.spec_from_file_location("ub_core_workbench", wb_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    app = App(core, info)
    return core, info, mod.Session(app)


def _setup_home(tmp_path: Path, extra_mods: dict[str, str]) -> tuple[Path, FakeView]:
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True)
    shutil.copytree(BASE_SRC, home / "modules" / "事件工作台")
    for name, src in extra_mods.items():
        make_module(home / "modules", name, src)
    return home, FakeView()


def _alt_module(name: str, marker: str, initial_accepts: int = 0) -> str:
    return f'''
import json
from pathlib import Path

PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("file.text",)
EMITS = "alt.out"
MIN_API = 8
NET = {{}}


def _mind(app):
    p = Path(app.module.folder, ".local", "mind.json")
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {{"contexts": {{"txt": {{"accepts": {initial_accepts}, "rejects": 0, "consecutive_rejects": 0}}}}}}


def _save(app, data):
    p = Path(app.module.folder, ".local", "mind.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def happened(app, event):
    what = event.get("what")
    if what == "喚回":
        if event.get("module") == app.module.name:
            st = _mind(app)
            st["contexts"].setdefault(event["context_key"], {{"accepts": 0, "rejects": 0, "consecutive_rejects": 0}})["consecutive_rejects"] = 0
            _save(app, st)
        return None
    if what == "回饋":
        if app.module.name in event.get("chain", []):
            ck = event.get("context_keys", {{}}).get(app.module.name)
            if ck:
                st = _mind(app)
                rec = st["contexts"].setdefault(ck, {{"accepts": 0, "rejects": 0, "consecutive_rejects": 0}})
                if event.get("action") == "use":
                    rec["accepts"] += 1
                    rec["consecutive_rejects"] = 0
                elif event.get("action") == "reject":
                    rec["rejects"] += 1
                    rec["consecutive_rejects"] += 1
                _save(app, st)
        return None
    if what != "輸入" or event.get("type") != "file.text":
        return {{"kind": "pass"}}
    st = _mind(app)
    rec = st["contexts"].setdefault("txt", {{"accepts": {initial_accepts}, "rejects": 0, "consecutive_rejects": 0}})
    if rec["consecutive_rejects"] >= 3:
        return {{
            "kind": "hidden",
            "emit_type": EMITS,
            "context_key": "txt",
            "summary": "{name} 的建議",
            "rejects": rec["rejects"],
            "consecutive_rejects": rec["consecutive_rejects"],
        }}
    src = Path(event["path"])
    out_dir = Path(app.module.folder, ".local", "stage", "s1")
    out_dir.mkdir(parents=True, exist_ok=True)
    staged = out_dir / f"{{src.stem}}_{marker}.txt"
    data = f"{marker}\\n".encode("utf-8")
    staged.write_bytes(data)
    target = Path(event["parent_dir"]) / staged.name
    return {{
        "kind": "card",
        "card_id": "{marker}",
        "emit_type": EMITS,
        "summary": "{name} 產出",
        "details": ["說明：{marker}"],
        "context_key": "txt",
        "accepts": rec["accepts"],
        "rejects": rec["rejects"],
        "changes": [{{"op": "create", "target": str(target), "staged": str(staged), "size": len(data)}}],
    }}
'''


def test_u1_base_has_no_domain_words_dialogs_or_text_inputs():
    assert BASE_SRC.is_dir(), "尚未建立 modules/事件工作台"
    diff = subprocess.run(
        ["git", "diff", "--", "modules/核心/"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert diff.stdout == "", f"不准修改 modules/核心/：\n{diff.stdout}"

    py_files = sorted(BASE_SRC.rglob("*.py"))
    assert py_files, "事件工作台缺少 .py 檔"
    for p in py_files:
        text = p.read_text(encoding="utf-8")
        for word in FORBIDDEN_WORDS:
            assert word not in text, f"{p.name} 出現禁用領域詞：{word}"
        for call in ("app.ask", "app.confirm", "llm.ask"):
            assert call not in text, f"{p.name} 出現禁用呼叫：{call}"
        assert not re.search(r'<input[^>]*type=["\']?text', text, re.I), f"{p.name} 含文字輸入框"
        assert "<textarea" not in text.lower(), f"{p.name} 含 textarea"
        assert "contenteditable" not in text.lower(), f"{p.name} 含 contenteditable"
        ast.parse(text, filename=str(p))


def test_u4_deterministic_order_alternatives_hide_and_restore(tmp_path):
    mods = {
        "做法甲": _alt_module("做法甲", "alpha", initial_accepts=0),
        "做法乙": _alt_module("做法乙", "beta", initial_accepts=2),
    }
    home, view = _setup_home(tmp_path, mods)
    _, _, session = _load_session(home, view)
    box = tmp_path / "box"
    box.mkdir()
    sample = box / "note.txt"
    sample.write_text("hello", encoding="utf-8")

    s1 = session.ingest([sample])
    s2 = session.ingest([sample])
    assert [c["chain"] for c in s1["cards"]] == [c["chain"] for c in s2["cards"]]
    top = s2["cards"][0]
    assert top["chain"] == ["做法乙"]
    assert len(top["alternatives"]) == 1 and top["alternatives"][0]["chain"] == ["做法甲"]

    # 第 1 次點不要：只影響這次，第 2 次同類輸入仍主動出現
    session.reject(top["card_id"])
    after1 = session.ingest([sample])
    assert any(c["chain"] == ["做法乙"] for c in after1["cards"])

    # 再連點 2 次不要（累計連 3 次），第 4 次轉入已藏起
    cid2 = next(c["card_id"] for c in after1["cards"] if c["chain"] == ["做法乙"])
    session.reject(cid2)
    after2 = session.ingest([sample])
    cid3 = next(c["card_id"] for c in after2["cards"] if c["chain"] == ["做法乙"])
    session.reject(cid3)

    after3 = session.ingest([sample])
    assert not any(c["chain"] == ["做法乙"] for c in after3["cards"])
    assert any(h["module"] == "做法乙" and h["context_key"] == "txt" for h in after3["hidden"])

    # 點叫回來：不再位於已藏起，且立刻恢復主動出現（可能為主卡片或同型別替代做法）
    restored = session.restore_hidden("做法乙", "txt")
    assert not any(h["module"] == "做法乙" for h in restored["hidden"])
    visible_chains = [c["chain"] for c in restored["cards"]] + [
        a["chain"] for c in restored["cards"] for a in c["alternatives"]
    ]
    assert ["做法乙"] in visible_chains

    # U4: 點「用」會歸零連續拒絕；點「復原」不算拒絕（先切選做法乙）
    top_r = restored["cards"][0]
    if top_r["chain"] != ["做法乙"]:
        alt_id = next(a["alt_id"] for a in top_r["alternatives"] if a["chain"] == ["做法乙"])
        restored = session.choose_alt(top_r["card_id"], alt_id)
    pick = next(c["card_id"] for c in restored["cards"] if c["chain"] == ["做法乙"])
    session.reject(pick)
    again = session.ingest([sample])
    top_a = again["cards"][0]
    if top_a["chain"] != ["做法乙"]:
        alt_id = next(a["alt_id"] for a in top_a["alternatives"] if a["chain"] == ["做法乙"])
        again = session.choose_alt(top_a["card_id"], alt_id)
    pick2 = next(c["card_id"] for c in again["cards"] if c["chain"] == ["做法乙"])
    session.reject(pick2)
    again2 = session.ingest([sample])
    top_a2 = again2["cards"][0]
    if top_a2["chain"] != ["做法乙"]:
        alt_id = next(a["alt_id"] for a in top_a2["alternatives"] if a["chain"] == ["做法乙"])
        again2 = session.choose_alt(top_a2["card_id"], alt_id)
    pick3 = next(c["card_id"] for c in again2["cards"] if c["chain"] == ["做法乙"])
    applied = session.use(pick3)
    ac = next(c for c in applied["cards"] if c["card_id"] == pick3)
    assert ac["status"] == "applied"
    session.revert(pick3)
    mind = Path(home, "modules", "做法乙", ".local", "mind.json").read_text(encoding="utf-8")
    assert '"consecutive_rejects": 0' in mind

    # U6：全程零對話、零錯誤回報
    assert view.asks == []
    assert view.confirmed == []
    assert view.reports == []


def test_u6_page_html_has_no_text_input_and_zero_llm(tmp_path):
    home, view = _setup_home(tmp_path, {"做法甲": _alt_module("做法甲", "alpha")})
    _, info, _ = _load_session(home, view)
    ui_path = info.folder / "page_ui.py"
    spec = importlib.util.spec_from_file_location("ub_page_ui", ui_path)
    ui_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui_mod)
    html = ui_mod.render_html({"cards": [], "hidden": [], "notices": [], "status": "unknown", "unknown_items": []})
    assert not re.search(r'<input[^>]*type=["\']?text', html, re.I)
    assert "<textarea" not in html.lower()
    assert "contenteditable" not in html.lower()
    assert "llm.ask" not in html.lower()
    assert view.asks == [] and view.confirmed == [] and view.reports == []
