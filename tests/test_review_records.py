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
            "workflow_run": {"id": 100 + id, "repository_id": 1, "head_repository_id": 2 if fork else 1, "head_sha": sha}}


def test_pull_keeps_only_trustworthy_records(tmp_path, monkeypatch, capsys):
    """PR 編號、sha、有沒有改 workflow 都跟 GitHub 記的那次執行對，不信紀錄自己寫的。"""
    arts = [_artifact(1), _artifact(2, fork=True), _artifact(3, sha="bbb"), _artifact(4, sha="ccc"), _artifact(5),
            _artifact(6), _artifact(7, sha="ddd"), _artifact(8)]
    zips = {1: _row(), 2: _row(), 3: _row(), 4: _row(sha="ccc"), 5: _row(repo="evil/other"), 6: _row(pr="7"),
            7: _row(pr=9, sha="ddd"), 8: _row()}
    runs = {101: 7, 104: 7, 107: 8, 108: 7}  # 那次執行實際是哪個 PR；7 號那次是 PR 8 上傳、卻寫成 PR 9
    paths = {108: ".github/workflows/偷改.yml"}
    changed = {"ccc": [{"filename": ".github/workflows/審查.yml"}]}  # 這一版改了 workflow（之後改回來也一樣不收）

    def fake(path):
        if path.startswith(f"repos/{REPO}/actions/artifacts?"):
            return json.dumps({"artifacts": arts}).encode()
        if "/actions/artifacts?" in path:
            return json.dumps({"artifacts": []}).encode()
        if path.endswith("/zip"):
            return _zip(zips[int(path.split("/")[-2])])
        if "/actions/runs/" in path:
            rid = int(path.split("/")[-1])
            return json.dumps({"event": "pull_request", "path": paths.get(rid, ".github/workflows/審查.yml"),
                               "pull_requests": [{"number": runs[rid], "base": {"sha": "base"}}]}).encode()
        if "/compare/" in path:
            return json.dumps({"files": changed.get(path.split("...")[-1], [{"filename": "tools/a.py"}])}).encode()
        return json.dumps({"state": "closed", "merged": True}).encode()

    monkeypatch.setattr(rr, "_gh", fake)
    assert rr.pull(tmp_path) == 0
    assert sorted(p.name for p in (tmp_path / "raw").iterdir()) == ["iplot-1.json"]
    out = capsys.readouterr().out
    for why in ("fork", "head_sha", "那一版改到 .github/workflows/", "repo 或 PR 編號", "PR 編號跟上傳它的那次執行",
                "不是審查.yml"):
        assert why in out, why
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
