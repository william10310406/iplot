"""審查機器人的訓練紀錄（D191）：只收得到信得過的紀錄，同一版只留 GitHub 記的最後一次。"""
import importlib.util
import io
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("iplot_review_records", ROOT / "tools" / "review_records.py")
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)
REPO = "william10310406/iplot"


def _zip(row):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("record.json", json.dumps(row))
    return buf.getvalue()


def _row(pr=7, sha="aaa", time="2026-12-02T00:00:00+00:00", **extra):
    return {"repo": REPO, "pr": pr, "head_sha": sha, "time": time, "system": "S", "prompt": f"P{pr}{sha}",
            "response": {"summary": "s", "findings": []}, "blocking": False, **extra}


def _artifact(id, sha="aaa", fork=False, created="2026-12-02T01:00:00Z"):
    return {"id": id, "name": f"review-record-7-{id}-1", "expired": False, "created_at": created,
            "workflow_run": {"repository_id": 1, "head_repository_id": 2 if fork else 1, "head_sha": sha}}


def test_pull_keeps_only_trustworthy_records(tmp_path, monkeypatch, capsys):
    arts = [_artifact(1), _artifact(2, fork=True), _artifact(3, sha="bbb"), _artifact(4), _artifact(5), _artifact(6)]
    zips = {1: _zip(_row()), 2: _zip(_row()), 3: _zip(_row()), 4: _zip(_row(pr=8)),
            5: _zip(_row(repo="evil/other")), 6: _zip(_row(pr="7"))}
    files = {7: [{"filename": "tools/a.py"}], 8: [{"filename": ".github/workflows/審查.yml"}]}

    def fake(path):
        if path.startswith(f"repos/{REPO}/actions/artifacts?"):
            return json.dumps({"artifacts": arts}).encode()
        if "/actions/artifacts?" in path:
            return json.dumps({"artifacts": []}).encode()
        if path.endswith("/zip"):
            return zips[int(path.split("/")[-2])]
        if "/files?" in path:
            return json.dumps(files[int(path.split("/")[4])]).encode()
        return json.dumps({"state": "closed", "merged": True}).encode()

    monkeypatch.setattr(rr, "_gh", fake)
    assert rr.pull(tmp_path) == 0
    kept = sorted(p.name for p in (tmp_path / "raw").iterdir())
    assert kept == ["iplot-1.json"]
    out = capsys.readouterr().out
    assert "fork" in out and "head_sha" in out and ".github/workflows/" in out and "對不上" in out
    assert json.loads((tmp_path / "merged.json").read_text())[f"{REPO}#7"] is True
    rr.pull(tmp_path)  # 收過的不再下載
    assert "收了 0 筆新的紀錄" in capsys.readouterr().out


def test_to_messages_keeps_the_last_upload_not_the_time_a_record_claims():
    old = {**_row(time="2099-01-01T00:00:00+00:00", response={"summary": "假的", "findings": []}),
           "source": {"artifact": 1, "created_at": "2026-12-02T01:00:00Z"}}
    new = {**_row(), "source": {"artifact": 2, "created_at": "2026-12-02T02:00:00Z"}}
    other = {**_row(sha="bbb"), "source": {"artifact": 3, "created_at": "2026-12-02T00:30:00Z"}}
    rows = rr.to_messages([old, new, other], {f"{REPO}#7": True})
    assert len(rows) == 2
    first = next(r for r in rows if r["meta"]["head_sha"] == "aaa")
    assert json.loads(first["messages"][2]["content"])["summary"] == "s"
    assert [m["role"] for m in first["messages"]] == ["system", "user", "assistant"]
    assert first["meta"]["merged"] is True
