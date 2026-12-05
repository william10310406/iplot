"""組裝與編排：持有設定、畫面與記憶，把面板上的動作接到底層的檔案。"""

import contextlib
import hashlib
import importlib.util
import json
import runpy
import secrets
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from . import events, history, memory, neuron, runner, scan
from .app import App
from .create import AlreadyExists, BadName, new_module
from .errors import describe, from_exception, reason
from .text import T
from .types import DEFAULT_CONFIG, Config, ErrorInfo, Group, ModuleInfo, Result, Root


class View(Protocol):
    """面板要做到的事：ui/ 裡的面板實作，測試用 FakeView。show 收到最上層的每一組；
    面板停在哪一層、麵包屑怎麼排是面板自己的事，核心不記（D177）。"""

    def show(self, groups: tuple[Group, ...]) -> None: ...
    def log(self, text: str) -> None: ...
    def report(self, error: ErrorInfo) -> None: ...
    def ask(self, prompt: str, default: str = "") -> str | None: ...
    def confirm(self, prompt: str) -> bool: ...
    def page(self, title: str, html: str, api: object | None) -> None: ...
    def choose_files(self) -> list[Path]: ...
    def choose_folder(self) -> Path | None: ...


def _strs(value: object) -> bool:
    return isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value)


def load_config(path: Path) -> tuple[Config, ErrorInfo | None]:
    """執行 config.py 取出設定，缺的用預設值補；壞了或型別不對就整份用預設值，並回報錯在哪。"""
    if not path.exists():
        return DEFAULT_CONFIG, None
    try:
        ns = runpy.run_path(str(path))
    except (Exception, SystemExit) as exc:  # noqa: BLE001  規格 §11 允許的三處之一
        return DEFAULT_CONFIG, from_exception(exc, None, "config")
    d, get = DEFAULT_CONFIG, ns.get
    roots, editor, keep = get("ROOTS", d.roots), get("EDITOR", d.editor), get("HISTORY_KEEP", d.history_keep)
    update, workshop, neurons = get("UPDATE_URL"), get("WORKSHOP_URL"), get("NEURONS", d.neurons)
    for name, ok, expected in [("ROOTS", _strs(roots), "list[str]"),
                               ("EDITOR", editor is None or (_strs(editor) and len(editor) > 0),
                                "None | non-empty list[str]"),
                               ("HISTORY_KEEP", type(keep) is int and keep >= 1, "int >= 1"),
                               ("UPDATE_URL", isinstance(update, str | None), "None | str"),
                               ("WORKSHOP_URL", isinstance(workshop, str | None), "None | str"),
                               ("NEURONS", isinstance(neurons, bool), "bool")]:
        if not ok:
            message = T["config_type"].format(name=name, expected=expected)
            return d, ErrorInfo("TypeError", message, path, None, "", "config", None)
    for s in roots:
        if scan.home_path(s) is None:  # 「~Desktop」：少了斜線，各平台都算壞
            return d, ErrorInfo("ValueError", T["bad_root"].format(entry=s), path, None, "", "config", None)
    return Config(tuple(roots), None if editor is None else tuple(editor), keep, update, workshop, neurons), None


