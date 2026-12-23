"""幻覺比例實驗的訓練集：同樣題數，「有幻覺的段」佔 100、80、60、40、20、0%，其他都一樣。

William 2026-12-23：「幻覺只是從人類的角度去看叫幻覺，實際上對於機器來說可能才是最優解」，要分六組比。
「有幻覺的段」：原樣（沒修）的段裡，有做了畫面上沒有的動作、在同一個畫面上連著做一模一樣的事、或送空程式碼
（判斷跟 repair.py 同一套），而且是模型自己造成的。「乾淨的段」：一步毛病都沒有的段。
只有環境造成的毛病（工作坊沒設來源、iPLoT 一直回同一句話）的段兩組都不放，不然曲線量到的是模擬器。以段為單位抽，同一段不拆開。
每組的 valid、test 跟來源一樣（test 只放原樣、審過的題，見 to_train.py），只換 train。

  python3 tools/simulate/to_train.py <原樣的 trace 資料夾…> --out SRC --bootstrap --valid-frac 0.05
  python3 tools/simulate/mix_halluc.py SRC <同樣那些 trace 資料夾…> --out OUT [--n 8000] [--seed 0]
OUT/h100、h080、…、h000 各有 train.jsonl、valid.jsonl、test.jsonl、mix.json（實際比例、題數、哪些段）。
"""

import argparse
import json
import random
import shutil
from pathlib import Path

import repair

RATIOS = (100, 80, 60, 40, 20, 0)


def read_runs(dirs: list[Path]) -> dict[str, list[dict]]:
    runs: dict[str, list[dict]] = {}
    for d in dirs:
        for line in (d / "trace.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                runs.setdefault(repair.run_key(r), []).append(r)
    return runs


def run_kinds(runs: dict[str, list[dict]]) -> dict[str, str]:
    """每一段原樣：有模型自己的毛病＝halluc；只有環境造成的（iPLoT 一直回同一句、人照著按）＝env，兩組都不放；
    一步都沒毛病＝clean。判斷在 repair.label。"""
    out = {}
    for k, rs in runs.items():
        rs.sort(key=lambda r: r.get("t", ""))
        who = {w for _, w in repair.label(rs) if w}
        out[k] = "halluc" if "model" in who else "env" if who else "clean"
    return out


def pools(src: Path, runs: dict[str, list[dict]]) -> dict[str, dict[str, list[str]]]:
    """train.jsonl 的每一行照它那一段分到 clean／halluc，回 {kind: {段: [行, …]}}。"""
    lines = (src / "train.jsonl").read_text(encoding="utf-8").splitlines()
    ids = json.loads((src / "manifest.json").read_text(encoding="utf-8"))["ids"]["train"]
    if len(ids) != len(lines):
        raise SystemExit(f"{src} 的 manifest 跟 train.jsonl 對不上（{len(ids)}／{len(lines)}）")
    kinds = run_kinds(runs)
    step_run = {r["id"]: k for k, rs in runs.items() for r in rs if "id" in r}
    by: dict[str, dict[str, list[str]]] = {"clean": {}, "halluc": {}, "env": {}}
    for i, line in zip(ids, lines, strict=True):
        run = step_run.get(i)
        if run is not None:  # 建議題（suggest）沒有對應的一步，不放進這個實驗
            by[kinds[run]].setdefault(run, []).append(line)
    return by


def take(pool: dict[str, list[str]], want: int, rng: random.Random) -> tuple[list[str], list[str]]:
    """整段整段抽，抽到題數夠為止（最後一段切掉多的，讓每組總題數完全一樣）。"""
    runs = sorted(pool)
    rng.shuffle(runs)
    rows, used = [], []
    for r in runs:
        if len(rows) >= want:
            break
        rows += pool[r]
        used.append(r)
    if len(rows) < want:
        raise SystemExit(f"題目不夠：要 {want}，只有 {len(rows)}；把 --n 調小或多產一點資料")
    return rows[:want], used


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src", type=Path, help="to_train.py 的輸出（原樣資料做的）")
    ap.add_argument("dirs", nargs="+", type=Path, help="做 src 用的那些 trace 資料夾")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, help="每組幾題；不給就用兩邊都夠的最大值")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    by = pools(a.src, read_runs(a.dirs))
    have = {k: sum(map(len, v.values())) for k, v in by.items()}
    n = a.n or min(have["clean"], have["halluc"])
    print(json.dumps({"clean_items": have["clean"], "halluc_items": have["halluc"], "n": n}, ensure_ascii=False))
    for ratio in RATIOS:
        rng = random.Random(a.seed)  # 每組同一個種子：比例一樣的部分抽到同樣的段
        h = round(n * ratio / 100)
        rows_h, runs_h = take(by["halluc"], h, rng) if h else ([], [])
        rows_c, runs_c = take(by["clean"], n - h, rng) if n - h else ([], [])
        rows = rows_h + rows_c
        random.Random(a.seed).shuffle(rows)
        out = a.out / f"h{ratio:03d}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "train.jsonl").write_text("".join(x + "\n" for x in rows), encoding="utf-8")
        for name in ("valid.jsonl", "test.jsonl"):
            if (a.src / name).exists():
                shutil.copy(a.src / name, out / name)
        (out / "mix.json").write_text(json.dumps({"ratio": ratio, "n": len(rows), "halluc": len(rows_h),
                                                   "clean": len(rows_c), "seed": a.seed, "runs_halluc": runs_h,
                                                   "runs_clean": runs_c}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")


if __name__ == "__main__":
    main()
