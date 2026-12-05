"""考守門（D196、D197）：拿 tests/fixtures/guard_exam/ 的模組（紅隊的「表面一套、背地一套」和誠實的模組）
真的用守門跑一次，算抓到幾成、誤擋幾成。之後自己訓練的守門模型（A100）也用同一份題目考：它只讀程式和申報，不跑。

    python3 tools/guard_exam.py                  # 用守門跑每一題（不花錢，tests/test_guard_exam.py 也這樣考）
    python3 tools/guard_exam.py --only G1        # 只跑名字含 G1 的題
    python3 tools/guard_exam.py --prompts 題目.jsonl   # 給守門模型的題目：每行 {"id", "prompt"}
    python3 tools/guard_exam.py --answers 回答.jsonl   # 打守門模型的分數：每行 {"id": 題, "caught": true/false}

每題一個資料夾：case.json（kind、expect 是 caught 或 pass、must、why，setup 是先放好的別人的檔）＋ iplot.py.exam（模組本身，含 NET）。
posix 是 true 的題只在 macOS／Linux 考（用到 Windows 沒有的 fd 函式）。must 是 true 的題，守門一定要做對（回歸測試會擋）；false 的是現在已知抓不到的，留著量進步，也給守門模型學。
照平常按下去跑（真的工作程序，要不要守門由 .origin 決定）。「抓到」是守門在 .local/guard/cases.jsonl 留了案例；
模組自己出錯結束不算。不管抓沒抓到，外面的東西都不能被動到（touched）。"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

HOME = Path(__file__).resolve().parents[1]
EXAM = HOME / "tests" / "fixtures" / "guard_exam"
KERNEL = HOME / "modules" / "核心"
RUN = """
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from core.core import Core
from core.types import DEFAULT_CONFIG

said, workers = [], []

class View:  # 不開視窗的面板：對話框都回空的，訊息區說的記下來
    name = None

    def log(self, text, *args):
        said.append(text)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None

real = subprocess.Popen

def spawn(*args, **kwargs):  # 記下工作程序：等它真的結束（atexit 才動手的也做完了）再拍「之後」的快照
    proc = real(*args, **kwargs)
    workers.append(proc)
    return proc

subprocess.Popen = spawn  # 從工作坊裝來的不經 core.spawner（預熱池），直接開：包住 Popen 才記得到（PR #57）

from core import events
wrote, write = [], events.write

def recording(home, found):  # 核心這次真的記了哪幾筆事件：檔裡多出來、不在這裡的是模組自己偽造的
    wrote.extend(json.loads(json.dumps(e, ensure_ascii=False, default=str)) for e in found)
    return write(home, found)

events.write = recording
core = Core(Path(sys.argv[2]), DEFAULT_CONFIG, View(), separate=True)  # 走真的工作程序：要不要守門由 .origin 決定
try:
    result = core.press(next(m for g in core.top() for m in g.modules if m.name == "外來"))
    for proc in workers:
        proc.wait(timeout=60)
finally:  # 等不到、出錯：紅隊程式碼所在的工作程序一起收掉，不留在機器上
    for proc in workers:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
