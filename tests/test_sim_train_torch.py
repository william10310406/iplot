"""tools/simulate/train_torch.py 的參數：gradient checkpointing 預設開，小模型可以關掉。"""

import importlib.util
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
            def from_pretrained(model, path, is_trainable=False):
                fake.calls.append(("load", path, is_trainable))
                return model

        self.PeftModel = PeftModel

    def LoraConfig(self, **kw):
        return kw

    def get_peft_model(self, model, cfg):
        self.calls.append(("new", cfg["r"]))
        return model


def test_init_adapter_continues_from_old_lora(monkeypatch):
    fake = _FakePeft()
    monkeypatch.setitem(__import__("sys").modules, "peft", fake)
    train_torch.lora(object(), train_torch.args(["data", "--out", "o", "--init-adapter", "old/best"]))
    assert fake.calls == [("load", str(Path("old/best")), True)]


def test_without_init_adapter_starts_a_new_lora(monkeypatch):
    fake = _FakePeft()
    monkeypatch.setitem(__import__("sys").modules, "peft", fake)
    train_torch.lora(object(), train_torch.args(["data", "--out", "o", "--rank", "8"]))
    assert fake.calls == [("new", 8)]


def test_init_adapter_inside_out_is_refused(tmp_path):
    """接著練時 --out 跟舊的同一個資料夾，第一次 eval 就會把舊的 best 蓋掉，要先擋下來。"""
    with pytest.raises(SystemExit):
        train_torch.args(["data", "--out", str(tmp_path), "--init-adapter", str(tmp_path / "best")])


def test_rank_with_init_adapter_is_refused():
    """接著練時 rank 照舊的 LoRA，另外給 --rank 不會生效，不要讓人以為換了。"""
    with pytest.raises(SystemExit):
        train_torch.args(["data", "--out", "o", "--init-adapter", "old/best", "--rank", "8"])


def test_rank_defaults_to_16():
    assert train_torch.args(["data", "--out", "o"]).rank == 16
