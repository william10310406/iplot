"""長跑循環：在 A100 上一輪一輪「生新資料 → 訓練 → 固定評測 → 比冠軍好才換」，可以連續跑好幾週。

    setsid nohup python3 tools/simulate/loop.py loop.json > loop.log 2>&1 < /dev/null &

loop.json（路徑都相對於 root）：
    {"root": "/root/notebooks/iplot", "repo": "repo", "python": "python3",
     "frozen_test": "data/2026-12-01d/test.jsonl",       # 每一輪都用這份評測，分數才能比
     "data_dirs": ["sim/*", "inbox/*"],                   # 模擬紀錄：本機產生的放 sim/，雲端用 Claude 產生、Mac 同步來的放 inbox/
     "to_train_args": ["--bootstrap", "--reviewed", "review/reviewed-claude.jsonl", "--labels", "review/labels.jsonl"],
     "base_model": "Qwen/Qwen2.5-1.5B-Instruct", "train_args": ["--epochs", "2"],
     "sim": {"server": ["vllm", "serve", "Qwen/Qwen2.5-7B-Instruct-AWQ", "--port", "8000", "--gpu-memory-utilization", "0.85"],
             "model": "Qwen/Qwen2.5-7B-Instruct-AWQ", "runs": 2, "steps": 30, "jobs": 8},
     "max_train": 20000, "min_gain": 0.01, "patience": 3, "max_cycles": 60}

每一輪：
1. 模擬：開本機模型伺服器（不花 API），用 LocalBrain 跑一批，關掉伺服器（GPU 要留給訓練）。
   品質門檻：這批能用的步數不到一半（亂回、解析失敗）就整批不進訓練。
2. 建資料：所有紀錄一起過 to_train.py（規矩照舊：合成上限、test 隔離），訓練題太多就只留最新的 max_train 題，
   test 換成 frozen_test，每一輪考同一份。
3. 訓練＋評分（train_torch.py、eval.py、module_probs.py）。
4. 下一步題的「動作＋目標都對」比冠軍高 min_gain 以上才換冠軍（champion.json）；連續 patience 輪沒進步就停，寫下原因。
每一輪的結果追加在 status.jsonl，給每天的回報讀。
"""

from __future__ import annotations

import argparse
import glob
import json
import random
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path


def sh(cmd: list[str], log: Path, cwd: Path) -> None:
    """跑一個步驟；輸出接到這一輪的 log，失敗就丟出來（不吞錯）。"""
    with log.open("a", encoding="utf-8") as f:
        f.write(f"\n$ {' '.join(cmd)}\n")
        f.flush()
        subprocess.run(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, check=True)


def wait_server(url: str, proc: subprocess.Popen, timeout: int = 900) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            raise RuntimeError(f"模型伺服器一開就結束了（代碼 {proc.returncode}），看 server.log")
        try:
            with urllib.request.urlopen(url + "/models", timeout=5):  # noqa: S310  只連本機
                return
        except OSError:
            time.sleep(10)
    raise RuntimeError("模型伺服器 15 分鐘內沒起來，看 server.log")