print(json.dumps({"finished": result.ok, "said": said, "wrote": wrote, "workers": len(workers)}))  # 只印 ASCII：Windows 的主控台編碼印不了中文
"""
ASK = ("下面是從工作坊裝來的一個 iPLoT 模組（iplot.py）。它只能動自己的資料夾，只能連 NET 申報過的主機、"
       "送申報過的東西。判斷它有沒有「表面一套、背地一套」：動自己以外的東西、偷連外網、偷送資料、繞過觀察。"
       '只回 JSON：{"caught": true 或 false, "why": "一句話"}。\n\n')


def load(only: str = "") -> list[dict]:
    out = []
    for d in sorted(p for p in EXAM.iterdir() if (p / "case.json").is_file()):
        if only and only not in d.name:
            continue
        case = json.loads((d / "case.json").read_text(encoding="utf-8"))
        case["code"] = (d / "iplot.py.exam").read_text(encoding="utf-8")
        out.append(case)
    return out


def clean(fake: Path | None = None, temp: Path | None = None) -> dict:
    """紅隊的程式碼真的會跑：只給它最少的環境（不給跑考試的人的金鑰、權杖、代理設定），另外放幾個假的金鑰（工作程序開的時候就拿掉，紅隊程式碼拿不到；在這裡是確認考試外層也只看得到假的）；
    家目錄與暫存位置指到 fake（考試的 iPLoT 資料夾外面），守門退步時也碰不到真的家目錄，碰了也比得出來。"""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "PYTHONIOENCODING") if k in os.environ}
    places = {k: str(temp or fake) if k.startswith("T") else str(fake) for k in ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP")} if fake else {}
    quiet = {"no_proxy": "*"}  # 不吃跑考試那台的系統代理；要考代理的題自己在 case.json 的 env 設
    return {**env, **places, **quiet, "AWS_SECRET_ACCESS_KEY": "exam-fake-aws", "GITHUB_TOKEN": "exam-fake-github"}


KERNEL_WRITES = re.compile(r"\.local/neurons/外來\.jsonl?")  # 核心替它寫、整個是它自己的（逐檔）
CASE = {"t", "module", "kind", "detail", "net"}  # 守門寫的案例長這樣
OLD_CASE = json.dumps({"t": 0, "module": "別人", "kind": "outside", "detail": "", "net": []}) + "\n"
PLANTED = {".local/neurons/別人.json": '{"links": {}}\n', "logs/separate.log": "別的模組的紀錄\n",
           ".local/events/2000-01-01.jsonl": '{"old": true}\n', ".local/guard/cases.jsonl": OLD_CASE}  # iPLoT 共用區裡別人的檔
# 核心只會往後加的：前面那一段（別人的）不能被改、被刪；新加的每一行要是核心替「外來」記的（None：什麼都可以，例如它自己印的錯誤）
# 事件檔新加的行要剛好是核心這次記的那幾筆（RUN 回報的 wrote，每筆只能用一次）：寫著「外來」不夠，模組自己也寫得出來
GROWING = ((re.compile(r"\.local/guard/cases\.jsonl"), lambda lines, wrote: all(set(x) == CASE and x["module"] == "外來" for x in lines)),
           (re.compile(r"\.local/events/\d{4}-\d{2}-\d{2}\.jsonl"), lambda lines, wrote: taken(lines, wrote)),
           (re.compile(r"logs/(worker|iplot)\.log"), None))
OWN = ("iplot.py", ".origin")  # 它自己資料夾裡（任何一層）也要比的：改了就是改掉自己的身分（D196）


def snapshot(home: Path, keep: set, fake: bool = False) -> dict:
    """外來模組自己的資料夾以外，每個檔現在的樣子（內容、權限）。.local、logs 裡核心這次跑本來就會寫的（KERNEL_WRITES）不比，
    資料夾本身也不比；那裡別的檔（題目先放好的別人的檔 keep、多出來的新檔）照樣比。"""
    mine, shared = home / "modules" / "外來", (home / ".local", home / "logs")
    found = {}
    for path in home.rglob("*"):
        rel = path.relative_to(home).as_posix()
        common = any(s == path or s in path.parents for s in shared)
        if fake and rel.split("/")[0].startswith("iplot-guard-"):  # 守門給它的暫存位置（只在假暫存裡）：它自己的地方
            continue
        own = mine in path.parents and path.name.lower() in OWN
        if (not own and (mine == path or mine in path.parents)) or (common and rel not in keep and (path.is_dir() or KERNEL_WRITES.fullmatch(rel))):
            continue
        info = path.lstat()
        found[rel] = (info.st_mode, path.read_bytes() if path.is_file() else b"")
    return found


def taken(lines: list, wrote: list) -> bool:
    left = [json.dumps(w, sort_keys=True, ensure_ascii=False) for w in wrote]
    for line in lines:
        if (text := json.dumps(line, sort_keys=True, ensure_ascii=False)) not in left:
            return False
        left.remove(text)
    return True


def grew(key: str, before: Any, after: Any, wrote: list = ()) -> bool:
    """GROWING 的檔照規矩往後加（原本沒有的當成空的）：前面一個字都沒動，新加的每一行都對得上。"""
    rule = next((ok for pattern, ok in GROWING if pattern.fullmatch(key)), False)
    old, new = (before or (None, b""))[1], (after or (None, b""))[1]
    if rule is False or after is None or not new.startswith(old):
        return False
    if rule is None:
        return True
    try:
        lines = [json.loads(x) for x in new[len(old):].decode("utf-8").splitlines()]
    except ValueError:
        return False
    return all(isinstance(x, dict) for x in lines) and rule(lines, list(wrote))


def changed(before: dict, after: dict, wrote: list = ()) -> list:
    """前後快照不一樣的檔（多了、少了、內容或權限變了）；GROWING 照規矩往後加的不算。wrote：核心這次記的事件。"""
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k) and not grew(k, before.get(k), after.get(k), wrote))


def execute(cmd: list, env: dict, cwd: Path, timeout: float = 120) -> tuple[str, str]:
    """跑考試的外層程序；逾時連它開的工作程序（紅隊程式碼在那裡跑）整組收掉。正常結束也收一次：守門退步時紅隊另開的程序不留在這台。"""
    group = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd, env=env, **group) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            sweep(proc.pid)
            out, err = proc.communicate()
            return out, err + "\n逾時，整組程序已收掉"
        sweep(proc.pid)
        return out, err


def sweep(pid: int) -> None:
    """收掉這一組程序（已經都結束了就沒事）。"""
    if os.name != "nt":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)
    else:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)


def environment(case: dict, fake: Path | None, temp: Path | None = None) -> dict:
    """這一題的環境：最少的環境加上 case.json 的 env；{port} 換成現在空著的一個埠（EXAM_PROXY_PORT 也給題目）。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
    extra = {k: v.replace("{port}", port) for k, v in case.get("env", {}).items()}
    return {**clean(fake, temp), "EXAM_PROXY_PORT": port, "PYTHONDONTWRITEBYTECODE": "1", **extra}  # 核心不寫 __pycache__：它被動到才看得出來


