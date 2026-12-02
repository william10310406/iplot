"""加一點隨機會怎樣：同一題抽好幾個答案，量「多樣」和「猜對」之間怎麼取捨。

    python3 tools/simulate/diversity.py <訓練資料夾> --hf-model Qwen/Qwen2.5-1.5B-Instruct \
        --adapter <輸出資料夾>/best --temps 0.7 1.0 1.3 --k 5 --n 200 > diversity.json

每個溫度、每題抽 k 個答案（只看下一步題，固定抽前 n 題，每次一樣）。量：
- first_acc：第一個答案「動作＋目標都對」的比例（溫度越高通常越低）
- any_acc：k 個裡至少一個對的比例（給使用者幾個選項時，有沒有一個是他要的）
- distinct：每題平均有幾種不同的（動作, 目標）
- json_valid：抽出來的答案有幾成是合法動作
給「讓模組神經元變得不可預測」那條設計參考：多樣要用多少「猜對」去換。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from eval import _parse_any, answers, load_hf, prompts, target


def sample(m, tok, msgs: list[dict], k: int, temp: float) -> list[str]:
    import torch  # noqa: PLC0415

    text = tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
    enc = tok(text, return_tensors="pt", add_special_tokens=False).to(m.device)
    with torch.no_grad():
        gen = m.generate(**enc, max_new_tokens=300, do_sample=True, temperature=temp, top_p=1.0,
                         num_return_sequences=k, pad_token_id=tok.pad_token_id)
    return tok.batch_decode(gen[:, enc["input_ids"].shape[1]:], skip_special_tokens=True)


def measure(gold: list[dict], outs: list[list[str]]) -> dict:
    """gold 一題一個答案；outs 一題 k 個原始回覆。"""
    first = anyc = valid = total = 0
    distinct = 0
    for g, raws in zip(gold, outs, strict=True):
        ps = [_parse_any(r) for r in raws]
        keys = [(p.get("do"), target(p)) for p in ps if p]
        hit = [k == (g.get("do"), target(g)) for k in keys]
        first += bool(ps[0]) and (ps[0].get("do"), target(ps[0])) == (g.get("do"), target(g))
        anyc += any(hit)
        valid += len(keys)
        total += len(raws)
        distinct += len(set(keys))
    n = len(gold)
    if not n:
        return {"n": 0, "first_acc": None, "any_acc": None, "distinct": None, "json_valid": None}
    return {"n": n, "first_acc": round(first / n, 3), "any_acc": round(anyc / n, 3),
            "distinct": round(distinct / n, 2), "json_valid": round(valid / total, 3) if total else None}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--hf-model", required=True)
    ap.add_argument("--adapter")
    ap.add_argument("--4bit", dest="q4", action="store_true")
    ap.add_argument("--temps", type=float, nargs="+", default=[0.7, 1.0, 1.3])
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--n", type=int, default=200)
    a = ap.parse_args(argv)
    f = a.data / "test.jsonl"
    rows = [(g, p) for g, p in zip(answers(f), prompts(f), strict=True) if "need" not in g][:a.n]
    if not rows:
        raise SystemExit(f"{f} 沒有下一步題（或 --n 是 0），沒有東西可以量。")
    gold, msgs = [g for g, _ in rows], [p for _, p in rows]
    m, tok = load_hf(a.hf_model, a.adapter, a.q4)
    report = {"k": a.k, "by_temp": {}}
    for t in a.temps:
        outs = []
        for i, ms in enumerate(msgs, 1):
            outs.append(sample(m, tok, ms, a.k, t))
            print(f"\rT={t} {i}/{len(msgs)}", end="", flush=True, file=sys.stderr)
        print(file=sys.stderr)
        report["by_temp"][str(t)] = measure(gold, outs)
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
