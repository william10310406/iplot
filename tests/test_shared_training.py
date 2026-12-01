"""「共同訓練」把 .local/events/ 的使用紀錄送到 Google 雲端硬碟共用資料夾，寫不進去改送私有 GitHub repo（D182）。"""

import importlib.util
import json
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("shared_training", ROOT / "modules" / "共同訓練" / "iplot.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


class App:
    def __init__(self, home, folder, yes=True, answer=None):
        self.home, self.module = home, types.SimpleNamespace(folder=folder)
        self.yes, self.answer, self.logs, self.confirms, self.asks = yes, answer, [], [], []

    def log(self, text):
        self.logs.append(text)

    def confirm(self, prompt):
        self.confirms.append(prompt)
        return self.yes

    def ask(self, prompt, default=""):
        self.asks.append(prompt)
        return self.answer


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "find_drive", lambda user_home=None: None)
    home, folder, drive = tmp_path / "iplot", tmp_path / "iplot" / "modules" / "共同訓練", tmp_path / "drive"
    (home / ".local" / "events").mkdir(parents=True)
    folder.mkdir(parents=True)
    drive.mkdir()
    return home, folder, drive


def events(home, name, *lines, tail=""):
    with open(home / ".local" / "events" / name, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines) + tail)


def sent_to(drive):
    return {p.name: p.read_text(encoding="utf-8") for p in drive.glob("*/*.jsonl")}


def test_nothing_is_sent_until_the_user_has_been_told(setup):
    home, folder, drive = setup
    events(home, "2026-12-01.jsonl", {"module": "甲"})
    app = App(home, folder, yes=False, answer=str(drive))
    mod.run(app)
    assert app.confirms and "不會公開" in app.confirms[0] and not sent_to(drive) and not (folder / ".local").exists()


def test_only_new_complete_lines_are_sent_and_nothing_twice(setup):
    home, folder, drive = setup
    events(home, "2026-12-01.jsonl", {"module": "甲"}, tail='{"module": "寫到一半')
    app = App(home, folder, answer=str(drive))
    mod.run(app)
    assert sent_to(drive) == {"2026-12-01.jsonl": '{"module": "甲"}\n'}
    with open(home / ".local" / "events" / "2026-12-01.jsonl", "a", encoding="utf-8") as f:
        f.write('"}\n')
    events(home, "2026-12-02.jsonl", {"module": "乙"})
    mod.run(app)
    assert sent_to(drive) == {"2026-12-01.jsonl": '{"module": "甲"}\n{"module": "寫到一半"}\n', "2026-12-02.jsonl": '{"module": "乙"}\n'}
    assert len(app.confirms) == 1 and len(app.asks) == 1  # 說過、問過就不再問
    mod.run(app)
    assert app.logs[-1] == "沒有新的使用紀錄要送。"
    settings = json.loads((folder / ".local" / "設定.json").read_text(encoding="utf-8"))
    assert [p.name for p in drive.iterdir()] == [settings["id"]]  # 資料夾用隨機代號，不用帳號名稱


def test_the_user_name_and_paths_are_masked():
    line = '{"module": "/Users/william/iplot/x", "who": "william"}'
    assert mod.mask(line, "william", ["/Users/william", "/Users/william/iplot"]) == '{"module": "<路徑>/x", "who": "<使用者名稱>"}'


def test_github_is_the_fallback_when_drive_cannot_be_written(setup, monkeypatch):
    home, folder, drive = setup
    mod.save(folder, {"told": True, "drive": str(drive / "沒接上的硬碟"), "token": "t"})
    events(home, "2026-12-01.jsonl", {"module": "甲"})
    calls = []
    monkeypatch.setattr(mod, "to_github", lambda *a: calls.append(a))
    app = App(home, folder)
    mod.run(app)
    assert calls and calls[0][2:] == ("2026-12-01.jsonl", 0, '{"module": "甲"}\n') and "GitHub" in app.logs[-1]


def test_what_cannot_be_sent_stays_for_next_time(setup, monkeypatch):
    home, folder, drive = setup
    mod.save(folder, {"told": True, "token": "t"})
    events(home, "2026-12-01.jsonl", {"module": "甲"})

    def offline(*a):
        raise OSError("連不上網路")

    monkeypatch.setattr(mod, "to_github", offline)
    app = App(home, folder)
    mod.run(app)
    assert "下次按再送" in app.logs[-1] and "連不上網路" in app.logs[-1]
    assert mod.load(folder)["sent"] == {}


def test_the_shared_folder_is_found_in_google_drive(tmp_path):
    (tmp_path / "Library" / "CloudStorage" / "GoogleDrive-a@b.c" / "我的雲端硬碟" / mod.FOLDER).mkdir(parents=True)
    assert mod.find_drive(tmp_path).name == mod.FOLDER
    assert mod.find_drive(tmp_path / "沒有") is None


def test_github_gets_one_new_file_per_piece():
    seen = []

    class Done:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    mod.to_github("tok", "abc", "2026-12-01.jsonl", 42, "x\n", opener=lambda r, timeout: seen.append(r) or Done())
    (request,) = seen
    assert request.get_method() == "PUT" and request.full_url.endswith(f"/repos/{mod.REPO}/contents/events/abc/2026-12-01-42.jsonl")
    assert request.headers["Authorization"] == "Bearer tok" and json.loads(request.data)["content"] == "eAo="


def test_windows_line_endings_become_plain_newlines(setup):
    home, folder, drive = setup
    (home / ".local" / "events" / "2026-12-01.jsonl").write_bytes(b'{"a": 1}\r\n')
    mod.run(App(home, folder, answer=str(drive)))
    assert [p.read_bytes() for p in drive.glob("*/*.jsonl")] == [b'{"a": 1}\n']