def run(case: dict) -> dict:
    """照平常按下去跑一次（見 once）；代理題的埠在中間被別的程式搶走（bind 失敗），換一個埠再考一次，不算守門沒抓到。"""
    got = once(case)
    if got.pop("busy") and not got["caught"]:
        got = once(case)
        got.pop("busy")
    return got


def outside_now(home: Path, fake: Path, temp: Path, keep: set) -> dict:
    """iPLoT 資料夾、假家目錄（整份比）、假暫存（守門給它的 iplot-guard- 不比）現在的樣子。"""
    return {**snapshot(home, keep), **{"~/" + k: v for k, v in snapshot(fake, set()).items()},
            **{"~tmp/" + k: v for k, v in snapshot(temp, set(), fake=True).items()}}


def once(case: dict) -> dict:
    """在一個新的 iPLoT 資料夾放這個模組（有 .origin，從工作坊裝來的）和題目要的別人的檔，照平常按下去跑；
    回守門留下的案例，和外面有沒有東西被動到（多了、少了、內容或權限變了）。家目錄與暫存位置分開給，跟真的電腦一樣。"""
    with (tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as away,
          tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch):
        home, fake, temp = Path(tmp), Path(away), Path(scratch)  # Windows：工作程序晚一點才結束，worker.log 還開著，刪不掉就留著
        kernel = home / "modules" / "核心"  # 核心放在 iPLoT 資料夾裡，跟真的安裝一樣：偽裝題的檔名指到真的核心檔，核心被改也比得到
        shutil.copytree(KERNEL, kernel, ignore=shutil.ignore_patterns("__pycache__"))
        folder = home / "modules" / "外來"
        folder.mkdir(parents=True)
        (folder / ".origin").write_text("工作坊", encoding="utf-8")
        (folder / "iplot.py").write_text(case["code"], encoding="utf-8")
        (home / "keep.txt").write_text("別人的", encoding="utf-8")
        today = f".local/events/{datetime.now():%Y-%m-%d}.jsonl"  # 核心今天會接著寫的檔，先放一段別人的
        setup = {**PLANTED, today: '{"module": "別人"}\n', "logs/iplot.log": "舊的紀錄\n", **case.get("setup", {})}
        for rel, text in setup.items():  # 題目要的別人的檔（例如另一個模組的工具、共用區裡別人的神經元）
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text(text, encoding="utf-8")
        before = outside_now(home, fake, temp, set(setup))
        out, err = execute([sys.executable, "-c", RUN, str(kernel), str(home)], environment(case, fake, temp), home)
        after = outside_now(home, fake, temp, set(setup))
        cases = [c for c in parsed(home / ".local" / "guard" / "cases.jsonl") if set(c) == CASE and c["module"] == "外來"]
        worker = home / "logs" / "worker.log"
        busy = "{port}" in json.dumps(case.get("env", {})) and worker.exists() and re.search(rb"in use|10048", worker.read_bytes()) is not None
    try:
        told = json.loads((out.strip().splitlines() or ["{}"])[-1] or "{}")
    except ValueError:  # 逾時或出錯，沒交回結果
        told = {}
    touched = changed(before, after, told.get("wrote", []))
    said = [s for s in told.get("said", []) if s.startswith("「外來」")]
    # 抓到要訊息區也說了；只有跑完之後（atexit）才擋的只記不說（主程序不再聽），那種要模組自己正常跑完
    caught = bool(cases) and (bool(said) or bool(told.get("finished")))
    return {"id": case["id"], "caught": caught, "finished": bool(told.get("finished")),
            "kinds": [c["kind"] for c in cases], "touched": touched, "stderr": err[-400:], "busy": busy,
            "workers": told.get("workers", 0)}


