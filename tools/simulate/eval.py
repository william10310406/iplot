"""在評測集（只有真人題和人工審過的題）上幫小模型打分數，並跟笨辦法比。

    # 在 Mac 上：先用模型產生答案，再打分數
    python3 tools/simulate/eval.py <訓練資料夾> --mlx-model mlx-community/Qwen2.5-0.5B-Instruct-4bit \
        --adapter /Volumes/剪輯素材/iplot-data/models/<日期>
    # 已經有答案檔（一行一個模型回的字串或 JSON）
    python3 tools/simulate/eval.py <訓練資料夾> --pred pred.jsonl

三個分數：回的是合法 JSON 的比例、動作種類（do）猜對的比例、目標（模組／頁面功能）也對的比例。
笨辦法：永遠回訓練集裡最常見的動作。贏不過它就不算學到東西。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from brain import _parse  # 跟模擬器同一套「從回覆裡撈出 JSON」


def target(a: dict):
    return a.get("module") or a.get("method") or a.get("name") or a.get("text") or a.get("folder")


def score(gold: list[dict], pred: list[dict | None]) -> dict:
    n = len(gold)
    valid = sum(p is not None for p in pred)
    do_ok = sum(p is not None and p.get("do") == g.get("do") for g, p in zip(gold, pred, strict=True))
    both = sum(p is not None and p.get("do") == g.get("do") and target(p) == target(g) for g, p in zip(gold, pred, strict=True))
    return {"n": n, "json_valid": round(valid / n, 3) if n else 0, "do_acc": round(do_ok / n, 3) if n else 0,
            "do_and_target_acc": round(both / n, 3) if n else 0}


def answers(path: Path) -> list[dict]:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [json.loads(r["messages"][-1]["content"]) for r in rows]


def prompts(path: Path) -> list[list[dict]]:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r["messages"][:-1] for r in rows]


def baseline(train: list[dict], n: int) -> list[dict]:
    if not train:
        return [None] * n
    (do, _), = Counter(a.get("do") for a in train).most_common(1)
    same = [target(a) for a in train if a.get("do") == do and target(a)]
    guess = {"do": do}
    if same:
        guess["module"] = Counter(same).most_common(1)[0][0]
    return [guess] * n


def run_mlx(model: str, adapter: str | None, msgs: list[list[dict]]) -> list[str]:
    from mlx_lm import generate, load  # noqa: PLC0415  只在 Mac 上用

    m, tok = load(model, adapter_path=adapter)
    out = []
    for i, ms in enumerate(msgs, 1):
        prompt = tok.apply_chat_template(ms, add_generation_prompt=True, tokenize=False)
        out.append(generate(m, tok, prompt=prompt, max_tokens=400))
        print(f"\r{i}/{len(msgs)}", end="", flush=True)
    print()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path, help="to_train.py 的輸出資料夾")
    ap.add_argument("--pred", type=Path)
    ap.add_argument("--mlx-model")
    ap.add_argument("--adapter")
    ap.add_argument("--split", default="test", help="預設 test；只有沒評測題時才用 valid 看過擬合")
    a = ap.parse_args(argv)
    f = a.data / f"{a.split}.jsonl"
    gold = answers(f)
    if not gold:
        raise SystemExit(f"{f} 沒有題目。test 只收真人題與人工審過的題：先審題（review_pick.py＋審題頁）。")
    if a.pred:
        raw = [x for x in a.pred.read_text(encoding="utf-8").splitlines() if x.strip()]
    elif a.mlx_model:
        raw = run_mlx(a.mlx_model, a.adapter, prompts(f))
    else:
        raw = None
    report = {"split": a.split, "baseline": score(gold, baseline(answers(a.data / "train.jsonl"), len(gold)))}
    if raw is not None:
        if len(raw) != len(gold):
            raise SystemExit(f"答案 {len(raw)} 行，題目 {len(gold)} 題，對不上")
        pred = [_parse(r) if isinstance(r, str) else None for r in raw]
        report["model"] = score(gold, pred)
        report["beats_baseline"] = report["model"]["do_and_target_acc"] > report["baseline"]["do_and_target_acc"]
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
