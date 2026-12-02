"""審查機器人的訓練紀錄（D191）：把 GitHub Actions 上的紀錄收進外接 SSD，轉成訓練資料，讓自己的審查模型在 A100 學 Claude 怎麼守門。

    python3 tools/review_records.py pull            # 在 Mac 上跑（要 gh 已登入）：下載還沒收過的紀錄，補上「最後有沒有合併」
    python3 tools/review_records.py train --out 檔   # 轉成 MLX-LM／train_torch 用的 messages jsonl（同一版只留最後一次）

紀錄放在 IPLOT_DATA（預設 /Volumes/剪輯素材/iplot-data）的 review-records/：raw/ 每次審查一份原始紀錄，merged.json 是 PR 合併狀態的快取。
SSD 沒接上就停下來說一聲，不會改寫到內建硬碟。

陪跑規則：自己的模型只能在旁邊審、留紀錄與分數，不准擋合併；要接進審查流程前，先在 tests/fixtures/review_exam/ 的考題上
跟 Claude 比（tools/review_exam.py --prompts 產題目、--answers 打分數）。"""

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

REPOS = ("william10310406/iplot", "william10310406/iplot-modules")
PREFIX = "review-record-"


def data_dir() -> Path:
    root = Path(os.environ.get("IPLOT_DATA", "/Volumes/剪輯素材/iplot-data"))
    if not root.is_dir():
        raise SystemExit(f"找不到 {root}：外接 SSD「剪輯素材」沒接上？接上再跑一次，或用 IPLOT_DATA 指到別的資料夾。")
    return root / "review-records"


def _gh(path: str) -> bytes:
    return subprocess.run(["gh", "api", path], capture_output=True, check=True).stdout


def artifacts(repo: str) -> list[dict]:
    out = []
    for page in range(1, 51):
        rows = json.loads(_gh(f"repos/{repo}/actions/artifacts?per_page=100&page={page}"))["artifacts"]
        out += [a for a in rows if a["name"].startswith(PREFIX) and not a["expired"]]
        if len(rows) < 100:
            break
    return out


def touches_workflows(repo: str, base: str, head: str) -> bool:
    """那一版（base...head）改到 .github/workflows/：那次跑的 workflow 是 PR 自己寫的，上傳的紀錄可能是假的。
    看的是上傳紀錄那一次的 head，不是 PR 最後的樣子（先改 workflow 上傳假紀錄、再改回來也抓得到）。"""
    files = json.loads(_gh(f"repos/{repo}/compare/{base}...{head}")).get("files") or []
    return len(files) >= 300 or any(f["filename"].startswith(".github/workflows/") for f in files)  # 300 是上限：看不完當有


def check(repo: str, artifact: dict, row: dict, cache: dict) -> str:
    """收不收這筆紀錄；不收回原因，收回空字串（D191）。審查.yml 在 pull_request 跑的是 PR 那一份，紀錄裡寫的
    PR 編號、sha 都不能信，一律跟 GitHub 記的那次執行對：不是 fork、是審查.yml 跑的、PR 編號和 head_sha 一樣、
    那一版沒改到 workflow。"""
    run = artifact.get("workflow_run") or {}
    if run.get("head_repository_id") != run.get("repository_id") or not run.get("repository_id"):
        return "fork 來的 PR"
    if row.get("repo") != repo or type(row.get("pr")) is not int:
        return "紀錄裡的 repo 或 PR 編號對不上"
    if not run.get("head_sha") or row.get("head_sha") != run["head_sha"]:
        return "紀錄的 head_sha 跟上傳它的那次執行對不上"
    info = json.loads(_gh(f"repos/{repo}/actions/runs/{run['id']}"))
    if info.get("event") != "pull_request" or not str(info.get("path", "")).startswith(".github/workflows/審查.yml"):
        return "不是審查.yml 在 PR 上跑的"
    prs = {p["number"]: p for p in info.get("pull_requests") or []}
    if row["pr"] not in prs:
        return "紀錄裡的 PR 編號跟上傳它的那次執行對不上"
    key = (repo, prs[row["pr"]]["base"]["sha"], run["head_sha"])
    if key not in cache:
        cache[key] = touches_workflows(*key)
    return "那一版改到 .github/workflows/，那次的 workflow 是 PR 自己寫的" if cache[key] else ""


def pull(folder: Path) -> int:
    raw = folder / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    new, refused, cache = 0, [], {}
    for repo in REPOS:
        for a in artifacts(repo):
            target = raw / f"{repo.split('/')[1]}-{a['id']}.json"
            if target.exists():
                continue
            with zipfile.ZipFile(io.BytesIO(_gh(f"repos/{repo}/actions/artifacts/{a['id']}/zip"))) as z:
                if "record.json" not in z.namelist():
                    continue
                row = json.loads(z.read("record.json"))
            if why := check(repo, a, row, cache):
                refused.append(f"{repo} artifact {a['id']}：{why}")
                continue
            row["source"] = {"artifact": a["id"], "created_at": a["created_at"]}  # 排先後用這個，不用紀錄自己寫的時間
            target.write_text(json.dumps(row, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            new += 1
    merged = refresh_merged(folder)
    for line in refused:
        print(f"不收：{line}")
    print(f"收了 {new} 筆新的紀錄，共 {len(list(raw.glob('*.json')))} 筆；已合併的 PR {sum(1 for v in merged.values() if v)} 個。")
    return 0


def refresh_merged(folder: Path) -> dict[str, bool | None]:
    """每個 PR 最後有沒有合併：合併了、關掉了都定下來；還開著的記 None，下次再問。"""
    cache_file = folder / "merged.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.is_file() else {}
    for r in load(folder):
        key = f"{r['repo']}#{r['pr']}"
        if cache.get(key) is not None:
            continue
        pr = json.loads(_gh(f"repos/{r['repo']}/pulls/{r['pr']}"))
        cache[key] = bool(pr.get("merged")) if pr.get("state") == "closed" else None
    cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return cache


def load(folder: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((folder / "raw").glob("*.json"))]


def to_messages(rows: list[dict], merged: dict) -> list[dict]:
    """同一個 PR 的同一版（head_sha）只留最後一次審查（標籤重跑會審好幾次）。assistant 是 Claude 回的 JSON。"""
    latest = {}
    for r in sorted(rows, key=lambda r: r["source"]["created_at"]):  # GitHub 記的上傳時間；紀錄自己的 time 是 PR 能改的
        latest[(r["repo"], r["pr"], r["head_sha"])] = r
    out = []
    for r in latest.values():
        answer = json.dumps(r["response"], ensure_ascii=False)
        out.append({"messages": [{"role": "system", "content": r["system"]}, {"role": "user", "content": r["prompt"]},
                                 {"role": "assistant", "content": answer}],
                    "meta": {"repo": r["repo"], "pr": r["pr"], "head_sha": r["head_sha"], "blocking": r["blocking"],
                             "overridden": r.get("overridden"), "merged": merged.get(f"{r['repo']}#{r['pr']}")}})
    return out


def main(argv: list[str]) -> int:
    folder = data_dir()
    if argv[:1] == ["pull"]:
        return pull(folder)
    if argv[:1] == ["train"]:
        out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else folder / "train.jsonl"
        merged_file = folder / "merged.json"
        merged = json.loads(merged_file.read_text(encoding="utf-8")) if merged_file.is_file() else {}
        rows = to_messages(load(folder), merged)
        out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        print(f"寫了 {out}（{len(rows)} 筆）")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
