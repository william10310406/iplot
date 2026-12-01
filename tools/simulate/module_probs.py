"""小模型猜「下一個按的模組」的機率分布，給數學描述比一階馬可夫用（假設 7.1）。

    python3 tools/simulate/module_probs.py <訓練資料夾> --hf-model Qwen/Qwen2.5-1.5B-Instruct \
        --adapter <輸出資料夾>/best --out <輸出資料夾>/module_probs.jsonl

只看 test 裡答案是 press／enter 某個模組的題。候選是訓練集裡被按過或進去過的所有模組（加上這題的答案）。
答案的格式是 {"think": ..., "do": ..., "module": "X"}：先讓模型照自己的想法寫到 "module": " 為止
（do 固定成答案的 do，think 用模型自己產生的，不偷看答案的 think），再算每個候選接在後面的機率，
在候選之間正規化。每行：id、答案、答案的機率與 bits（-log2）、答案排第幾、top-k。
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

KINDS = ("press", "enter")


def rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def targets(data: Path) -> tuple[list[tuple[int, dict, dict]], list[str]]:
    """（第幾題、題目那一行、答案）與候選模組名單。"""
    test = []
    for i, r in enumerate(rows(data / "test.jsonl")):
        a = json.loads(r["messages"][-1]["content"])
        if a.get("do") in KINDS and isinstance(a.get("module"), str):
            test.append((i, r, a))
    train = [json.loads(r["messages"][-1]["content"]) for r in rows(data / "train.jsonl")]
    seen = {a["module"] for a in train if a.get("do") in KINDS and isinstance(a.get("module"), str)}
    cands = sorted(seen | {a["module"] for _, _, a in test})
    return test, cands


def answer_prefix(think: str, do: str) -> str:
    """跟訓練資料同一個寫法（json.dumps, ensure_ascii=False），停在模組名之前。"""
    head = json.dumps({"think": think, "do": do, "module": ""}, ensure_ascii=False)
    return head[:-2]  # 拿掉最後的 "}，留下開頭的引號


def cand_logprobs(model, tok, prompt: str, cands: list[str], bs: int) -> list[float]:
    """每個候選（含收尾的引號）在 prompt 後面的 log 機率總和。"""
    import torch  # noqa: PLC0415

    out = []
    for i in range(0, len(cands), bs):
        texts = [prompt + c + '"' for c in cands[i:i + bs]]
        enc = tok(texts, return_tensors="pt", padding=True, add_special_tokens=False,
                  return_offsets_mapping=True)
        offs = enc.pop("offset_mapping")
        enc = enc.to("cuda")
        with torch.no_grad():
            logp = torch.log_softmax(model(**enc).logits.float(), -1)
        for k in range(len(texts)):
            tot = 0.0
            for t in range(1, enc["input_ids"].shape[1]):
                if enc["attention_mask"][k, t] and offs[k, t, 1] > len(prompt):
                    tot += logp[k, t - 1, enc["input_ids"][k, t]].item()
            out.append(tot)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--hf-model", required=True)
    ap.add_argument("--adapter")
    ap.add_argument("--4bit", dest="q4", action="store_true")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--bs", type=int, default=2, help="一次算幾個候選；MIG 20GB 切片上 16 會爆記憶體")
    a = ap.parse_args(argv)

    from eval import load_hf  # noqa: PLC0415

    model, tok = load_hf(a.hf_model, a.adapter, a.q4)
    tok.padding_side = "right"
    test, cands = targets(a.data)
    with a.out.open("w", encoding="utf-8") as f:
        for n, (i, r, gold) in enumerate(test, 1):
            chat = tok.apply_chat_template(r["messages"][:-1], add_generation_prompt=True, tokenize=False)
            enc = tok(chat + '{"think": "', return_tensors="pt", add_special_tokens=False).to("cuda")
            gen = model.generate(**enc, max_new_tokens=80, do_sample=False, pad_token_id=tok.pad_token_id)
            think = tok.decode(gen[0, enc["input_ids"].shape[1]:], skip_special_tokens=True).split('"')[0]
            lp = cand_logprobs(model, tok, chat + answer_prefix(think, gold["do"]), cands, a.bs)
            z = max(lp)
            p = [math.exp(x - z) for x in lp]
            s = sum(p)
            ranked = sorted(zip(cands, (x / s for x in p), strict=True), key=lambda x: -x[1])
            pg = dict(ranked)[gold["module"]]
            f.write(json.dumps({"row": i, "gold": gold["module"], "do": gold["do"], "p_gold": round(pg, 6),
                                "bits": round(-math.log2(max(pg, 1e-12)), 4),
                                "rank": [m for m, _ in ranked].index(gold["module"]) + 1,
                                "topk": [[m, round(q, 6)] for m, q in ranked[:a.k]]}, ensure_ascii=False) + "\n")
            print(f"\r{n}/{len(test)}", end="", flush=True)
    print(f"\n{len(test)} 題、{len(cands)} 個候選，寫到 {a.out}")


if __name__ == "__main__":
    main()
