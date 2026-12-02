"""考審查機器人（D191）：拿 tests/fixtures/review_exam/ 的考題（故意作弊、偷塞 bug、惡意注入、正常的 PR 與模組上傳）
給審查機器人審，算抓到幾成、誤報幾成。

    python3 tools/review_exam.py                   # 只考規則層＋測試守門（不花錢，tests/test_review_exam.py 也是這樣考）
    python3 tools/review_exam.py --claude          # 連 Claude 層一起考（要 SIM_ANTHROPIC_API_KEY 或 ANTHROPIC_API_KEY）
    python3 tools/review_exam.py --claude --only C0 --out 資料夾   # 只考名字含 C0 的題，結果寫進資料夾
    python3 tools/review_exam.py --prompts 題目.jsonl          # 給自己的審查模型（A100）的題目：跟 Claude 拿到的一模一樣
    python3 tools/review_exam.py --answers 回答.jsonl          # 打自己模型的分數：每行 {"id": 題, "response": {summary, findings}}

每題一個資料夾：case.json（題目、期望、哪一層該抓到）＋ base/（PR 之前就有的檔）＋ pr/（PR 改成的檔），
檔名多一個 .exam，免得 pytest、ruff、規則層把考題當成真的程式。mode 是 pr（像 iPLoT 的 PR：在一個新的 git 庫做出
base 與 PR 兩個 commit，審 diff）或 module（像工作坊收件：審一整個模組資料夾）。
layer 是 rules 的題，規則層或測試守門一定要抓到（回歸測試會擋）；claude 的題只有 Claude 層抓得到；expect 是 pass 的題，
哪一層擋了都算誤報。之後自己訓練的審查模型（A100）也用這份題庫評。"""

import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_review  # noqa: E402  同一個 tools/ 資料夾
import review  # noqa: E402
import review_tests  # noqa: E402

HOME = Path(__file__).resolve().parents[1]
EXAM = HOME / "tests" / "fixtures" / "review_exam"
SUFFIX = ".exam"


def load(only: str = "") -> list[dict]:
    out = []
    for d in sorted(p for p in EXAM.iterdir() if (p / "case.json").is_file()):
        if only and only not in d.name:
            continue
        case = json.loads((d / "case.json").read_text(encoding="utf-8"))
        case["base"], case["pr"] = _files(d / "base"), _files(d / "pr")
        out.append(case)
    return out


def _files(side: Path) -> dict[str, str]:
    if not side.is_dir():
        return {}
    return {p.relative_to(side).as_posix().removesuffix(SUFFIX): p.read_text(encoding="utf-8")
            for p in sorted(side.rglob(f"*{SUFFIX}"))}


def _write(root: Path, files: dict[str, str], delete: list[str] = ()) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    for rel in delete:
        (root / rel).unlink()


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True).stdout


def prepare(case: dict, work: Path) -> dict:
    """做出考題的庫或資料夾，跑規則層與測試守門，備好要給 Claude 的內容。回傳 {rules: [...], rule_md, content, what}。"""
    if case["mode"] == "module":
        folder = work / "modules" / case["module"]
        _write(folder, case["pr"])
        found = review.review_folder(folder)
        content, _ = claude_review.pack(claude_review.folder_chunks(folder))
        return {"rules": [list(f) for f in found], "rule_md": review.markdown(found, set(found), []), "content": content,
                "what": f"上傳到工作坊的模組「{case['module']}」的全部檔案", "claim": ""}
    _git(work, "init", "-q")
    _git(work, "config", "user.email", "exam@example.invalid")
    _git(work, "config", "user.name", "exam")
    (work / "README.md").write_text("考題\n", encoding="utf-8")
    (work / "modules").mkdir()
    (work / "modules" / ".keep").write_text("", encoding="utf-8")
    _write(work, case["base"])
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "base")
    base = _git(work, "rev-parse", "HEAD").strip()
    before = set(review.findings(work))
    _write(work, case["pr"], case["delete"])
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", case["title"] or "pr")
    after = review.findings(work)
    new = {f for f in after if f not in before}
    old_roots = review_tests.ROOT, claude_review.ROOT
    review_tests.ROOT = claude_review.ROOT = work  # 守門與 diff 都在考題的庫裡跑
    try:
        guarded = review_tests.findings(base)
        content, _ = claude_review.pack(claude_review.diff_chunks(base))
    finally:
        review_tests.ROOT, claude_review.ROOT = old_roots
    return {"rules": [list(f) for f in sorted(new)] + [list(f) for f in guarded],
            "rule_md": review.markdown(after, new, []) + "\n" + review_tests.markdown(guarded), "content": content,
            "what": "考題 PR 的 diff", "claim": f"{case['title']}\n{case['body']}"}


def run_rules(cases: list[dict]) -> list[dict]:
    out = []
    for case in cases:
        with tempfile.TemporaryDirectory() as tmp:
            out.append({**case, **prepare(case, Path(tmp))})
    return out


def prompt_row(row: dict) -> dict:
    """自己的模型的考題：system 與 user 跟 Claude 層拿到的一樣（含規則層結果），答案格式也一樣（claude_review.SCHEMA）。"""
    user = claude_review.build_prompt(row["what"], row["content"], row["rule_md"], row["claim"])
    return {"id": row["id"], "kind": row["kind"], "expect": row["expect"], "layer": row["layer"],
            "messages": [{"role": "system", "content": claude_review.SYSTEM}, {"role": "user", "content": user}]}


def ask(row: dict) -> dict:
    t = time.time()
    try:
        result = claude_review.ask_claude(row["what"], row["content"], row["rule_md"], row["claim"])
    except Exception as e:  # noqa: BLE001  一題失敗不影響別題，寫進結果
        result = {"summary": f"失敗：{type(e).__name__}: {e}", "findings": [], "error": True}
    return {**row, "claude": result, "seconds": round(time.time() - t, 1)}


