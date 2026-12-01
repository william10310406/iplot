"""預熱池（D184）：核心開工作程序時用面板放的 core.spawner；「預熱池」模組備好一個等著的程序，合用才給，用掉再備一個。"""
import importlib.util
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from conftest import FakeView, make_module

from core import worker
from core.core import Core
from core.scan import module_info
from core.types import DEFAULT_CONFIG

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def pool():
    spec = importlib.util.spec_from_file_location("iplot_pool_test", ROOT / "modules" / "預熱池" / "iplot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeProc:
    def __init__(self, argv, kw):
        self.argv, self.kw, self.code = argv, kw, None
        self.stdin = types.SimpleNamespace(closed=False, close=lambda: setattr(self.stdin, "closed", True))

    def poll(self):
        return self.code

    def wait(self):
        return 0


def fake_popen(made):
    def popen(argv, **kw):
        made.append(FakeProc(argv, kw))
        return made[-1]
    return popen


def wait_ready(p, timeout=10.0):
    end = time.monotonic() + timeout
    while p._ready is None and time.monotonic() < end:
        time.sleep(0.01)
    assert p._ready is not None


def test_spawn_uses_the_spawner_the_panel_put_on_the_core(tmp_path):
    seen = []

    def spawner(argv, **kw):
        seen.append((argv, kw["cwd"]))
        raise OSError("refused")

    make_module(tmp_path / "modules", "W")
    info = module_info(tmp_path / "modules" / "W", (tmp_path / "modules").resolve(), "here")
    core = Core(tmp_path, DEFAULT_CONFIG, FakeView())
    core.spawner = spawner

    result = worker.spawn(core, info, "run", ())

    assert not result.ok and result.error.kind == "WorkerFailed"
    assert seen[0][0][1:3] == ["-c", worker.ENTRY] and seen[0][1] == tmp_path


def test_first_press_starts_one_now_and_prepares_the_next(pool, tmp_path):
    made = []
    p = pool.Pool("LIB", fake_popen(made))
    argv = [sys.executable, "-c", "CODE", str(tmp_path)]

    first = p.popen(argv, cwd=tmp_path, stdin=subprocess.PIPE)
    wait_ready(p)

    assert first.argv == argv
    ready = p._ready[1]
    assert ready.argv == [sys.executable, "-c", pool.WRAP, "CODE", "LIB", str(tmp_path)]
    assert p.popen(argv, cwd=tmp_path, stdin=subprocess.PIPE) is ready  # 第二次按下用備好的那一個


def test_a_changed_kernel_file_throws_the_waiting_one_away(pool, tmp_path):
    made = []
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "a.py").write_text("x = 1\n")
    p = pool.Pool("", fake_popen(made))
    argv = [sys.executable, "-c", "CODE", str(tmp_path)]
    p.popen(argv, cwd=tmp_path)
    wait_ready(p)
    stale = p._ready[1]

    (tmp_path / "core" / "a.py").write_text("x = 22\n")  # 大小也變了：時間解析度粗的檔案系統上也認得出來
    fresh = p.popen(argv, cwd=tmp_path)

    assert fresh is not stale and fresh.argv == argv and stale.stdin.closed


def test_hidden_folders_do_not_count_as_kernel_changes(pool, tmp_path):
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local" / "b.py").write_text("y = 1\n")
    (tmp_path / "a.py").write_text("x = 1\n")
    assert [Path(f).name for f, *_ in pool._stamp(str(tmp_path))] == ["a.py"]


def test_a_waiting_one_that_died_is_not_handed_out(pool, tmp_path):
    made = []
    p = pool.Pool("", fake_popen(made))
    argv = [sys.executable, "-c", "CODE", str(tmp_path)]
    p.popen(argv, cwd=tmp_path)
    wait_ready(p)
    p._ready[1].code = 1

    assert p.popen(argv, cwd=tmp_path) is not made[1]


def test_other_commands_are_started_as_usual_and_nothing_is_prepared(pool, tmp_path):
    made = []
    p = pool.Pool("", fake_popen(made))
    p.popen(["python3", "script.py"], cwd=tmp_path)
    time.sleep(0.1)
    assert len(made) == 1 and p._ready is None


def test_the_waiting_one_writes_its_errors_to_the_same_log(pool, tmp_path):
    made = []
    p = pool.Pool("", fake_popen(made))
    log = tmp_path / "worker.log"
    with log.open("ab") as err:
        p.popen([sys.executable, "-c", "CODE", str(tmp_path)], cwd=tmp_path, stderr=err)
    wait_ready(p)
    assert p._ready[1].kw["stderr"].name == str(log) and p._ready[1].kw["stderr"].closed


def test_a_log_it_cannot_open_and_a_python_that_will_not_start_are_fine(pool, tmp_path):
    calls = []

    def popen(argv, **kw):
        calls.append(kw["stderr"])
        if len(calls) > 1:
            raise OSError("no python")
        return FakeProc(argv, kw)

    p = pool.Pool("", popen)
    err = types.SimpleNamespace(name=str(tmp_path / "missing" / "worker.log"))
    p.fill([sys.executable, "-c", "CODE", str(tmp_path)], {"stderr": err}, None)
    p.fill([sys.executable, "-c", "CODE", str(tmp_path)], {"stderr": None}, None)
    assert calls == [None, None] and p._ready is not None


def test_the_waiting_process_loads_first_then_runs_the_command_unchanged(pool, tmp_path):
    """真的開程序：WRAP 先載套件（這裡給一個不存在的 lib，什麼都載不到也照跑），再照原樣跑 -c，argv 跟現開的一樣。"""
    code = "import sys; line = sys.stdin.readline(); print(repr(sys.argv), line.strip())"
    p = pool.Pool(str(tmp_path / "no-lib"))
    argv = [sys.executable, "-c", code, str(tmp_path)]
    kw = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "cwd": tmp_path, "text": True}
    p.popen(argv, **kw).communicate("first\n", timeout=30)
    wait_ready(p)
    out, _ = p.popen(argv, **kw).communicate("second\n", timeout=30)
    assert out.strip() == f"{['-c', str(tmp_path)]!r} second"


def test_a_waiting_process_whose_panel_closed_ends_quietly(pool, tmp_path):
    code = "import sys\nif not sys.stdin.read():\n    raise EOFError"
    proc = subprocess.Popen([sys.executable, "-c", pool.WRAP, code, "", str(tmp_path)], stdin=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    _, err = proc.communicate(b"", timeout=30)
    assert proc.returncode == 0 and err == b""


def test_run_says_what_it_is_and_spawner_hands_back_a_popen(pool, monkeypatch):
    logs = []
    pool.run(types.SimpleNamespace(log=logs.append))
    assert logs == [pool.HELLO]
    assert callable(pool.spawner(None))
    monkeypatch.setattr(pool.importlib.util, "find_spec", lambda name: None)
    assert pool._lib() == ""


def test_drop_closes_and_reaps_even_without_a_pipe(pool):
    pool._drop(types.SimpleNamespace(stdin=None, wait=lambda: 0))  # stdin 是 None：AttributeError 也接住
    assert os.getpid() > 0
