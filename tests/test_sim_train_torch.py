"""tools/simulate/train_torch.py 的參數：gradient checkpointing 預設開，小模型可以關掉。"""

import importlib.util
from pathlib import Path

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
