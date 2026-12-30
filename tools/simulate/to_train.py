"""把模擬（和之後真人）的 trace 轉成 MLX-LM 能直接吃的訓練資料。

    python3 tools/simulate/to_train.py /Volumes/剪輯素材/iplot-data/sim/2026-12-01 ... \
        --out /Volumes/剪輯素材/iplot-data/train/2026-12-01 --max-synthetic 0.9

每一步變成一題：「最近做過的事 + 現在看到的畫面」→「心裡想什麼（think）+ 下一步動作」。
不給學生看人物設定：真的用的時候沒有人物卡，模型要從最近的動作猜出這個人想做什麼（這就是個人化）。

守住的規矩（寫在 manifest.json 裡，每次都看得到）：
- 合成比例上限：合成題最多占訓練集 --max-synthetic（預設 0.9）；真人題重複 --real-weight 次（預設 3）。
  完全沒有真人資料時要明著加 --bootstrap 才肯只用合成資料（冷啟動），manifest 會記下來。
- 評測集隔離：test.jsonl 只放真人題或 --reviewed 名單裡人工審過的題；合成題一律不進 test。
  valid.jsonl（訓練中途看有沒有過擬合）用合成資料，但整個人物整段拿出來，不跟 train 共用同一個 run。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

from suggest import build_suggest

SYSTEM = ("你是 iPLoT 的小助手。看使用者最近做過的事和現在的畫面，猜他下一步要做什麼。"
          "先用一句話寫你的推測（think），再給動作。只回一個 JSON 物件。")
HISTORY = 8          # 給學生看的最近幾步
MAX_VIEW_CHARS = 3000
MAX_CODE_CHARS = 2500


def _brief_action(a: dict) -> str:
    a = {k: (v if not isinstance(v, str) or len(v) < 60 else v[:60] + "…") for k, v in a.items()}
    return json.dumps(a, ensure_ascii=False)


def load_steps(dirs: list[Path]) -> list[dict]:
    steps = []
    for d in dirs:
        f = d / "trace.jsonl"
        if not f.exists():
            raise SystemExit(f"{d} 裡沒有 trace.jsonl")
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                r.setdefault("source", "synthetic")  # 模擬器寫的 trace 沒標，一律當合成
                steps.append(r)
    return steps


def usable(r: dict) -> str | None:
    """這一步能不能當訓練題；不能就回原因。"""
    if "view" not in r or "action" not in r:
        return "沒有畫面或動作（舊版 trace、crash、blocked）"
    if not isinstance(r["action"].get("do"), str):
        return "動作格式不對"
    if r["action"].get("fallback"):
        return "大腦回的不是動作（解析失敗後的替代）"
    if r.get("think") == "random":
        return "亂按大腦"
    if len(json.dumps(r["view"], ensure_ascii=False, default=str)) > MAX_VIEW_CHARS * 3:
        return "畫面太大"
    code = r["action"].get("code")
    if isinstance(code, str) and len(code) > MAX_CODE_CHARS:
        return "程式碼太長"
    return None


def outcome(before: dict | None, after: dict) -> str:
    """從下一個畫面看出上一步的結果：頁面回的東西，或面板下方多出來的訊息。"""
    if after.get("kind") == "page" and after.get("last_result") not in (None, "None", ""):
        return str(after["last_result"])[:80]
    old = list((before or {}).get("logs") or [])
    new = [x for x in (after.get("logs") or []) if x not in old]
    return str(new[-1])[:80] if new else ""


def build(steps: list[dict], labels: dict | None = None, task: str = "both") -> tuple[list[dict], dict]:
    by_run: dict[str, list[dict]] = {}
    for r in steps:
        by_run.setdefault(f'{r.get("persona")}/{r.get("run")}', []).append(r)
    examples, dropped = [], {}
    for run, rs in by_run.items():
        rs.sort(key=lambda r: r["t"])
        history: list[str] = []
        prev_view = None
        for r in rs:
            if history and r.get("view"):  # 上一步做完發生什麼（成功的訊息、頁面回的錯），補在那一步後面
                got = outcome(prev_view, r["view"])
                if got:
                    history[-1] += f" → {got}"
            prev_view = r.get("view") or prev_view
            why = usable(r)
            if why is None:
                view = json.dumps(r["view"], ensure_ascii=False, default=str)[:MAX_VIEW_CHARS]
                user = (f"最近做過的事：\n{chr(10).join(history[-HISTORY:]) or '（剛打開 iPLoT）'}\n\n"
                        f"現在的畫面：\n{view}")
                answer = json.dumps({**({"think": r["think"]} if r.get("think") else {}), **{k: v for k, v in r["action"].items() if k != "fallback"}}, ensure_ascii=False)
                examples.append({"id": r["id"], "run": run, "persona": r.get("persona"), "task": "next",
                                 "source": r["source"], "repair": r.get("repair", "none"),
                                 "messages": [{"role": "system", "content": SYSTEM},
                                              {"role": "user", "content": user},
                                              {"role": "assistant", "content": answer}]})
            else:
                dropped[why] = dropped.get(why, 0) + 1
            if "action" in r:
                history.append(f"[{r.get('screen')}] {_brief_action(r['action'])}")
        if task in ("both", "suggest"):
            sug, why = build_suggest(rs, run, labels or {}, _brief_action)
            examples += sug
            for k, v in why.items():
                dropped[k] = dropped.get(k, 0) + v
    if task == "suggest":
        examples = [e for e in examples if e.get("task") == "suggest"]
    # 一樣的題目只留一份
    seen, uniq = set(), []
    for e in examples:
        h = hashlib.sha1(json.dumps(e["messages"][1:], ensure_ascii=False).encode()).hexdigest()
        if h in seen:
            dropped["重複"] = dropped.get("重複", 0) + 1
            continue
        seen.add(h)
        uniq.append(e)
    return uniq, dropped


def apply_reviews(examples: list[dict], reviews: dict[str, dict]) -> tuple[list[dict], set[str]]:
    """人審的結果：ok 原樣當評測題；fix 換成人改過的動作再當評測題；wrong 整題丟掉（訓練也不用）。"""
    kept, test_ids = [], set()
    for e in examples:
        rv = reviews.get(e["id"])
        if rv is None:
            kept.append(e)
            continue
        if rv.get("verdict") == "wrong":
            continue
        if rv.get("verdict") == "fix" and isinstance(rv.get("fix"), dict):
            old = json.loads(e["messages"][2]["content"])
            if e.get("task") == "suggest":  # 建議題：人改的就是整份答案
                new = {"need": rv["fix"].get("need") or old.get("need"), "module": rv["fix"].get("module") or old.get("module")}
            else:
                new = {"think": rv["fix"].get("think") or old.get("think"),
                       **{k: v for k, v in rv["fix"].items() if k != "think"}}
            e = {**e, "messages": e["messages"][:2] + [{"role": "assistant",
                                                        "content": json.dumps(new, ensure_ascii=False)}]}
        e = {**e, "reviewer": rv.get("reviewer", "human")}  # 誰審的：人，或 Claude（judge_items.py，William 抽查過才採用）
        kept.append(e)
        if rv.get("guessable") != "no":  # 人說只看動作猜不出來：留著訓練，但不當評測題（不公平）
            test_ids.add(e["id"])
    return kept, test_ids


def load_reviews(path: Path | None) -> dict[str, dict]:
    """--reviewed 可以是一行一個 id 的文字檔（全部當 ok），或審題頁匯出的 JSONL（id、verdict、fix）。"""
    if path is None:
        return {}
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        return {r["id"]: r for r in map(json.loads, filter(str.strip, text.splitlines()))}
    return {i: {"verdict": "ok"} for i in text.split()}


def split(examples: list[dict], reviewed: set[str], max_synth: float, real_weight: int, valid_frac: float,
          bootstrap: bool, seed: int) -> tuple[dict[str, list[dict]], dict]:
    rng = random.Random(seed)
    real = [e for e in examples if e["source"] != "synthetic"]
    synth = [e for e in examples if e["source"] == "synthetic"]
    # 評測：真人題的一部分 + 人工審過的合成題；合成題沒審過的一律不進
    test = [e for e in synth if e["id"] in reviewed and e.get("repair", "none") == "none"]  # 修過的只練不考（repair.py）
    in_test = {id(e) for e in test}
    synth = [e for e in synth if id(e) not in in_test]
    real_runs = sorted({e["run"] for e in real})
    rng.shuffle(real_runs)
    test_runs = set(real_runs[: max(1, len(real_runs) // 5)]) if len(real_runs) >= 2 else set()
    test += [e for e in real if e["run"] in test_runs]
    real = [e for e in real if e["run"] not in test_runs]
    # valid：合成資料整段 run 拿出來
    runs = sorted({e["run"] for e in synth})
    rng.shuffle(runs)
    valid_runs = set(runs[: max(1, int(len(runs) * valid_frac))]) if len(runs) >= 2 else set()
    valid = [e for e in synth if e["run"] in valid_runs]
    synth = [e for e in synth if e["run"] not in valid_runs]
    # 合成比例上限
    real_train = real * real_weight
    if not real_train:
        if not bootstrap:
            raise SystemExit("沒有真人資料。只用合成資料（冷啟動）要明著加 --bootstrap。")
        cap = len(synth)
    else:
        cap = int(len(real_train) * max_synth / (1 - max_synth)) if max_synth < 1 else len(synth)
    rng.shuffle(synth)
    kept = synth[:cap]
    train = real_train + kept
    rng.shuffle(train)
    info = {"real_examples": len(real), "real_weight": real_weight, "synthetic_available": len(synth),
            "synthetic_kept": len(kept), "synthetic_ratio": round(len(kept) / len(train), 3) if train else 0,
            "max_synthetic": max_synth, "bootstrap_only_synthetic": not real_train,
            "test_from": {"real": sum(e["source"] != "synthetic" for e in test),
                          "reviewed_synthetic": sum(e["source"] == "synthetic" for e in test)},
            "valid_runs": sorted(valid_runs),
            "test_reviewers": {r: sum(e.get("reviewer") == r for e in test) for r in sorted({e.get("reviewer") for e in test if e.get("reviewer")})}}
    return {"train": train, "valid": valid, "test": test}, info


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+", type=Path, help="sim.py 的輸出資料夾（可以好幾個）")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-synthetic", type=float, default=0.9)
    ap.add_argument("--real-weight", type=int, default=3)
    ap.add_argument("--valid-frac", type=float, default=0.1)
    ap.add_argument("--reviewed", type=Path, help="人工審過的題：一行一個 id 的 .txt，或審題頁匯出的 .jsonl（id、verdict ok/fix/wrong、fix）")
    ap.add_argument("--bootstrap", action="store_true", help="沒有真人資料也照做（冷啟動）")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--task", choices=["both", "next", "suggest"], default="both",
                    help="next：下一步按什麼；suggest：推斷需要什麼新模組（suggest.py）")
    ap.add_argument("--holdout", type=Path, help="正在審的候選題 id（一行一個），審完前不進任何一份")
    ap.add_argument("--labels", type=Path, help="wish 的建議模組（label_wishes.py 的輸出，JSONL：id、module）")
    a = ap.parse_args(argv)
    labels = {}
    if a.labels:
        labels = {r["id"]: r["module"] for r in map(json.loads, filter(str.strip, a.labels.read_text(encoding="utf-8").splitlines()))}
    examples, dropped = build(load_steps(a.dirs), labels, a.task)
    examples, reviewed = apply_reviews(examples, load_reviews(a.reviewed))
    if a.holdout:  # 正在給人審的候選：審完前哪裡都不放，免得審完變評測題時已經被訓練看過
        hold = set(a.holdout.read_text(encoding="utf-8").split()) - reviewed
        dropped["審題中，先保留"] = sum(e["id"] in hold for e in examples)
        examples = [e for e in examples if e["id"] not in hold]
    parts, info = split(examples, reviewed, a.max_synthetic, a.real_weight, a.valid_frac, a.bootstrap, a.seed)
    a.out.mkdir(parents=True, exist_ok=True)
    for name, rows in parts.items():
        with (a.out / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for e in rows:  # MLX-LM 只看 messages；其他欄位留給 manifest 對帳
                f.write(json.dumps({"messages": e["messages"]}, ensure_ascii=False) + "\n")
    by_task = {k: {t: sum(e.get("task") == t for e in v) for t in ("next", "suggest")} for k, v in parts.items()}
    manifest = {"inputs": [str(d) for d in a.dirs], "examples": len(examples), "dropped": dropped, "by_task": by_task,
                "counts": {k: len(v) for k, v in parts.items()}, **info,
                "ids": {k: [e["id"] for e in v] for k, v in parts.items()}}
    (a.out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in manifest.items() if k != "ids"}, ensure_ascii=False, indent=1))
    if not parts["test"]:
        print("注意：沒有評測題（沒有真人資料，也沒有人工審過的題）。這版模型只能看 valid，不能說它變聰明了。")


if __name__ == "__main__":
    main()
