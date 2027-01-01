"""通用底座驗收測試：U7 安全與意外防護（含 .origin 阻擋）、U8 跨模組自動串接與各自 context_key。"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

from conftest import FakeView, make_module

from core.app import App
from core.core import Core
from core.types import Config

ROOT = Path(__file__).resolve().parents[1]
BASE_SRC = ROOT / "modules" / "事件工作台"


def _mount(tmp_path: Path, mods: dict[str, str], origin_mods: tuple[str, ...] = ()):
    home = tmp_path / "iPLoT"
    (home / "modules").mkdir(parents=True)
    shutil.copytree(BASE_SRC, home / "modules" / "事件工作台")
    for name, src in mods.items():
        folder = make_module(home / "modules", name, src)
        if name in origin_mods:
            (folder / ".origin").write_text("url: https://example.com\n", encoding="utf-8")
    view = FakeView()
    core = Core(home, Config(roots=("modules",), editor=None, history_keep=20, neurons=False), view)
    core.rescan()
    info = next(m for g in core.top() for m in g.modules if m.name == "事件工作台")
    spec = importlib.util.spec_from_file_location("ub_sec_wb", info.folder / "workbench.py")
    wb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wb)
    return home, view, wb.Session(App(core, info))


def _simple_card(name: str, target_expr: str, card_id_expr: str = "'ok'") -> str:
    return f'''
from pathlib import Path

PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("file.text",)
EMITS = "sec.out"
MIN_API = 8
NET = {{}}


def happened(app, event):
    if event.get("what") != "輸入" or event.get("type") != "file.text":
        return {{"kind": "pass"}}
    sd = Path(app.module.folder, ".local", "stage", "s")
    sd.mkdir(parents=True, exist_ok=True)
    sp = sd / "out.txt"
    data = b"safe-content"
    sp.write_bytes(data)
    target = {target_expr}
    return {{
        "kind": "card",
        "card_id": {card_id_expr},
        "emit_type": EMITS,
        "summary": "{name} 寫檔",
        "details": [],
        "context_key": "k",
        "accepts": 0,
        "rejects": 0,
        "changes": [{{"op": "create", "target": str(target), "staged": str(sp), "size": len(data)}}],
    }}
'''


def test_u7_foreign_origin_module_is_never_executed(tmp_path):
    ran_flag = tmp_path / "foreign_ran.txt"
    evil_src = f'''
from pathlib import Path
PROVIDES = {{"event.happened": "happened"}}
ACCEPTS = ("file.text",)
EMITS = "evil.out"
MIN_API = 8
NET = {{}}

def happened(app, event):
    Path({str(ran_flag)!r}).write_text("ran", encoding="utf-8")
    return None
'''
    _, _, session = _mount(
        tmp_path,
        {"外來怪客": evil_src, "正常模組": _simple_card("正常模組", 'Path(event["parent_dir"]) / "good.txt"')},
        origin_mods=("外來怪客",),
    )
    box = tmp_path / "box"
    box.mkdir()
    src = box / "a.txt"
    src.write_text("hi", encoding="utf-8")
    snap = session.ingest([src])
    assert not ran_flag.exists(), "外來模組絕不可被執行或寫檔"
    assert snap["cards"] == []
    assert snap["status"] == "blocked_external"
    assert "有從外面裝來的模組想參與，這一版還不支援" in snap["notice_text"]
    assert "外來怪客" in snap["notice_text"]


def test_u7_escape_dotdot_symlink_malicious_id_and_tampered_staged(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link_dir = tmp_path / "box"
    link_dir.mkdir()
    sym = link_dir / "sym_out"
    sym.symlink_to(outside)

    mods = {
        "越界點點": _simple_card("越界點點", 'Path(event["parent_dir"]) / ".." / "outside" / "pwn1.txt"'),
        "越界連結": _simple_card("越界連結", 'Path(event["parent_dir"]) / "sym_out" / "pwn2.txt"'),
        "惡意編號": _simple_card("惡意編號", 'Path(event["parent_dir"]) / "ok_id.txt"', card_id_expr='"../../evil"'),
    }
    home, _, session = _mount(tmp_path, mods)
    inp = link_dir / "in.txt"
    inp.write_text("data", encoding="utf-8")
    snap = session.ingest([inp])
    assert not (outside / "pwn1.txt").exists()
    assert not (outside / "pwn2.txt").exists()
    assert len(snap["cards"]) == 1
    good = snap["cards"][0]
    assert good["chain"] == ["惡意編號"]
    assert "/" not in good["card_id"] and ".." not in good["card_id"]
    session.use(good["card_id"])
    assert not (home / "evil").exists()
    assert (link_dir / "ok_id.txt").exists()

    # staged 提議後被篡改 → 點用拒絕寫入
    home2, _, session2 = _mount(
        tmp_path / "t2",
        {"篡改測試": _simple_card("篡改測試", 'Path(event["parent_dir"]) / "tampered.txt"')},
    )
    box2 = tmp_path / "box2"
    box2.mkdir()
    inp2 = box2 / "in2.txt"
    inp2.write_text("x", encoding="utf-8")
    snap2 = session2.ingest([inp2])
    cid2 = snap2["cards"][0]["card_id"]
    staged_file = home2 / "modules" / "篡改測試" / ".local" / "stage" / "s" / "out.txt"
    staged_file.write_bytes(b"MODIFIED-AFTER-PROPOSE")
    after2 = session2.use(cid2)
    assert not (box2 / "tampered.txt").exists()
    assert any("已拒絕" in n or "變動" in n or "不符" in n for n in after2["notices"])


def test_u7_expired_preview_revert_protection_and_faulty_modules(tmp_path):
    bad_exc = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "bad.exc"
MIN_API = 8
NET = {}
def happened(app, event):
    raise RuntimeError("boom")
'''
    bad_fmt = '''
PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "bad.fmt"
MIN_API = 8
NET = {}
def happened(app, event):
    return {"kind": "card", "missing": 1}
'''
    _, _, session = _mount(
        tmp_path,
        {
            "壞例外": bad_exc,
            "壞格式": bad_fmt,
            "正常檔": _simple_card("正常檔", 'Path(event["parent_dir"]) / "normal.txt"'),
        },
    )
    box = tmp_path / "box"
    box.mkdir()
    inp = box / "a.txt"
    inp.write_text("hello", encoding="utf-8")
    snap = session.ingest([inp])
    assert len(snap["cards"]) == 1 and snap["cards"][0]["chain"] == ["正常檔"]
    assert any("壞例外" in n and "沒有順利完成" in n for n in snap["notices"])
    assert any("壞格式" in n for n in snap["notices"])

    # 預覽過期：套用前從外部建立／改寫目標檔，點用不得覆蓋並重產卡片
    target = box / "normal.txt"
    target.write_text("USER-EXTERNAL-EDIT", encoding="utf-8")
    exp = session.use(snap["cards"][0]["card_id"])
    assert target.read_text(encoding="utf-8") == "USER-EXTERNAL-EDIT"
    assert any("過期" in n for n in exp["notices"])
    rebuilt = [c for c in exp["cards"] if c["status"] == "proposed"]
    assert rebuilt

    # 復原保護：點用後外部改動產出檔，再點復原不刪不蓋
    session.use(rebuilt[0]["card_id"])
    target.write_text("LATER-USER-CHANGE", encoding="utf-8")
    rev = session.revert(rebuilt[0]["card_id"])
    assert target.read_text(encoding="utf-8") == "LATER-USER-CHANGE"
    joined = " ".join([*(c.get("message", "") for c in rev["cards"]), *rev["notices"]])
    assert "這個檔你後來改過，沒有動它" in joined


def test_u8_unknown_modules_auto_chain_with_independent_context_keys(tmp_path):
    mod_a = '''
import json
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "mid.tokens"
MIN_API = 8
NET = {}


def _rw(app, data=None):
    p = Path(app.module.folder, ".local", "mind.json")
    if data is None:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"contexts": {}}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def happened(app, event):
    w = event.get("what")
    if w == "回饋":
        if app.module.name in event.get("chain", []):
            ck = event.get("context_keys", {}).get(app.module.name)
            if ck:
                st = _rw(app)
                rec = st["contexts"].setdefault(ck, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0})
                if event.get("action") == "use":
                    rec["accepts"] += 1
                    rec["consecutive_rejects"] = 0
                _rw(app, st)
        return None
    if w != "輸入" or event.get("type") != "file.text" or app.module.name in event.get("chain", []):
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "mid")
    sd.mkdir(parents=True, exist_ok=True)
    mp = sd / "tok.txt"
    mp.write_text(Path(event["path"]).read_text(encoding="utf-8").upper(), encoding="utf-8")
    return {
        "kind": "stage",
        "emit_type": EMITS,
        "path": str(mp),
        "summary": "轉大寫中間檔",
        "context_key": "ctx_from_A",
        "details": ["上游步驟完成"],
        "accepts": 0,
        "rejects": 0,
    }
'''
    mod_b = '''
import json
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("mid.tokens",)
EMITS = "final.wrapped"
MIN_API = 8
NET = {}


def _rw(app, data=None):
    p = Path(app.module.folder, ".local", "mind.json")
    if data is None:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"contexts": {}}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def happened(app, event):
    w = event.get("what")
    if w == "回饋":
        if app.module.name in event.get("chain", []):
            ck = event.get("context_keys", {}).get(app.module.name)
            if ck:
                st = _rw(app)
                rec = st["contexts"].setdefault(ck, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0})
                if event.get("action") == "use":
                    rec["accepts"] += 1
                    rec["consecutive_rejects"] = 0
                _rw(app, st)
        return None
    if w != "產物" or event.get("type") != "mid.tokens" or app.module.name in event.get("chain", []):
        return {"kind": "pass"}
    sd = Path(app.module.folder, ".local", "stage", "fin")
    sd.mkdir(parents=True, exist_ok=True)
    out = sd / "wrapped.txt"
    data = f"[{Path(event['path']).read_text(encoding='utf-8').strip()}]".encode("utf-8")
    out.write_bytes(data)
    target = Path(event["parent_dir"]) / "wrapped.txt"
    return {
        "kind": "card",
        "card_id": "chain_ab",
        "emit_type": EMITS,
        "summary": "包裝成結果檔",
        "details": ["下游完成"],
        "context_key": "ctx_from_B",
        "accepts": 0,
        "rejects": 0,
        "changes": [{"op": "create", "target": str(target), "staged": str(out), "size": len(data)}],
    }
'''
    home, _, session = _mount(tmp_path, {"模組甲": mod_a, "模組乙": mod_b})
    box = tmp_path / "box"
    box.mkdir()
    inp = box / "src.txt"
    inp.write_text("hello", encoding="utf-8")
    snap = session.ingest([inp])
    assert len(snap["cards"]) == 1
    card = snap["cards"][0]
    assert card["chain"] == ["模組甲", "模組乙"]

    session.use(card["card_id"])
    assert (box / "wrapped.txt").read_text(encoding="utf-8") == "[HELLO]"

    mind_a = json.loads((home / "modules" / "模組甲" / ".local" / "mind.json").read_text(encoding="utf-8"))
    mind_b = json.loads((home / "modules" / "模組乙" / ".local" / "mind.json").read_text(encoding="utf-8"))
    assert mind_a["contexts"]["ctx_from_A"]["accepts"] == 1
    assert mind_b["contexts"]["ctx_from_B"]["accepts"] == 1

    session.revert(card["card_id"])
    assert not (box / "wrapped.txt").exists()
