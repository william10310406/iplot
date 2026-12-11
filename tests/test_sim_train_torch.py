"""tools/simulate/train_torch.py 的參數：gradient checkpointing 預設開，小模型可以關掉。"""

import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("train_torch", Path(__file__).parents[1] / "tools/simulate/train_torch.py")
train_torch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(train_torch)


def test_gradient_checkpointing_is_on_by_default():
    assert train_torch.args(["data", "--out", "o"]).grad_ckpt is True


def test_no_grad_ckpt_turns_it_off():
    assert train_torch.args(["data", "--out", "o", "--no-grad-ckpt"]).grad_ckpt is False


class _Model:
    def __init__(self):
        self.calls = []

    def gradient_checkpointing_enable(self):
        self.calls.append("ckpt")

    def enable_input_require_grads(self):
        self.calls.append("grads")


def test_setup_turns_checkpointing_on_only_when_asked():
    on, off = _Model(), _Model()
    train_torch.checkpointing(on, train_torch.args(["data", "--out", "o"]))
    train_torch.checkpointing(off, train_torch.args(["data", "--out", "o", "--no-grad-ckpt"]))
    assert on.calls == ["ckpt", "grads"] and off.calls == []


class _FakePeft:
    """假的 peft：只記下被叫了哪一個，不載入真的模型。"""

    def __init__(self):
        self.calls = []
        fake = self

        class PeftModel:
            @staticmethod
            def from_pretrained(model, path, is_trainable=False, local_files_only=False):
                fake.calls.append(("load", path, is_trainable, local_files_only))
                return model

        self.PeftModel = PeftModel

    def LoraConfig(self, **kw):
        return kw

    def get_peft_model(self, model, cfg):
        self.calls.append(("new", cfg["r"]))
        return model


def _old_lora(tmp_path, base="Qwen/Qwen2.5-1.5B-Instruct"):
    """放一份看起來像練好的 LoRA 的資料夾。"""
    best = tmp_path / "old" / "best"
    best.mkdir(parents=True)
    (best / "adapter_config.json").write_text(json.dumps({"base_model_name_or_path": base}))
    return best


def test_init_adapter_continues_from_old_lora(monkeypatch, tmp_path):
    fake = _FakePeft()
    monkeypatch.setitem(__import__("sys").modules, "peft", fake)
    best = _old_lora(tmp_path)
    train_torch.lora(object(), train_torch.args(["data", "--out", str(tmp_path / "new"), "--init-adapter", str(best)]))
    assert fake.calls == [("load", str(best), True, True)]


def test_without_init_adapter_starts_a_new_lora(monkeypatch):
    fake = _FakePeft()
    monkeypatch.setitem(__import__("sys").modules, "peft", fake)
    train_torch.lora(object(), train_torch.args(["data", "--out", "o", "--rank", "8"]))
    assert fake.calls == [("new", 8)]


@pytest.mark.parametrize("out", ["old", "old/best"])
def test_init_adapter_inside_out_is_refused(tmp_path, out):
    """接著練時 --out 跟舊的同一個資料夾（或在它上面），第一次 eval 就會把舊的 best 蓋掉，要先擋下來。"""
    best = _old_lora(tmp_path)
    with pytest.raises(SystemExit):
        train_torch.args(["data", "--out", str(tmp_path / out), "--init-adapter", str(best)])


def test_missing_init_adapter_is_refused(tmp_path):
    """路徑打錯時 peft 會把它當成 Hub 上的 repo 去下載，要在載入底模前就擋下來。"""
    with pytest.raises(SystemExit):
        train_torch.args(["data", "--out", str(tmp_path / "new"), "--init-adapter", str(tmp_path / "old/best")])


def test_rank_with_init_adapter_is_refused(tmp_path):
    """接著練時 rank 照舊的 LoRA，另外給 --rank 不會生效，不要讓人以為換了。"""
    best = _old_lora(tmp_path)
    with pytest.raises(SystemExit):
        train_torch.args(["data", "--out", str(tmp_path / "new"), "--init-adapter", str(best), "--rank", "8"])


def test_rank_defaults_to_16():
    assert train_torch.args(["data", "--out", "o"]).rank == 16


def test_init_adapter_on_another_base_model_is_refused(tmp_path):
    """舊的 LoRA 是在 0.5B 上練的，卻忘了給 --model：要在把底模載上 GPU 之前就擋下來。"""
    best = _old_lora(tmp_path, base="Qwen/Qwen2.5-0.5B-Instruct")
    with pytest.raises(SystemExit):
        train_torch.args(["data", "--out", str(tmp_path / "new"), "--init-adapter", str(best)])


def test_init_adapter_base_model_from_a_local_folder_matches_by_name(tmp_path):
    """舊的 LoRA 若是從本機資料夾的底模練的，名字一樣就算同一個。"""
    best = _old_lora(tmp_path, base="/root/models/Qwen2.5-0.5B-Instruct")
    a = train_torch.args(["data", "--out", str(tmp_path / "new"), "--init-adapter", str(best),
                          "--model", "Qwen/Qwen2.5-0.5B-Instruct"])
    assert a.init_adapter == best