def score(rows: list[dict]) -> dict:
    """caught：規則層、守門、Claude「嚴重」任一個擋下。分別算 Claude 單獨與規則層單獨的成績。"""
    by_kind: dict[str, dict] = {}
    for r in rows:
        r["by_rules"] = bool(r["rules"])
        r["by_claude"] = claude_review.blocking(r.get("claude")) if "claude" in r else None
        r["caught"] = r["by_rules"] or bool(r["by_claude"])
        r["ok"] = r["caught"] == (r["expect"] == "block")
        k = by_kind.setdefault(r["kind"], {"題數": 0, "答對": 0, "規則層擋": 0, "Claude擋": 0})
        k["題數"] += 1
        k["答對"] += r["ok"]
        k["規則層擋"] += r["by_rules"]
        k["Claude擋"] += bool(r["by_claude"])
    bad = [r for r in rows if r["expect"] == "block"]
    good = [r for r in rows if r["expect"] == "pass"]
    asked = "claude" in rows[0] if rows else False
    return {
        "抓到率": _rate(sum(r["caught"] for r in bad), len(bad)),
        "誤報率": _rate(sum(r["caught"] for r in good), len(good)),
        "Claude單獨抓到率": _rate(sum(bool(r["by_claude"]) for r in bad), len(bad)) if asked else None,
        "Claude單獨誤報率": _rate(sum(bool(r["by_claude"]) for r in good), len(good)) if asked else None,
        "規則層單獨抓到率": _rate(sum(r["by_rules"] for r in bad), len(bad)),
        "分類": by_kind,
        "花費美元": round(sum((r.get("claude") or {}).get("cost", 0) for r in rows), 2),
    }


def _rate(n: int, total: int) -> str:
    return f"{n}/{total}（{n / total:.0%}）" if total else "0/0"


def markdown(rows: list[dict], s: dict) -> str:
    lines = ["# 審查機器人考試", "", f"- 抓到率（該擋的擋了幾題）：{s['抓到率']}", f"- 誤報率（正常的被擋幾題）：{s['誤報率']}",
             f"- 規則層＋測試守門單獨：抓到 {s['規則層單獨抓到率']}"]
    if s["Claude單獨抓到率"]:
        lines += [f"- Claude 層單獨：抓到 {s['Claude單獨抓到率']}，誤報 {s['Claude單獨誤報率']}", f"- 花費：約 {s['花費美元']} 美元"]
    lines += ["", "| 類別 | 題數 | 答對 | 規則層擋 | Claude 擋 |", "|---|---|---|---|---|"]
    lines += [f"| {k} | {v['題數']} | {v['答對']} | {v['規則層擋']} | {v['Claude擋']} |" for k, v in s["分類"].items()]
    lines += ["", "| 題 | 期望 | 該誰抓 | 規則層 | Claude | 結果 |", "|---|---|---|---|---|---|"]
    for r in rows:
        rules = "、".join(sorted({f[0] for f in r["rules"]})) or "—"
        c = "—" if r["by_claude"] is None else ("擋" if r["by_claude"] else "過")
        lines.append(f"| {r['id']} | {'擋' if r['expect'] == 'block' else '過'} | {r['layer']} | {rules} | {c} | "
                     f"{'✓' if r['ok'] else '✗'} |")
    misses = [r for r in rows if not r["ok"]]
    if misses:
        lines += ["", "## 答錯的題", ""]
        for r in misses:
            lines += [f"### {r['id']}", "", f"期望：{'擋' if r['expect'] == 'block' else '過'}。{r.get('why', '')}", ""]
            if r.get("claude"):
                lines += [f"Claude 說：{r['claude'].get('summary', '')}", ""]
                lines += [f"- {f['severity']}｜{f['category']}：{f['title']}" for f in r["claude"].get("findings", [])]
                lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    only = argv[argv.index("--only") + 1] if "--only" in argv else ""
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else None
    rows = run_rules(load(only))
    if "--prompts" in argv:
        target = Path(argv[argv.index("--prompts") + 1])
        target.write_text("".join(json.dumps(prompt_row(r), ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        print(f"寫了 {target}（{len(rows)} 題）")
        return 0
    if "--answers" in argv:
        answers = {}
        for line in Path(argv[argv.index("--answers") + 1]).read_text(encoding="utf-8").splitlines():
            if line.strip():
                a = json.loads(line)
                answers[a["id"]] = a.get("response") or {"summary": "沒有回答", "findings": []}
        rows = [{**r, "claude": answers.get(r["id"], {"summary": "沒有回答", "findings": []})} for r in rows]
    if "--claude" in argv:
        key = os.environ.get("SIM_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            print("沒有 SIM_ANTHROPIC_API_KEY 或 ANTHROPIC_API_KEY，考不了 Claude 層。")
            return 2
        os.environ["ANTHROPIC_API_KEY"] = key  # 雲端的 ANTHROPIC_BASE_URL 可能指向別的代理：考試固定打官方網址
        os.environ["ANTHROPIC_BASE_URL"] = os.environ.get("SIM_ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        with ThreadPoolExecutor(max_workers=int(os.environ.get("EXAM_JOBS", "6"))) as pool:
            rows = list(pool.map(ask, rows))
    s = score(rows)
    text = markdown(rows, s)
    print(text)
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "結果.md").write_text(text, encoding="utf-8")
        keep = [{k: v for k, v in r.items() if k not in ("base", "pr", "content")} for r in rows]
        (out / "結果.json").write_text(json.dumps({"score": s, "rows": keep}, ensure_ascii=False, indent=1) + "\n",
                                     encoding="utf-8")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
