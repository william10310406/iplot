"""tkinter 的救援面板：安全模式（--safe）與網頁面板開不起來時的後備（D176）。只做救命要的事：列出模組、
按一下就跑、進下一層、＋ 新增模組、錯誤寫進訊息區（有檔案就能打開它）。右鍵選單、「回報這個問題」只在網頁面板
（主控面板）：這裡是網頁面板壞了時用來開工作坊、按更新的地方，不是第二個面板。"""

import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

from core.core import Core
from core.errors import describe
from core.scan import is_module
from core.text import T
from core.types import ErrorInfo, Group, ModuleInfo

COLORS = {"here": "blue", "parent": "red", "extra": "green"}


class Panel:
    """救援面板的視窗：上面是麵包屑和一組組按鈕，下面是訊息區。實作 core.View。"""

    def __init__(self, version: str, safe: bool) -> None:
        self.root = tk.Tk()
        self.title, self.name, self.restarting = T["title"].format(version=version), "tkinter", False  # app.panel（D164）
        self.root.title(self.title + (T["safe_mode"] if safe else ""))
        self.root.geometry("420x600")
        self.core: Core | None = None
        self.stack: list[ModuleInfo] = []  # 進到了哪一層：面板自己記，核心不知道（D177）
        self.crumbs = tk.Frame(self.root)
        self.crumbs.pack(fill="x", padx=8, pady=4)
        self.messages = tk.Text(self.root, height=10, wrap="word", state="disabled")
        self.messages.pack(side="bottom", fill="x")
        canvas = tk.Canvas(self.root, highlightthickness=0)
        bar = tk.Scrollbar(self.root, command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(fill="both", expand=True)
        self.body = tk.Frame(canvas)
        canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        self.root.bind("<FocusIn>", self._focus)

    def attach(self, core: Core) -> None:
        """接上 Core；之後按鈕的動作都交給它，tkinter 回呼裡沒接住的例外也交給它回報。"""
        self.core = core
        self.root.report_callback_exception = core.report_internal

    def mainloop(self) -> None:
        """進入 tkinter 的事件迴圈。按了「重新啟動」（app.restart，D166）：迴圈結束後整個 iPLoT 從頭再來，--safe 照舊。"""
        self.root.mainloop()
        if self.restarting:
            os.chdir(self.core.home)
            os.execv(sys.executable, [sys.executable, str(self.core.home / "main.py"), *sys.argv[1:]])

    def restart(self) -> None:
        """app.restart：結束事件迴圈，mainloop 接著重新啟動。"""
        self.restarting = True
        self.root.quit()

    def _focus(self, event: tk.Event) -> None:
        if event.widget is self.root and self.core:
            self.core.rescan()

    def show(self, groups: tuple[Group, ...]) -> None:
        """畫麵包屑和按鈕；每次整個重畫。進到下一層時只畫那一層（資料夾被刪掉了就退到還在的那一層）。"""
        gone = next((i for i, m in enumerate(self.stack) if not is_module(m.folder)), len(self.stack))
        del self.stack[gone:]
        if self.stack:
            here = self.stack[-1]
            groups = (Group(here.title, self.stack[0].level, here.folder, self.core.children_of(here)),)
        for frame in (self.crumbs, self.body):
            for w in frame.winfo_children():
                w.destroy()
        for i, crumb in enumerate(("iPLoT", *(m.title for m in self.stack))):
            if i:
                tk.Label(self.crumbs, text="▸").pack(side="left")
            tk.Button(self.crumbs, text=crumb, command=lambda i=i: self.back(i)).pack(side="left")
        for group in groups:
            self._group(group)

    def enter(self, info: ModuleInfo) -> None:
        """進到 info 底下那一層。"""
        self.stack.append(info)
        self.core.rescan()

    def back(self, depth: int) -> None:
        """麵包屑回上；0 是最上層。"""
        del self.stack[depth:]
        self.core.rescan()

    def _group(self, group: Group) -> None:
        head = tk.Frame(self.body)
        head.pack(fill="x", padx=8, pady=(8, 0))
        tk.Label(head, text=group.label, font=("", 13, "bold")).pack(side="left")
        if group.note is None or group.level == "here":  # 其他根目錄讀不到時沒有地方可以建，不給 ＋；modules/ 被刪掉 create 會重建
            tk.Button(head, text="＋", command=lambda: self._create(group.root)).pack(side="right")
        if not group.modules:
            tk.Label(self.body, text=group.note or T["empty_group"], fg="gray").pack(anchor="w", padx=24)
        for info in group.modules:
            self._row(info, COLORS.get(group.level, "black"))

    def _row(self, info: ModuleInfo, color: str) -> None:
        row = tk.Frame(self.body)
        row.pack(fill="x", padx=24)
        text = ("⚠ " if info.error else "") + info.title
        button = tk.Button(row, text=text, fg=color, anchor="w", command=lambda: self.core.press(info))
        button.pack(side="left", fill="x", expand=True)
        if info.has_children:
            tk.Button(row, text="▸", command=lambda: self.enter(info)).pack(side="left")

    def _create(self, parent: Path) -> None:
        name = self.ask(T["ask_name"])
        if name is not None:
            self.core.create(parent, name)

    def log(self, text: str) -> None:
        """訊息區末尾加一行。"""
        self._write(text + "\n")

    def report(self, error: ErrorInfo) -> None:
        """訊息區顯示完整 traceback，最後才是白話那一句和「打開檔案」：捲到底看到的是人話，不是 traceback。"""
        if error.kind == "InputCancelled":  # 在提問框按了取消：自己的動作，訊息區只說一行，不是錯誤（體驗 2-08b）
            self.log(T["module_cancelled"].format(module=error.module))
            return
        buttons = []
        if error.file is not None:
            buttons.append(tk.Button(self.messages, text=T["open_file"], command=lambda: self.core.action(
                "edit", error.file, self.core.config.editor, error.line)))
        self._write(error.traceback_text + describe(error) + "\n", *buttons)

    def _write(self, text: str, *buttons: tk.Button) -> None:
        self.messages.configure(state="normal")
        self.messages.insert("end", text)
        for button in buttons:
            self.messages.window_create("end", window=button)
        if buttons:
            self.messages.insert("end", "\n")
        self.messages.configure(state="disabled")
        self.messages.see("end")

    def ask(self, prompt: str, default: str = "") -> str | None:
        """跳出對話框問一個字串；按取消回 None。"""
        return simpledialog.askstring(self.title, prompt, initialvalue=default, parent=self.root)

    def confirm(self, prompt: str) -> bool:
        """跳出「確定／取消」對話框；按確定回 True。"""
        return messagebox.askokcancel(self.title, prompt, parent=self.root)

    def page(self, title: str, html: str, api: object | None) -> None:
        """tkinter 面板沒有頁面：在訊息區記一行就回來。"""
        self.log(T["page_unsupported"])

    def choose_files(self) -> list[Path]:
        """跳出檔案選擇視窗；按取消回空清單。"""
        return [Path(p) for p in filedialog.askopenfilenames(parent=self.root)]

    def choose_folder(self) -> Path | None:
        """跳出資料夾選擇視窗；按取消回 None。"""
        folder = filedialog.askdirectory(parent=self.root)
        return Path(folder) if folder else None
