"""頁面：模組呼叫 app.page 時，在那個模組自己的程序開一個視窗；關掉才回來，但只卡住它自己（D161）。"""
import json
import threading

ICON = "🪟"
# iPLoT 1.0 起每按一次另開一個程序跑模組（指令集第 6 版），app.page 交給提供它的模組在那個程序開視窗
PROVIDES = {"app.page": "page"}
ROLE_NAMES = {"app.page": "模組打開的頁面視窗", "page.top": "頁面最上面的導覽列"}  # 「要允許嗎？」用（D166）
# 用到的角色（D160 R5）：頁面上方那一排問提供 page.top 的模組（隨附的「導覽列」）
NEEDS = ("page.top", "os.app_name")
MIN_API = 6
HELLO = "頁面：其他模組打開頁面（例如行事曆、工作坊）時，視窗是這裡開的。頁面開著的時候，面板上照樣可以按別的模組。"
# 按了導覽列一格之後過多久才關舊視窗（秒）：pywebview 要先把 _iplot_nav 的回傳值送回頁面（Discussion #71）。
# 放寬到 1 秒，機器忙的時候也送得完；選的模組在按下的當下就開始跑（另一個程序），不等舊視窗關
CLOSE_AFTER = 1.0
START_FAILED = "開不了『{title}』：{why}。回主控面板再按一次"
CLOSE_FAILED = "關不了舊的頁面視窗：{why}。直接按視窗的關閉鈕就好"
NO_WINDOW = "開不了頁面視窗：{why}。到工作坊重新安裝 iPLoT 的介面（重新啟動 iPLoT 會自動補裝）後再試"


def run(app):
    app.log(HELLO)


def page(app, title, html, api=None, owner=None):
    """開一個視窗顯示 html，關掉才回傳；api 的公開方法給那一頁的 JS 用。owner 是開頁面的模組：
    提供 page.top 的模組回了一排格子，就注入頁面最上面；按了一格就開始跑那個模組（不等它），稍後關掉這一頁。"""
    try:
        import webview  # iPLoT 的 lib/ 裡的 pywebview；工作程序的 sys.path 有 lib/
    except ImportError as exc:
        app.log(NO_WINDOW.format(why=exc))
        return
    app.call("os.app_name", owner.title if owner is not None else title)  # Dock 上寫模組的名字，不是「Python」（D166）
    window = webview.create_window(title, html=html, js_api=api, width=640, height=520)
    top = app.call("page.top", owner) if owner is not None else None
    chosen, closed, choosing = [], [], threading.Lock()
    window.events.closed += lambda: closed.append(True)

    def _close():  # 計時器那條執行緒叫：使用者已經自己關了就不再關；關不了說一句，不吞掉
        if closed:
            return
        try:
            window.destroy()
        except Exception as exc:  # noqa: BLE001  後端在視窗正在關時丟什麼都有可能
            app.log(CLOSE_FAILED.format(why=exc))

    if _valid(top):
        targets = top["targets"]

        def _iplot_nav(i):  # 頁面只送一個編號；只認整數，連按兩下第一次算數
            with choosing:  # pywebview 每次呼叫都另開執行緒：檢查和記下一起做，連按兩下不會把模組開兩次
                first = not chosen and type(i) is int and 0 <= i < len(targets)
                if first:
                    chosen.append(targets[i])
            if first:
                # 不能在這裡直接 destroy()：回傳之後 pywebview 還要 evaluate_js 回頁面，視窗關了它就一直等，
                # 那條執行緒不是 daemon，這個程序就結束不了（Discussion #71）。讓回傳值先送完再關。
                closer = threading.Timer(CLOSE_AFTER, _close)
                closer.daemon = True
                closer.start()  # 先排好關視窗：下面開模組出錯，舊視窗照樣會關
                if targets[i] is not None:  # None 是「只關掉這一頁」（回主控面板）
                    try:
                        app.start(targets[i])  # 另開程序跑，不等它，也不等舊視窗關
                    except Exception as exc:  # noqa: BLE001  這裡在 pywebview 的執行緒，丟出去只會到頁面的 JS
                        app.log(START_FAILED.format(title=targets[i].title, why=exc))

        window.expose(_iplot_nav)
        window.events.loaded += lambda: window.evaluate_js(f"({top['js']})({json.dumps(top['cells'])})")
    webview.start()


def _valid(top):
    return (isinstance(top, dict) and isinstance(top.get("js"), str) and isinstance(top.get("cells"), list)
            and isinstance(top.get("targets"), list) and len(top["cells"]) == len(top["targets"]))
