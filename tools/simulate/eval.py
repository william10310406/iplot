"""在評測集（只有真人題和人工審過的題）上幫小模型打分數，並跟笨辦法比。

    # 在 Mac 上：先用模型產生答案，再打分數
    python3 tools/simulate/eval.py <訓練資料夾> --mlx-model mlx-community/Qwen2.5-0.5B-Instruct-4bit \
        --adapter /Volumes/剪輯素材/iplot-data/models/<日期>
    # 已經有答案檔（一行一個模型回的字串或 JSON）
    python3 tools/simulate/eval.py <訓練資料夾> --pred pred.jsonl

下一步題三個分數：回的是合法 JSON 的比例、動作種類（do）猜對的比例、目標（模組／頁面功能）也對的比例。
建議新模組題（suggest.py）：格式對的比例、「缺什麼」與「用途」跟人審答案的字重疊。
笨辦法：永遠回訓練集裡最常見的動作。贏不過它就不算學到東西。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from brain import _parse  # 跟模擬器同一套「從回覆裡撈出 JSON」


def target(a: dict):
    return a.get("module") or a.get("method") or a.get("name") or a.get("text") or a.get("folder")


def _saved_line(line: str) -> str:
    """--save-pred 一行存一個 JSON 字串；舊的或手寫的檔一行直接是答案。兩種都認。"""
    try:
        v = json.loads(line)
    except json.JSONDecodeError:
        return line
    return v if isinstance(v, str) else line


def _parse_any(text: str):
    """下一步題的答案帶 do；建議題的答案帶 need。"""
    v = _parse(text)
    if v is not None:
        return v
    dec = json.JSONDecoder(strict=False)
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                w, _ = dec.raw_decode(text, i)
            except json.JSONDecodeError:
                continue
            if isinstance(w, dict) and "need" in w:
                return w
    return None


def score(gold: list[dict], pred: list[dict | None]) -> dict:
    n = len(gold)
    valid = sum(p is not None for p in pred)
    do_ok = sum(p is not None and p.get("do") == g.get("do") for g, p in zip(gold, pred, strict=True))
    both = sum(p is not None and p.get("do") == g.get("do") and target(p) == target(g) for g, p in zip(gold, pred, strict=True))
    return {"n": n, "json_valid": round(valid / n, 3) if n else 0, "do_acc": round(do_ok / n, 3) if n else 0,
            "do_and_target_acc": round(both / n, 3) if n else 0}


def bigrams(t: str) -> set[str]:
    t = "".join(str(t).split())
    return {t[i:i + 2] for i in range(len(t) - 1)} or {t}


def overlap(a: str, b: str) -> float:
    x, y = bigrams(a), bigrams(b)
    return 2 * len(x & y) / (len(x) + len(y)) if x and y else 0.0


def score_suggest(gold: list[dict], pred: list[dict | None]) -> dict:
    """建議題沒有唯一正解：量格式對不對，和「缺什麼」與「用途」跟人審過的答案像不像（字的重疊，0 到 1）。
    這只是粗量；真正好不好要人看（或之後請 Claude 當評審）。"""
    n = len(gold)
    ok = [p for p in pred if p and isinstance(p.get("module"), dict) and p["module"].get("name")]
    need = [overlap(p.get("need", ""), g.get("need", "")) if p else 0 for g, p in zip(gold, pred, strict=True)]
    purp = [overlap((p.get("module") or {}).get("purpose", ""), g["module"].get("purpose", "")) if p else 0
            for g, p in zip(gold, pred, strict=True)]
    return {"n": n, "format_ok": round(len(ok) / n, 3) if n else 0,
            "need_overlap": round(sum(need) / n, 3) if n else 0, "purpose_overlap": round(sum(purp) / n, 3) if n else 0}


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
        print(f"\r{i}/{len(msgs)}", end="", flush=True, file=sys.stderr)  # 進度印到 stderr，score.json 才是乾淨的 JSON
    print(file=sys.stderr)
    return out


def load_hf(model: str, adapter: str | None, q4: bool = False):
    """transformers 的模型＋（train_torch.py 存的）LoRA，放到 GPU。"""
    import torch  # noqa: PLC0415  只在有 GPU 的機器上用
    from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

    tok = AutoTokenizer.from_pretrained(adapter or model)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    from train_torch import quant  # noqa: PLC0415

    m = AutoModelForCausalLM.from_pretrained(model, torch_dtype=torch.bfloat16, device_map="cuda", quantization_config=quant(q4))
    if adapter:
        from peft import PeftModel  # noqa: PLC0415

        m = PeftModel.from_pretrained(m, adapter)
    m.eval()
    return m, tok


def run_hf(model: str, adapter: str | None, msgs: list[list[dict]], bs: int = 8, q4: bool = False) -> list[str]:
    """貪婪解碼、左邊補齊成批跑。"""
    import torch  # noqa: PLC0415

    m, tok = load_hf(model, adapter, q4)
    tok.padding_side = "left"
    out = []
    for i in range(0, len(msgs), bs):
        texts = [tok.apply_chat_template(ms, add_generation_prompt=True, tokenize=False) for ms in msgs[i:i + bs]]
        enc = tok(texts, return_tensors="pt", padding=True, add_special_tokens=False).to("cuda")
        with torch.no_grad():
            gen = m.generate(**enc, max_new_tokens=400, do_sample=False, pad_token_id=tok.pad_token_id)
        out += tok.batch_decode(gen[:, enc["input_ids"].shape[1]:], skip_special_tokens=True)
        print(f"\r{len(out)}/{len(msgs)}", end="", flush=True, file=sys.stderr)
    print(file=sys.stderr)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path, help="to_train.py 的輸出資料夾")
    ap.add_argument("--pred", type=Path)
    ap.add_argument("--mlx-model")
    ap.add_argument("--hf-model", help="在 GPU 上用 transformers 跑（train_torch.py 訓練的）")
    ap.add_argument("--adapter")
    ap.add_argument("--4bit", dest="q4", action="store_true", help="底模用 4-bit 載入（訓練時用了 --4bit 就加）")
    ap.add_argument("--save-pred", type=Path, help="把模型產生的原始答案存下來（一行一個 JSON 字串）")
    ap.add_argument("--split", default="test", help="預設 test；只有沒評測題時才用 valid 看過擬合")
    a = ap.parse_args(argv)
    f = a.data / f"{a.split}.jsonl"
    gold = answers(f)
    if not gold:
        raise SystemExit(f"{f} 沒有題目。test 只收真人題與人工審過的題：先審題（review_pick.py＋審題頁）。")
    if a.pred:
        raw = [_saved_line(x) for x in a.pred.read_text(encoding="utf-8").splitlines() if x.strip()]
    elif a.mlx_model:
        raw = run_mlx(a.mlx_model, a.adapter, prompts(f))
    elif a.hf_model:
        raw = run_hf(a.hf_model, a.adapter, prompts(f), q4=a.q4)
    else:
        raw = None
    if raw is not None and a.save_pred and not a.pred:
        a.save_pred.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in raw), encoding="utf-8")
    is_sug = ["need" in g for g in gold]
    nxt = [g for g, s in zip(gold, is_sug, strict=True) if not s]
    report = {"split": a.split, "next": {}}
    train = a.data / "train.jsonl"
    if train.exists():  # 陌生人考卷的資料夾可以只有 test；沒有就不算基準，不要等模型跑完才失敗
        train_next = [x for x in answers(train) if "need" not in x]
        report["next"]["baseline"] = score(nxt, baseline(train_next, len(nxt)))
    if any(is_sug):
        report["suggest"] = {"n": sum(is_sug)}
    if raw is not None:
        if len(raw) != len(gold):
            raise SystemExit(f"答案 {len(raw)} 行，題目 {len(gold)} 題，對不上")
        pred = [_parse_any(r) if isinstance(r, str) else None for r in raw]
        pn = [p for p, s in zip(pred, is_sug, strict=True) if not s]
        report["next"]["model"] = score(nxt, pn)
        if "baseline" in report["next"]:
            report["next"]["beats_baseline"] = (report["next"]["model"]["do_and_target_acc"]
                                                > report["next"]["baseline"]["do_and_target_acc"])
        if any(is_sug):
            report["suggest"] = score_suggest([g for g, s in zip(gold, is_sug, strict=True) if s],
                                              [p for p, s in zip(pred, is_sug, strict=True) if s])
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