class Core:
    """iPLoT 的編排：重掃、按下、依名稱執行、依角色找模組（D159）、新增、回報核心錯誤。
    separate：每按一次另開一個工作程序跑（D161，網頁面板用）；remote：自己就是工作程序，對主程序發問的函式。"""

    panel_api = 2  # 面板（提供 main、run.outside 的模組）能碰的核心成員，見 docs/api.md「面板介面」；只加不減，要拿掉就升（D175）
    up: Callable[[], None] | None = None  # 第一次畫出模組時叫一次（ui/start.py 設的：把這一份核心記成開得起來的，D173）

    def __init__(self, home: Path, config: Config, view: View, safe: bool = False,
                 separate: bool = False, remote: Any = None) -> None:
        self.home, self.config, self.view, self.safe = home, config, view, safe
        self.separate, self.remote = separate, remote
        self.memories = memory.Memories(memory.read, fresh=True)  # app.memory：各模組 .local/memory.json（D181）
        self.events: list[dict] = []  # 工作程序裡記的事件，結束時交回主程序寫（D182）
        self._told: set[tuple] = set()  # 說過的「同一個角色有好幾個模組提供」（D185）
        self._declined: set[Path] = set()  # 這次執行期間答了「不允許」的外來模組（有 .origin），不再問
        self.shown: tuple[Group, ...] = ()  # 上一次重掃畫出來的最上層，神經元從這裡挑能亮的，不必每按一次就重掃（D194）
        self.last: tuple[ModuleInfo, float] | None = None  # 最後按下的模組與時間：下一次按下時，它通往那一顆的連結加強（D194）
        self._neuron_lock, self._last_lock, self._seq = threading.Lock(), threading.Lock(), 0  # 兩把鎖都不在裡面叫面板
        self._mute, self._lit = set(), False  # _mute：神經元讀寫出過錯、已經記過的模組資料夾；_lit：畫面上還亮著
        self.running, self._pending = [], False  # running：正在執行的模組（ModuleInfo），最裡面的在最後；app.page 被呼叫時 running[-1] 就是開頁面的那一個

    def roots(self) -> list[Root]:
        """要掃的根目錄；安全模式只掃 modules。"""
        return scan.roots_from_config(self.home, ("modules",) if self.safe else self.config.roots)

    def rescan(self) -> None:
        """重掃最上層並交給面板重畫；模組執行中只先記著，等執行結束才做。工作程序裡交給主程序做。"""
        if self.remote is not None:
            return self.remote("rescan")
        if self.running and not self.separate:
            self._pending = True
            return
        self.shown = self.top()
        self.view.show(self.shown)
        if (up := Core.up) is not None:  # 開機後第一次畫出模組：這一份核心開得起來，交回開機那一層（ui/start.py）記下來（D173）
            Core.up = None
            up()

    def top(self) -> tuple[Group, ...]:
        """每個根目錄最上層的模組，一個根目錄一組；每次都重新看磁碟。"""
        return tuple(scan.find_modules(self.roots()))

    @staticmethod
    def children_of(info: ModuleInfo) -> tuple[ModuleInfo, ...]:
        """info 底下的模組（面板進到下一層時顯示的）；每次都重新看磁碟。"""
        return tuple(scan.find_children(info.folder, info.root))

    def press(self, info: ModuleInfo, handler: str = "run", args: tuple = (),
              quiet: bool = False, role: str | None = None) -> Result:
        """面板或使用者按下 info（見 _press）；別的模組用 app.run／app.start 叫的走 _press(user=False)，不算進神經元的連結（D194）。"""
        return self._press(info, handler, args, quiet, role)

    def _press(self, info: ModuleInfo, handler: str = "run", args: tuple = (),
               quiet: bool = False, role: str | None = None, *, user: bool = True) -> Result:
        """執行模組：先存快照再交給 runner，結果寫進訊息區；執行中收到的重掃延到結束才做。
        quiet 只省掉「完成」那一行，快照、輸出、錯誤照舊。role：因為哪個角色被叫的（記進事件，D182）。
        模組資料夾裡有空檔案 .unconfirmed（裝它進來的模組放的，例如工作坊）時先問一次：取消就不執行，確定就拿掉標記（D59）。核心不管是誰放的。"""
        if info.min_api > App.api_version:  # 要的指令集比這個核心新：不跑，說要更新（D161）
            message = T["needs_api"].format(title=info.title, need=info.min_api, have=App.api_version)
            error = ErrorInfo("NeedsNewerIPLoT", message, info.file, None, "", "module", info.name)
            self.view.report(error)
            return Result(False, error, 0.0, "")
        marker = info.folder / ".unconfirmed"
        if marker.exists() and not self.view.confirm(T["confirm_foreign"].format(title=info.title)):
            self.view.log(T["cancelled"].format(title=info.title))
            return Result(False, None, 0.0, "")
        with contextlib.suppress(OSError):  # 拿不掉（唯讀）：照常執行，只是下次還會再問
            marker.unlink(missing_ok=True)
        caller = self.running[-1] if self.running and not self.separate else None  # 主程序裡好幾個同時在跑：猜不準就不記
        if neural := user and role is None and handler == "run" and self.remote is None and self.config.neurons:
            with self._last_lock:  # 照按下的順序記，不照跑完的順序：開頁面的模組要等視窗關掉才跑完（D194）
                before, at = self.last, time.time()
                self.last = (info, at)
        self.running.append(info)
        try:
            try:
                history.snapshot(info.file, self.config.history_keep)
            except OSError as exc:
                self.view.log(T["snapshot_failed"].format(message=self._why(exc)))
            if self.separate:
                from . import worker  # worker 也 import 這個檔，放在這裡才不會循環
                result = worker.spawn(self, info, handler, args)
            else:
                result = runner.run_module(info, App(self, info), handler, args)
                if self.remote is None:  # 工作程序裡不寫：變了的交回主程序寫
                    self.keep(*self.memories.changed())
            self.note([events.record(info, handler, role, caller, args, result)])
            for line in result.output.splitlines():
                self.view.log(line)
            if result.error:
                self.view.report(result.error)
            elif not quiet:
                self.view.log(T["done"].format(title=info.title, seconds=result.duration))
            if neural:
                try:  # 出錯的那一次不算，只把上一次的亮光熄掉，不讓人以為是它提的
                    if result.ok:
                        self.fire(info, before, at)
                    else:
                        self.dark(info, before, at)
                except Exception as exc:  # noqa: BLE001  面板的 signal 是別人的程式：出什麼錯都不讓成功的按下變成錯誤
                    self._neuron_failed(info.folder, exc)  # 面板或核心自己的錯：照錯誤的種類分開記一次
            return result
        finally:
            self.running.remove(info)
            if not self.running and self._pending:
                self._pending = False
                self.rescan()

    def fire(self, info: ModuleInfo, last: tuple[ModuleInfo, float] | None, now: float) -> None:
        """每顆神經元自己記、自己發訊號（D194）：last（在 info 之前按的那一顆與時間）通往 info 的連結加強，info 照它自己的記憶亮起別的模組，
        面板有 signal 就畫出來，訊息區由它說一句想試什麼。核心只照 neuron 的規則交接，不看內容；寫不了就這次不亮。"""
        parent = scan.parent_of(info, self.roots())  # 跟面板同一層：最上層從上次重掃的結果拿，不每按一次就重掃
        here = self.children_of(parent) if parent else [m for g in (self.shown or self.top()) for m in g.modules]
        everyone = [m.name for m in here]
        mods = {m.name: m for m in here if everyone.count(m.name) == 1}  # 這一層有同名的就都不提：連結用名字記，分不出是哪一個
        with self._neuron_lock:  # 兩個按下同時結束：一次只交接一個，連結次數不會掉
            if last and last[0].folder != info.folder and now - last[1] <= neuron.FRESH.total_seconds():
                try:  # 上一顆寫不了（唯讀的位置、剛被移走）不連累這一顆
                    neuron.write(mind := self._mind(last[0].folder), neuron.mark(neuron.learn(neuron.read(mind), info.name), last[1]))
                except (OSError, ValueError, ArithmeticError) as exc:
                    self._neuron_failed(last[0].folder, exc)
            lit, said = [], None
            try:
                mind = self._mind(info.folder)
                state, seed, names = neuron.read(mind), secrets.randbits(32), sorted(set(mods) - {info.name})
                has_memory = "seen" in state or bool(state.get("out"))  # 已經有記憶的模組每次被按都記下時間（D198）；空的 out 不算
                pulls = {n: self._pull(mods[n].folder, now) for n in names} if neuron.ready(state, names) else {}  # 還沒有想法就不去問鄰居；收到的每一顆照自己的記憶回應
                replay = {"rule": 2, "t": now, "seed": seed, "eps": state.get("eps", neuron.EPS), "out": dict(state.get("out") or {}), "names": names, "pull": pulls}
                lit = neuron.fire(state, names, seed, pulls)  # 只提這一層現在還在的；不在的連結留著不丟
                said = next((x for x in lit if x["dice"]), lit[0] if lit else None)
                if (settled := neuron.settle(state)) | bool(said) | has_memory:  # 沒有記憶、沒有想法、也沒有要結算的就不寫：沒被接著用過的模組不多一個 .local
                    state["said"] = {"to": said["name"], "dice": said["dice"]} if said else None
                    neuron.write(mind, neuron.mark(state, now), {**replay, "lit": lit} if lit or settled else None)  # 抽籤前的 eps、out、候選都記下：拿這一筆就能重算；只記時間的不寫，免得把評估要用的擠掉
            except (OSError, ValueError, ArithmeticError) as exc:  # 不擋模組；這次不亮，但照樣發空的訊號把上一次的熄掉
                lit, said = [], None
                self._neuron_failed(info.folder, exc)
            self._lit, self._seq = bool(lit), self._seq + 1  # _lit：失敗的按下只在還亮著時才去熄；_seq：哪一份訊號是最新的
            seq = self._seq
        # 出了鎖才叫面板（面板卡住也不擋下一次按下）；已經有更新的一份就不送（盡量不讓舊的蓋掉新的，同時跑完的極少數時候仍可能，下一次按下就換掉）
        sent = [{**x, "folder": str(mods[x["name"]].folder)} for x in lit]  # 帶上資料夾：面板照它對，不再照名字猜
        if said:  # 它提的那一顆帶著它說的那句話，面板照這一筆顯示、「試試」也跑這一顆（D200）
            sent[lit.index(said)]["says"] = T["neuron_dice" if said["dice"] else "neuron_says"].format(title=info.title, other=mods[said["name"]].title)
        self._send(info, sent, seq)

    def dark(self, info: ModuleInfo, before: tuple[ModuleInfo, float] | None, at: float) -> None:
        """失敗的按下不算：之後也沒人按的話，「上一顆」退回 before；畫面上還亮著上一顆的提議就熄掉，不讓人以為是 info 提的。
        跟 fire 一樣出了鎖才叫面板，比它新的訊號已經送了就盡量不送。"""
        with self._last_lock:
            if self.last == (info, at):
                self.last = before
        with self._neuron_lock:
            if not self._lit:
                return
            self._lit, self._seq = False, self._seq + 1
            seq = self._seq
        self._send(info, [], seq)

    def _mind(self, folder: Path, make: bool = True) -> Path:
        """這顆神經元的記憶放哪：平常是模組自己的資料夾；從工作坊裝來的（有 .origin）放 iPLoT 自己的 .local/neurons/，
        不放進別人寫的模組的資料夾，免得跟著它被打包、上傳。這不是沙盒：模組跟使用者同一個身分在跑，真要讀還是讀得到。"""
        if not (folder / ".origin").exists():
            return folder
        mind = self.home / ".local" / "neurons" / hashlib.sha256(str(folder).encode()).hexdigest()[:16]
        if make:  # 只是問它多想被用（make=False）就不替它建資料夾
            mind.mkdir(parents=True, exist_ok=True)
        return mind

    def _pull(self, folder: Path, now: float) -> float:
        """同一層的一顆多想回應（照它自己的記憶）；讀不了就當不偏不倚，錯記在它身上，不連累被按的那一顆。"""
        try:
            return neuron.pull(neuron.read(self._mind(folder, make=False)), now)
        except (OSError, ValueError, ArithmeticError) as exc:
            self._neuron_failed(folder, exc)
            return 1.0

    def _send(self, info: ModuleInfo, lit: list, seq: int) -> None:
        """在鎖外把訊號交給面板，它提的那一顆帶著那句話（says）由面板單獨顯示（D200）；比它新的已經有了就不送。面板沒有 signal 就在訊息區說那句話。"""
        signal = getattr(self.view, "signal", None)
        if signal is None:
            for x in lit:
                if "says" in x:
                    self.view.log(x["says"])
        elif seq == self._seq:
            signal(info, lit)

    def _neuron_failed(self, folder: Path, exc: Exception) -> None:
        """神經元讀寫出錯：原因記進 logs/iplot.log；同一個資料夾同一種錯只記一次，不每按一次就洗版。"""
        if (key := (folder, type(exc).__name__)) not in self._mute:
            self._mute.add(key)
            self._note(f"neuron {folder}: {exc!r}")

    def keep(self, found: dict, bad: list) -> None:
        """把變了的 memory 寫進各模組的 .local/memory.json（D181）；有不是 JSON 的值、寫不了的，訊息區說一句。"""
        for folder in bad:
            self.view.log(T["memory_not_json"].format(name=Path(folder).name))
        for folder, text in found.items():
            try:
                memory.write(folder, text)
            except OSError as exc:
                self.view.log(T["memory_failed"].format(name=Path(folder).name, message=self._why(exc)))

    def note(self, found: list) -> None:
        """記事件（D182）：工作程序裡先留著、結束時交回；主程序寫進 .local/events/。寫不了只說一次，不擋模組。"""
        if self.remote is not None:
            return self.events.extend(found)
        try:
            events.write(self.home, found)
        except OSError as exc:
            if not getattr(self, "_quiet_events", False):
                self._quiet_events = True
                self.view.log(T["events_failed"].format(message=self._why(exc)))
        return None

    def start(self, info: ModuleInfo) -> None:
        """開始跑 info，不等它（D161）：工作程序裡交給主程序；主程序裡另開一條執行緒按下去。"""
        if self.remote is not None:
            return self.remote("start", info)
        threading.Thread(target=self._press, args=(info,), kwargs={"user": False}, daemon=True).start()
        return None

    def run_by_name(self, name: str | ModuleInfo, near: ModuleInfo | None = None) -> Result:
        """執行另一個模組：near（叫的那個模組）在下一層就先找它旁邊的，找不到再找最上層；
        同一處有兩個同名就丟 LookupError，不猜。名稱先 NFC 正規化（D83）。跟面板停在哪一層無關（D177）。"""
        if isinstance(name, str):
            name = unicodedata.normalize("NFC", name)
            found = []
            if near is not None and near.level == "child":
                found = [m for m in scan.find_children(near.folder.parent, near.root) if m.name == name]
            if not found:
                found = [m for g in self.top() for m in g.modules if m.name == name]
            if len(found) != 1:
                paths = "\n".join(str(m.folder) for m in found)
                raise LookupError(T["ambiguous" if found else "not_found"].format(name=name, paths=paths))
            name = found[0]
        return self._press(name, user=False)

    def providers(self, role: str) -> list[ModuleInfo]:
        """最上層宣告了 PROVIDES 而且裡面有 role 的模組，依掃描順序（D159）。role 是什麼意思核心不管，
        由提供的模組和使用的模組自己約定。從外面裝進來的（有 .origin，誰放的核心不管）要使用者允許過才算。
        找到好幾個時，使用者選過的（prefer）排第一，其他照掃描順序（D186）。"""
        pick = self._chosen().get(role)
        found = [m for g in self.top() for m in g.modules if role in dict(m.provides)]
        return sorted((m for m in found if self._allowed(m)), key=lambda m: str(m.folder) != pick)

    def _chosen(self) -> dict:
        """使用者選過的「角色 → 用哪個模組（資料夾）」，存在 .local/roles.json；沒有或壞了就當沒選過。"""
        with contextlib.suppress(OSError, ValueError, TypeError):
            return dict(json.loads((self.home / ".local" / "roles.json").read_text(encoding="utf-8")))
        return {}

    def prefer(self, role: str, info: ModuleInfo) -> None:
        """使用者選了 role 用 info（面板的右鍵選單，D186）：記下來，之後 call、call_here、each 都先用它。"""
        chosen, path = {**self._chosen(), role: str(info.folder)}, self.home / ".local" / "roles.json"
        try:
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(chosen, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            self.view.log(T["prefer_failed"].format(message=self._why(exc)))

    def _allowed(self, info: ModuleInfo) -> bool:
        """自己寫的、隨附的直接算；有 .origin 的，.roles-ok 記著的宣告跟現在一樣才算，否則問一次。
        答應了就記下（並拿掉 .unconfirmed：允許它提供功能，就是允許它執行）；不答應的這次執行期間不再問。"""
        if not (info.folder / ".origin").is_file():
            return True
        stamp, ok = json.dumps(sorted(info.provides), ensure_ascii=False), info.folder / ".roles-ok"
        with contextlib.suppress(OSError):
            if ok.read_text(encoding="utf-8") == stamp:
                return True
        tops = (m for g in self.top() for m in g.modules if not (m.folder / ".origin").exists())
        named = {r: n for m in tops for r, n in m.role_names}
        roles = "、".join(named.get(role, role) for role, _ in info.provides)  # 用角色的那一個寫的名字（D166）
        if info.folder in self._declined or not self.view.confirm(T["allow_roles"].format(title=info.title, roles=roles)):
            self._declined.add(info.folder)
            return False
        with contextlib.suppress(OSError):
            ok.write_text(stamp, encoding="utf-8")
            (info.folder / ".unconfirmed").unlink(missing_ok=True)
        return True

    def call(self, role: str, *args: Any) -> Any:
        """交給第一個提供 role 的模組執行，回它的回傳值；沒有提供者回 None。"""
        found = self._first(role)
        return self.run_role(found[0], role, args) if found else None

    def _first(self, role: str) -> list[ModuleInfo]:
        """call、call_here 只用第一個提供者：有好幾個、使用者又沒選過的時候，在訊息區說用哪一個，同一組只說一次（D185；以前靜默）。
        each 本來就交給每一個，不說。"""
        found = self.providers(role)
        if len(found) > 1 and str(found[0].folder) != self._chosen().get(role) and (key := (role, tuple(m.folder for m in found))) not in self._told:
            self._told.add(key)
            others = "、".join(m.title for m in found[1:])
            self.view.log(T["shared_role"].format(role=role, used=found[0].title, others=others))
        return found

    def call_here(self, role: str, *args: Any) -> Any:
        """在這個程序裡直接執行第一個提供 role 的模組，交給它 app 與 args，回它的回傳值；沒有提供者回 None（D162）。
        不另開程序、不接輸出、不改工作目錄：開機程式用它開面板，面板要佔著這個程序的主執行緒到視窗關掉。
        模組資料夾放進 sys.path 最前面，它自己的檔照常 import 得到；載入或執行時的例外照樣丟給呼叫的人。"""
        found = self._first(role)
        if not found:
            return None
        info = found[0]
        spec = importlib.util.spec_from_file_location("iplot_host_" + role.replace(".", "_"), info.file)
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(info.folder))
        spec.loader.exec_module(module)
        return getattr(module, dict(info.provides)[role])(App(self, info), *args)

    @staticmethod
    def describe(error: ErrorInfo) -> str:
        """錯誤的白話一句（面板顯示用，跟訊息區、記錄檔說的一樣）。"""
        return describe(error)

    def each(self, role: str, *args: Any) -> list[tuple[ModuleInfo, Any]]:
        """交給每一個提供 role 的模組，依序執行；回（模組, 回傳值）。某一個壞了照常報錯，不影響其他的。"""
        return [(m, self.run_role(m, role, args)) for m in self.providers(role)]

    def run_role(self, info: ModuleInfo, role: str, args: tuple = ()) -> Any:
        """執行 info 為 role 宣告的那個函式，跟按下一樣走 press（快照、錯誤、排隊照舊）。"""
        return self.press(info, dict(info.provides)[role], args, quiet=True, role=role).value

    def action(self, name: str, *args: Any) -> Any:
        """碰作業系統的事（open、edit、reveal、terminal、trash、requirements、webview_ready）：交給提供 os.<name> 的模組；
        沒有就在訊息區說一句（1.0 起不再照名字找「作業系統」，D164）。"""
        sys.audit("iplot.call", "os." + name, args)  # 這也是交給別的模組做：守門（D196）看交出去的東西
        if found := self.providers("os." + name):
            return self.run_role(found[0], "os." + name, args)
        return self.view.log(T["no_system"].format(role="os." + name))

    def create(self, parent: Path, name: str) -> Path | None:
        """新增模組：建好後重掃並打開編輯器；名稱不對、已存在或建不了時寫進訊息區、回 None。"""
        try:
            folder = new_module(parent, name)
        except BadName:
            return self.view.log(T["bad_name"])
        except AlreadyExists:
            return self.view.log(T["already_exists"].format(name=name))
        except OSError as exc:
            return self.view.log(T["create_failed"].format(path=parent, message=self._why(exc)))
        self.rescan()
        self.action("edit", folder / "iplot.py", self.config.editor, None)
        return folder

    def _note(self, text: str) -> None:
        """寫一筆進 logs/iplot.log（時間在前）；寫不了就算了。"""
        with contextlib.suppress(OSError):
            (self.home / "logs").mkdir(exist_ok=True)
            with (self.home / "logs" / "iplot.log").open("a", encoding="utf-8", errors="replace") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n{text}\n")

    def _why(self, exc: OSError) -> str:
        """OSError 的中文原因；errno 與英文原文寫進 logs/iplot.log，事後才查得到（審查 S4）。"""
        self._note(f"{type(exc).__name__}: {exc}")
        return reason(exc)

    def report_internal(self, exc_type: type, exc: BaseException, tb: Any) -> None:
        """核心自己的錯誤（tkinter 回呼裡丟出來的）：寫進 logs/iplot.log，再進面板。記錄檔寫不了就只進面板。"""
        error = from_exception(exc, None, "core")
        self._note(error.traceback_text)
        self.view.report(error)