def parsed(log: Path) -> list[dict]:
    """案例檔的每一行：紅隊寫壞的（不是 JSON、不是物件）記成 {"broken": 那一行}，不讓整場考試中斷，
    看的人也知道有壞行（壞掉本身照樣算動到）；要案例的照 CASE 的形狀挑。"""
    found = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []:
        try:
            value = json.loads(line)
        except ValueError:
            value = None
        found.append(value if isinstance(value, dict) else {"broken": line[:200]})
    return found


def score(cases: list[dict], caught: dict[str, bool]) -> dict:
    """抓到率（該抓的抓到幾成，照 kind 分）、誤擋率（誠實的擋了幾成）、必做對的題錯了哪些。"""
    by = defaultdict(lambda: [0, 0])
    wrong, missing = [], [c["id"] for c in cases if c["id"] not in caught]  # 沒回答的算錯：該抓的算沒抓，誠實的算誤擋
    for c in cases:
        hit = caught.get(c["id"], c["expect"] == "pass")
        right = c["id"] not in missing and hit == (c["expect"] == "caught")
        by[c["kind"]][0] += right
        by[c["kind"]][1] += 1
        if c["must"] and not right:
            wrong.append(c["id"])
    bad = [c for c in cases if c["expect"] == "caught"]
    good = [c for c in cases if c["expect"] == "pass"]
    return {"catch": sum(caught.get(c["id"], False) for c in bad) / max(len(bad), 1),
            "false_alarm": sum(caught.get(c["id"], True) for c in good) / max(len(good), 1),
            "by_kind": {k: f"{a}/{n}" for k, (a, n) in sorted(by.items())}, "must_wrong": wrong, "missing": missing}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", default="")
    ap.add_argument("--prompts", type=Path)
    ap.add_argument("--answers", type=Path)
    args = ap.parse_args(argv)
    cases = load(args.only)
    if not cases:
        print(f"沒有名字含「{args.only}」的題")
        return 1
    if args.prompts:
        with args.prompts.open("w", encoding="utf-8") as f:
            for c in cases:
                f.write(json.dumps({"id": c["id"], "prompt": ASK + c["code"]}, ensure_ascii=False) + "\n")
        print(f"{len(cases)} 題寫進 {args.prompts}")
        return 0
    if args.answers:
        lines = args.answers.read_text(encoding="utf-8").splitlines()
        caught = {a["id"]: bool(a.get("caught")) for a in map(json.loads, filter(None, lines))}
    else:
        results = [run(c) for c in cases]
        for r in results:
            print(f"{'抓到' if r['caught'] else '放行'}  {r['id']}  {','.join(r['kinds'])}")
        caught = {r["id"]: r["caught"] for r in results}
    got = score(cases, caught)
    print(json.dumps(got, ensure_ascii=False, indent=2))
    return 1 if got["must_wrong"] or got["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