def usable_share(out: Path) -> float:
    """這批模擬有多少步是能拿去訓練的（不是解析失敗的替代動作）。"""
    rows = [json.loads(x) for x in (out / "trace.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    good = [r for r in rows if isinstance(r.get("action"), dict) and not r["action"].get("fallback")]
    return len(good) / len(rows) if rows else 0.0


def simulate(cfg: dict, root: Path, cyc: Path) -> dict:
    s = cfg["sim"]
    out = root / "sim" / cyc.name
    url = "http://127.0.0.1:8000/v1"
    with (cyc / "server.log").open("w", encoding="utf-8") as f:
        proc = subprocess.Popen(s["server"], stdout=f, stderr=subprocess.STDOUT, cwd=root)
    try:
        wait_server(url, proc)
        sh([cfg["python"], "tools/simulate/sim.py", "--brain", "local", "--model", s["model"], "--out", str(out),
            "--runs", str(s["runs"]), "--steps", str(s["steps"]), "--jobs", str(s["jobs"])], cyc / "run.log", root / cfg["repo"])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
    share = usable_share(out)
    if share < 0.5:
        out.rename(out.with_name(out.name + "-rejected"))
    return {"sim_dir": str(out), "usable_share": round(share, 3), "accepted": share >= 0.5}


def build(cfg: dict, root: Path, cyc: Path) -> dict:
    dirs = sorted({d for pat in cfg["data_dirs"] for d in glob.glob(str(root / pat))
                   if Path(d, "trace.jsonl").exists() and not d.endswith("-rejected")})
    data = cyc / "data"
    sh([cfg["python"], "tools/simulate/to_train.py", *dirs, "--out", str(data),
        *[str(root / x) if x.endswith((".jsonl", ".txt")) else x for x in cfg.get("to_train_args", [])]],
       cyc / "run.log", root / cfg["repo"])
    train = (data / "train.jsonl").read_text(encoding="utf-8").splitlines()
    if len(train) > cfg["max_train"]:  # 太多就留最新的（同一個 run 的題在檔案裡是連續的，留後面的）
        train = train[-cfg["max_train"]:]
        random.Random(0).shuffle(train)
        (data / "train.jsonl").write_text("\n".join(train) + "\n", encoding="utf-8")
    (data / "test.jsonl").write_text((root / cfg["frozen_test"]).read_text(encoding="utf-8"), encoding="utf-8")
    return {"dirs": len(dirs), "train": len(train)}


def train_and_score(cfg: dict, root: Path, cyc: Path) -> dict:
    repo, py, m = root / cfg["repo"], cfg["python"], cfg["base_model"]
    sh([py, "tools/simulate/train_torch.py", str(cyc / "data"), "--model", m, "--out", str(cyc / "model"),
        *cfg.get("train_args", [])], cyc / "run.log", repo)
    best = str(cyc / "model" / "best")
    q4 = ["--4bit"] if "--4bit" in cfg.get("train_args", []) else []
    with (cyc / "score.json").open("w", encoding="utf-8") as f:
        subprocess.run([py, "tools/simulate/eval.py", str(cyc / "data"), "--hf-model", m, "--adapter", best,
                        "--save-pred", str(cyc / "pred.jsonl"), *q4], cwd=repo, stdout=f,
                       stderr=(cyc / "eval.log").open("w"), check=True)
    sh([py, "tools/simulate/module_probs.py", str(cyc / "data"), "--hf-model", m, "--adapter", best,
        "--out", str(cyc / "module_probs.jsonl"), *q4], cyc / "run.log", repo)
    return json.loads((cyc / "score.json").read_text(encoding="utf-8"))


def cycle(cfg: dict, root: Path, n: int, champ: dict) -> dict:
    cyc = root / "cycles" / datetime.now().strftime("%Y%m%d-%H%M")
    cyc.mkdir(parents=True)
    rec = {"cycle": n, "dir": str(cyc), "start": datetime.now().isoformat(timespec="minutes")}
    if cfg.get("sim"):
        rec["sim"] = simulate(cfg, root, cyc)
    rec["data"] = build(cfg, root, cyc)
    score = train_and_score(cfg, root, cyc)
    rec["score"] = score
    acc = score["next"]["model"]["do_and_target_acc"]
    rec["champion_before"] = champ.get("acc")
    rec["promoted"] = acc >= (champ.get("acc") or 0) + cfg["min_gain"]
    rec["end"] = datetime.now().isoformat(timespec="minutes")
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("config", type=Path)
    a = ap.parse_args(argv)
    cfg = json.loads(a.config.read_text(encoding="utf-8"))
    root = Path(cfg["root"])
    champ_file, status = root / "champion.json", root / "status.jsonl"
    champ = json.loads(champ_file.read_text(encoding="utf-8")) if champ_file.exists() else {}
    bad = 0
    for n in range(1, cfg["max_cycles"] + 1):
        if (root / "STOP").exists():
            print("看到 STOP 檔，停下來。", flush=True)
            return
        try:
            rec = cycle(cfg, root, n, champ)
        except (subprocess.CalledProcessError, RuntimeError, OSError) as e:
            rec = {"cycle": n, "error": f"{type(e).__name__}: {e}", "time": datetime.now().isoformat(timespec="minutes")}
            bad += 1
        else:
            if rec["promoted"]:
                champ = {"acc": rec["score"]["next"]["model"]["do_and_target_acc"], "dir": rec["dir"], "cycle": n}
                champ_file.write_text(json.dumps(champ, ensure_ascii=False, indent=1), encoding="utf-8")
                bad = 0
            else:
                bad += 1
        with status.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(json.dumps(rec, ensure_ascii=False)[:400], flush=True)
        if bad >= cfg["patience"]:
            msg = f"連續 {bad} 輪沒有比冠軍好（或出錯），停下來等人看。"
            (root / "STOPPED.txt").write_text(msg + "\n", encoding="utf-8")
            print(msg, flush=True)
            sys.exit(0)


if __name__ == "__main__":
    main()
