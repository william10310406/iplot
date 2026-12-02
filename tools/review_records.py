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


def pull(folder: Path) -> int:
    raw = folder / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    new = 0
    for repo in REPOS:
        for a in artifacts(repo):
            target = raw / f"{repo.split('/')[1]}-{a['id']}.json"
            if target.exists():
                continue
            with zipfile.ZipFile(io.BytesIO(_gh(f"repos/{repo}/actions/artifacts/{a['id']}/zip"))) as z:
                if "record.json" not in z.namelist():
                    continue
                target.write_bytes(z.read("record.json"))
            new += 1
    merged = refresh_merged(folder)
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
    for r in sorted(rows, key=lambda r: r["time"]):
        latest[(r["repo"], r["pr"], r["head_sha"])] = r
    out = []
    for r in latest.values():
        answer = json.dumps(r["response"], ensure_ascii=False)
        out.append({"messages": [{"role": "system", "content": r["system"]}, {"role": "user", "content": r["prompt"]},
                                 {"role": "assistant", "content": answer}],
                    "meta": {"repo": r["repo"], "pr": r["pr"], "head_sha": r["head_sha"], "blocking": r["blocking"],
                             "approved": r.get("approved"), "merged": merged.get(f"{r['repo']}#{r['pr']}")}})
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
