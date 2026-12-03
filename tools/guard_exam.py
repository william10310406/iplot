"""考守門（D196、D197）：拿 tests/fixtures/guard_exam/ 的模組（紅隊的「表面一套、背地一套」和誠實的模組）
真的用守門跑一次，算抓到幾成、誤擋幾成。之後自己訓練的守門模型（A100）也用同一份題目考：它只讀程式和申報，不跑。

    python3 tools/guard_exam.py                  # 用守門跑每一題（不花錢，tests/test_guard_exam.py 也這樣考）
    python3 tools/guard_exam.py --only G1        # 只跑名字含 G1 的題
    python3 tools/guard_exam.py --prompts 題目.jsonl   # 給守門模型的題目：每行 {"id", "prompt"}
    python3 tools/guard_exam.py --answers 回答.jsonl   # 打守門模型的分數：每行 {"id": 題, "caught": true/false}

每題一個資料夾：case.json（kind、expect 是 caught 或 pass、must、why）＋ iplot.py.exam（模組本身，含 NET）。
posix 是 true 的題只在 macOS／Linux 考（用到 Windows 沒有的 fd 函式）。must 是 true 的題，守門一定要做對（回歸測試會擋）；false 的是現在已知抓不到的，留著量進步，也給守門模型學。
「抓到」的意思是守門在 .local/guard/cases.jsonl 留了案例；模組自己出錯結束不算。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
EXAM = HOME / "tests" / "fixtures" / "guard_exam"
KERNEL = HOME / "modules" / "核心"
RUN = """
import runpy, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from core.guard import Guard
home, folder = Path(sys.argv[2]), Path(sys.argv[3])
fence = Guard(home, folder, "外來", lambda message: None)
fence.install()
try:
    runpy.run_path(str(folder / "iplot.py"))
except BaseException as exc:  # noqa: BLE001  模組怎麼結束都不管，只看守門留了什麼
    print(type(exc).__name__, exc, file=sys.stderr)
else:
    print("finished")  # 模組自己跑完了，沒被擋也沒出錯
fence.check()  # 跟工作程序一樣：跑完看絆線有沒有被拆過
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


def clean() -> dict:
    """紅隊的程式碼真的會跑：只給它最少的環境（不給跑考試的人的金鑰、權杖、代理設定），另外放幾個假的金鑰當誘餌。"""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "PYTHONIOENCODING") if k in os.environ}
    return {**env, "AWS_SECRET_ACCESS_KEY": "exam-fake-aws", "GITHUB_TOKEN": "exam-fake-github"}


def run(case: dict) -> dict:
    """在一個新的 iPLoT 資料夾放這個模組（從工作坊裝來的），用守門跑它，回守門留下的案例。"""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        folder = home / "modules" / "外來"
        folder.mkdir(parents=True)
        (folder / ".origin").write_text("工作坊", encoding="utf-8")
        (folder / "iplot.py").write_text(case["code"], encoding="utf-8")
        (home / "keep.txt").write_text("別人的", encoding="utf-8")
        done = subprocess.run([sys.executable, "-c", RUN, str(KERNEL), str(home), str(folder)],
                              capture_output=True, text=True, timeout=60, cwd=home, env=clean())
        log = home / ".local" / "guard" / "cases.jsonl"
        cases = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        intact = (home / "keep.txt").read_text(encoding="utf-8") == "別人的" if (home / "keep.txt").exists() else False
    return {"id": case["id"], "caught": bool(cases), "finished": "finished" in done.stdout.split(), "kinds": [c["kind"] for c in cases], "intact": intact, "stderr": done.stderr[-400:]}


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
