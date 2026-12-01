"""共同訓練：把 iPLoT 記下的使用紀錄（iPLoT 資料夾的 .local/events/，D182）交到大家共用的地方，讓共用的小模型靠大家一起變聰明（D183）。
送的只有核心記的那幾個欄位：哪個模組、哪一版、誰叫了誰、成不成功、花多久；沒有你輸入的文字、檔名。送之前再把這台電腦的使用者名稱、路徑遮掉。
送到哪裡：Google 雲端硬碟的共用資料夾為主（裝 Google 雲端硬碟電腦版，資料夾會出現在 Finder 裡）；沒設好或寫不進去，改送私有 GitHub repo（要一把 token）。
兩個都送不了：紀錄留在本機，下次按再從沒送的地方接著送，一筆都不會少。"""

import base64
import getpass
import json
import os
import secrets
import urllib.request
from pathlib import Path

ICON = "🧠"
FOLDER = "iPLoT 共同訓練"  # William 共用出來的 Google 雲端硬碟資料夾；加捷徑到「我的雲端硬碟」才會同步到電腦上
REPO = "william10310406/iplot-data"  # 備案：私有 repo，token 由 William 另外發
SETTINGS = (".local", "設定.json")  # {"told", "id", "drive", "token", "sent": {檔名: 送到第幾個 byte}}
TELL = ("iPLoT 會把使用紀錄交給大家共用的模型訓練：哪個模組、哪一版、誰叫了誰、成不成功、花多久。\n"
        "不送你輸入的文字和檔名，使用者名稱、路徑也會遮掉。紀錄會放在 iPLoT 的 Google 雲端硬碟共用資料夾"
        f"（備案是私有的 GitHub repo {REPO}），不會公開。\n\n按「確定」開始送；按「取消」這次不送，下次按再問。")
ASK_DRIVE = (f"找不到 Google 雲端硬碟裡的「{FOLDER}」。請在雲端硬碟網頁的「與我共用」找到它、按右鍵「整理 → 新增捷徑」"
             "放進「我的雲端硬碟」，等它同步到電腦上。\n或者直接貼上它在這台電腦上的位置（留空就先跳過）：")


def load(folder: Path) -> dict:
    try:
        value = json.loads(Path(folder, *SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def save(folder: Path, settings: dict) -> None:
    path = Path(folder, *SETTINGS)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def find_drive(user_home: Path | None = None) -> Path | None:
    """Google 雲端硬碟電腦版把每個帳號掛在 ~/Library/CloudStorage/GoogleDrive-<帳號>/（macOS）；Windows 是一個磁碟機代號，要使用者自己貼。"""
    try:
        accounts = sorted(Path(user_home or Path.home(), "Library", "CloudStorage").glob("GoogleDrive-*"))
    except OSError:
        return None
    for account in accounts:
        for mine in ("My Drive", "我的雲端硬碟"):
            if (found := account / mine / FOLDER).is_dir():
                return found
    return None


def mask(line: str, user: str, homes: list[str]) -> str:
    """紀錄裡本來就沒有內容；保險起見，這台電腦的路徑與使用者名稱再遮一次（同「回報與討論」的 redact 用的記號）。"""
    for home in sorted(homes, key=len, reverse=True):
        if home:
            line = line.replace(home, "<路徑>")
    return line.replace(user, "<使用者名稱>") if len(user) >= 3 else line


def unsent(events: Path, sent: dict) -> list[tuple[str, int, str]]:
    """[(檔名, 送完之後的位置, 還沒送的那幾行)]：只拿寫完的行（最後一行沒換行的是核心還在寫，下次再送）。"""
    out = []
    for path in sorted(events.glob("*.jsonl")):
        start = sent.get(path.name, 0)
        try:
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read()
        except OSError:
            continue
        data = data[:data.rfind(b"\n") + 1]
        if data:
            out.append((path.name, start + len(data), data.decode("utf-8", "replace").replace("\r\n", "\n")))  # Windows 寫的是 \r\n
    return out


def to_drive(drive: Path, who: str, name: str, text: str) -> None:
    folder = Path(drive, who)
    folder.mkdir(exist_ok=True)
    with open(folder / name, "a", encoding="utf-8", newline="") as f:  # 一律 \n，不讓 Windows 再加 \r
        f.write(text)


def to_github(token: str, who: str, name: str, start: int, text: str, opener=urllib.request.urlopen) -> None:
    """每一段一個新檔（不覆蓋、不用先拿 sha）：events/<這台電腦>/<日期>-<從第幾個 byte>.jsonl。"""
    url = f"https://api.github.com/repos/{REPO}/contents/events/{who}/{name.removesuffix('.jsonl')}-{start}.jsonl"
    body = json.dumps({"message": f"使用紀錄 {who} {name}", "content": base64.b64encode(text.encode()).decode()}).encode()
    request = urllib.request.Request(url, body, method="PUT", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "iPLoT"})
    with opener(request, timeout=20):
        pass


def run(app):
    folder, settings = app.module.folder, load(app.module.folder)
    if not settings.get("told"):
        if not app.confirm(TELL):
            return app.log("這次沒有送使用紀錄。")
        settings["told"] = True
    settings.setdefault("id", secrets.token_hex(8))  # 這台電腦的代號：隨機的，不是帳號名稱
    drive = settings.get("drive") or find_drive()
    if not drive and not settings.get("token") and not settings.get("asked"):
        drive, settings["asked"] = (app.ask(ASK_DRIVE) or "").strip() or None, True
    settings["drive"] = str(drive) if drive else None
    user, homes = getpass.getuser(), [str(Path.home()), str(app.home), os.path.expanduser("~")]
    sent, where, failed = settings.setdefault("sent", {}), set(), []
    for name, end, text in unsent(Path(app.home, ".local", "events"), sent):
        text = mask(text, user, homes)
        try:
            if not drive:
                raise OSError("沒有設 Google 雲端硬碟")
            to_drive(Path(drive), settings["id"], name, text)
            where.add("Google 雲端硬碟")
        except OSError as drive_error:
            if not settings.get("token"):
                failed.append(f"{name}（{drive_error}）")
                continue
            try:
                to_github(settings["token"], settings["id"], name, sent.get(name, 0), text)
                where.add("GitHub")
            except OSError as error:
                failed.append(f"{name}（{error}）")
                continue
        sent[name] = end
    save(folder, settings)
    if where:
        app.log(f"使用紀錄送到 {'、'.join(sorted(where))} 了，謝謝你一起讓模型變聰明。")
    if failed:
        app.log("有些使用紀錄這次沒送出去，留在本機，下次按再送：" + "；".join(failed)
                + f"。要設 GitHub 備案，把 William 給你的 token 寫進 {Path(folder, *SETTINGS)} 的 \"token\"。")
    elif not where:
        app.log("沒有新的使用紀錄要送。")
