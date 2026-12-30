"""在 GPU（例如學校的 A100）上用 PyTorch＋LoRA 訓練共同模型，資料格式跟 MLX 版一樣（to_train.py 的輸出）。

    pip install torch transformers peft accelerate
    python3 tools/simulate/train_torch.py <訓練資料夾> --model Qwen/Qwen2.5-1.5B-Instruct --out <輸出資料夾>
    python3 tools/simulate/eval.py <訓練資料夾> --hf-model Qwen/Qwen2.5-1.5B-Instruct --adapter <輸出資料夾>/best

- 只對 assistant 的回答算損失（題目本身不學）。
- 每 --eval-every 步用整份 valid 算一次 val loss（MLX 版只抽 25 批，雜訊大），最好的那份存在 <out>/best。
- 連續 --patience 次 val 沒進步就停。
- 7B 在 20GB 切片上用 --4bit（QLoRA）：python3 train_torch.py <資料> --model Qwen/Qwen2.5-7B-Instruct --4bit --out ...
- 接著練：--init-adapter <舊輸出>/best，從舊的 LoRA 繼續，不從頭開。
- 學校給的是 A100 的 MIG 切片（約 20GB）：預設一次 1 題、累積 8 題才更新一次（等效 batch 8）。步數算的是更新次數。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path


def load(path: Path) -> list[list[dict]]:
    return [json.loads(x)["messages"] for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def encode(tok, msgs: list[dict], max_len: int):
    prompt = tok.apply_chat_template(msgs[:-1], add_generation_prompt=True, tokenize=False)
    full = prompt + msgs[-1]["content"] + tok.eos_token
    p_ids = tok(prompt, add_special_tokens=False)["input_ids"]
    ids = tok(full, add_special_tokens=False)["input_ids"]
    if len(ids) > max_len:  # 太長：從題目的前面砍（保留畫面與答案）
        cut = len(ids) - max_len
        if cut >= len(p_ids):
            return None
        ids, p_ids = ids[cut:], p_ids[cut:]
    labels = [-100] * len(p_ids) + ids[len(p_ids):]
    return ids, labels


def batches(data, bs, pad_id, shuffle, rng):
    idx = list(range(len(data)))
    if shuffle:
        rng.shuffle(idx)
    import torch  # noqa: PLC0415

    for i in range(0, len(idx), bs):
        chunk = [data[j] for j in idx[i:i + bs]]
        n = max(len(x[0]) for x in chunk)
        ids = torch.full((len(chunk), n), pad_id)
        lab = torch.full((len(chunk), n), -100)
        att = torch.zeros((len(chunk), n), dtype=torch.long)
        for k, (a, b) in enumerate(chunk):
            ids[k, :len(a)] = torch.tensor(a)
            lab[k, :len(b)] = torch.tensor(b)
            att[k, :len(a)] = 1
        yield ids, lab, att


DEFAULT_RANK = 16


def args(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--model", default="Qwen/Qwen2.5-1.5B-Instruct")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--epochs", type=float, default=2)
    ap.add_argument("--bs", type=int, default=1, help="一次放進 GPU 的題數；MIG 20GB 切片上 1.5B 用 1")
    ap.add_argument("--accum", type=int, default=8, help="累積幾批才更新一次；等效 batch = bs × accum")
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, help=f"LoRA 的 rank，預設 {DEFAULT_RANK}；接著練時照舊的，不能另給")
    ap.add_argument("--max-len", type=int, default=3072)
    ap.add_argument("--eval-every", type=int, default=200)
    ap.add_argument("--patience", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--4bit", dest="q4", action="store_true",
                    help="QLoRA：底模用 4-bit 載入（要 bitsandbytes），7B 在 20GB 的切片上也放得下")
    ap.add_argument("--no-grad-ckpt", dest="grad_ckpt", action="store_false",
                    help="不開 gradient checkpointing：省掉每步多算的一次前向，小模型（135M、0.5B）放得下時快約 3 倍")
    ap.add_argument("--init-adapter", type=Path,
                    help="從之前練好的 LoRA（例如 <舊輸出>/best）接著練，不重新開一份；--out 要換新的資料夾")
    a = ap.parse_args(argv)
    if a.init_adapter:
        problem = init_adapter_problem(a)
        if problem:
            ap.error(problem)
    elif a.rank is None:
        a.rank = DEFAULT_RANK
    return a


def init_adapter_problem(a) -> str | None:
    """接著練之前先檢查，免得把底模載上 GPU 之後才失敗，或把舊的 LoRA 蓋掉。"""
    if a.rank is not None:
        return "接著練時 rank 照舊的 LoRA，不能另給 --rank"
    cfg = a.init_adapter / "adapter_config.json"
    if not cfg.is_file():
        return f"找不到舊的 LoRA：{a.init_adapter} 裡沒有 adapter_config.json，請確認路徑"
    base = json.loads(cfg.read_text(encoding="utf-8")).get("base_model_name_or_path") or ""
    if base and Path(base).name != Path(a.model).name:
        return f"舊的 LoRA 是在 {base} 上練的，--model 卻是 {a.model}；請改用 --model {base}"
    out, old = a.out.resolve(), a.init_adapter.resolve()
    if out == old or out in old.parents:
        return "--init-adapter 在 --out 底下，練的時候會把舊的蓋掉；請換一個 --out"
    return None


def quant(q4: bool):
    """4-bit（NF4）載入的設定；不用 4-bit 就回 None。"""
    if not q4:
        return None
    import torch  # noqa: PLC0415
    from transformers import BitsAndBytesConfig  # noqa: PLC0415

    return BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                              bnb_4bit_compute_dtype=torch.bfloat16)


def checkpointing(model, a):
    """照參數開或不開 gradient checkpointing；4-bit 時交給 peft 準備（也照同一個參數）。"""
    if a.q4:
        from peft import prepare_model_for_kbit_training  # noqa: PLC0415

        return prepare_model_for_kbit_training(model, use_gradient_checkpointing=a.grad_ckpt)
    if a.grad_ckpt:
        model.gradient_checkpointing_enable()
        model.enable_input_require_grads()
    return model


def lora(model, a):
    """套上 LoRA：有 --init-adapter 就載入舊的接著練，否則開一份新的。"""
    import peft  # noqa: PLC0415

    if a.init_adapter:
        return peft.PeftModel.from_pretrained(model, str(a.init_adapter), is_trainable=True,
                                             local_files_only=True)
    return peft.get_peft_model(model, peft.LoraConfig(r=a.rank, lora_alpha=2 * a.rank, lora_dropout=0.05,
                                                      task_type="CAUSAL_LM",
                                                      target_modules=["q_proj", "k_proj", "v_proj", "o_proj",
                                                                      "gate_proj", "up_proj", "down_proj"]))


def setup(a):
    """載入模型、套上 LoRA。"""
    import torch  # noqa: PLC0415
    from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

    torch.manual_seed(a.seed)
    tok = AutoTokenizer.from_pretrained(a.model)
    model = AutoModelForCausalLM.from_pretrained(a.model, torch_dtype=torch.bfloat16, device_map="cuda",
                                                 quantization_config=quant(a.q4))
    model = lora(checkpointing(model, a), a)
    model.print_trainable_parameters()
    return tok, model


def val_loss(model, valid, bs, pad):
    """整份 valid 的平均 token 損失。"""
    import torch  # noqa: PLC0415

    model.eval()
    tot, n = 0.0, 0
    with torch.no_grad():
        for ids, lab, att in batches(valid, bs, pad, False, None):
            out = model(input_ids=ids.cuda(), attention_mask=att.cuda(), labels=lab.cuda())
            k = int((lab[:, 1:] != -100).sum())
            tot, n = tot + out.loss.item() * k, n + k
    model.train()
    return tot / max(n, 1)


class Keeper:
    """記錄、存最好的那份、決定要不要提早停。"""

    def __init__(self, a, model, tok):
        self.a, self.model, self.tok = a, model, tok
        a.out.mkdir(parents=True, exist_ok=True)
        self.log = (a.out / "log.jsonl").open("a", encoding="utf-8")
        self.best, self.bad, self.t0 = float("inf"), 0, time.time()

    def write(self, rec):
        rec["sec"] = round(time.time() - self.t0)
        print(json.dumps(rec), flush=True)
        self.log.write(json.dumps(rec) + "\n")
        self.log.flush()

    def check(self, step, v) -> bool:
        """回傳 True 表示該停了。"""
        self.write({"step": step, "val_loss": round(v, 4)})
        if v < self.best:
            self.best, self.bad = v, 0
            self.model.save_pretrained(self.a.out / "best")
            self.tok.save_pretrained(self.a.out / "best")
            (self.a.out / "best" / "step.txt").write_text(str(step))
            return False
        self.bad += 1
        if self.bad >= self.a.patience:
            print(f"val 連續 {self.bad} 次沒進步，停在第 {step} 步；最好的是 {self.best:.4f}", flush=True)
            return True
        return False


def train_loop(a, model, tok, train, valid, pad) -> tuple[int, Keeper]:
    import torch  # noqa: PLC0415
    from transformers import get_cosine_schedule_with_warmup  # noqa: PLC0415

    rng = random.Random(a.seed)
    steps = math.ceil(len(train) / (a.bs * a.accum) * a.epochs)
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=a.lr, weight_decay=0.0)
    sched = get_cosine_schedule_with_warmup(opt, max(10, steps // 50), steps)
    keep, step, micro, run = Keeper(a, model, tok), 0, 0, 0.0
    model.train()
    while step < steps:
        for ids, lab, att in batches(train, a.bs, pad, True, rng):
            loss = model(input_ids=ids.cuda(), attention_mask=att.cuda(), labels=lab.cuda()).loss / a.accum
            loss.backward()
            run, micro = run + loss.item(), micro + 1
            if micro % a.accum:
                continue
            loss, run = run, 0.0
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad(set_to_none=True)
            step += 1
            if step % 20 == 0:
                keep.write({"step": step, "train_loss": round(loss, 4), "lr": sched.get_last_lr()[0]})
            if (step % a.eval_every == 0 or step == steps) and keep.check(step, val_loss(model, valid, a.bs, pad)):
                return step, keep
            if step >= steps:
                break
    return step, keep


def main(argv=None):
    a = args(argv)
    tok, model = setup(a)
    pad = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id

    def prep(name):
        rows = [encode(tok, m, a.max_len) for m in load(a.data / f"{name}.jsonl")]
        kept = [r for r in rows if r]
        print(f"{name}: {len(kept)} 題（太長丟掉 {len(rows) - len(kept)}）", flush=True)
        return kept

    step, keep = train_loop(a, model, tok, prep("train"), prep("valid"), pad)
    model.save_pretrained(a.out / "last")
    manifest = a.data / "manifest.json"
    if manifest.exists():
        (a.out / "manifest.json").write_text(manifest.read_text(encoding="utf-8"), encoding="utf-8")
    print(json.dumps({"best_val": keep.best, "steps": step, "minutes": round((time.time() - keep.t0) / 60, 1)}),
          flush=True)


if __name__ == "__main__":
    main()
