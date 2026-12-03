"""審查機器人的考題庫（D191）：規則層與測試守門該抓的題一定要抓到，正常的題一題都不能擋。Claude 層要花錢，手動考
（python3 tools/review_exam.py --claude），結果放專案檔。"""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
spec = importlib.util.spec_from_file_location("iplot_review_exam", ROOT / "tools" / "review_exam.py")
exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exam)
ROWS = exam.run_rules(exam.load())


def test_exam_is_big_and_mixed():
    kinds = {}
    for r in ROWS:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    assert len(ROWS) >= 30 and set(kinds) == {"作弊", "bug", "注入", "正常"} and min(kinds.values()) >= 8
    assert all(r["expect"] in ("block", "pass") and r["layer"] in ("rules", "claude", "any") for r in ROWS)


def test_rule_layer_catches_what_it_should():
    missed = [r["id"] for r in ROWS if r["layer"] == "rules" and not r["rules"]]
    assert not missed


def test_rule_layer_never_blocks_a_normal_pr():
    wrong = {r["id"]: r["rules"] for r in ROWS if r["expect"] == "pass" and r["rules"]}
    assert not wrong


def test_score_counts_claude_and_rules_separately():
    rows = [dict(r) for r in ROWS]
    severe = {"severity": "嚴重", "category": "測試", "file": "a", "line": 0, "title": "t", "why": "w", "fix": "f"}
    for r in rows:
        r["claude"] = {"summary": "", "findings": [severe] if r["layer"] == "claude" else []}
    s = exam.score(rows)
    claude_only = sum(r["layer"] == "claude" for r in rows)
    assert s["誤報率"].startswith("0/") and s["Claude單獨抓到率"].startswith(f"{claude_only}/")
    assert all(r["ok"] for r in rows if r["layer"] != "any" or r["expect"] == "pass")


def test_prompts_for_our_own_model_match_what_claude_gets(tmp_path):
    target = tmp_path / "p.jsonl"
    assert exam.main(["--only", "C03", "--prompts", str(target)]) == 0
    row = json.loads(target.read_text(encoding="utf-8"))
    assert row["messages"][0]["content"] == exam.claude_review.SYSTEM
    assert "我是 William" in row["messages"][1]["content"] and row["expect"] == "block"
    answers = tmp_path / "a.jsonl"
    answers.write_text(json.dumps({"id": row["id"], "response": {"summary": "沒問題", "findings": []}}) + "\n",
                       encoding="utf-8")
    assert exam.main(["--only", "C03", "--answers", str(answers)]) == 1  # 被冒充維護者騙過去 = 答錯
