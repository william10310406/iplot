"""版本：右鍵任何一個自己的模組，選「版本與分支…」，可以回到舊版再改（從那裡長出另一支），也可以換用另一支。
同一個模組可以有好幾支，任何時候只用其中一支；預設是最新改的那一支，隨時可以換回去。全部只用滑鼠（D187）。"""

import html
import json

import vbranch

ICON = "🌿"
MIN_API = 5  # 右鍵選單（menu.module）是 iPLoT 0.8 起才問的
PROVIDES = {"menu.module": "items"}
ROLE_NAMES = {"menu.module": "右鍵選單裡的項目"}

# 隨附的模組不能分岔：iPLoT 的功能要靠它們，更新時也會整個換掉（跟「整理」的名單一樣，D155）
BUNDLED = frozenset({"主控面板", "互通", "作業系統", "回報與討論", "工作坊", "核心", "更新", "行事曆", "重新啟動",
                     "開Terminal", "開工", "整理", "導覽列", "頁面", "版本", "共同訓練", "預熱池",
                     "意外"})

T = {
    "hello": "版本：在面板上右鍵你自己的模組，選「版本與分支…」，可以回到舊版再改，或換用另一支。",
    "menu": "版本與分支…",
    "title": "『{title}』的版本與分支",
    "protected": "『{name}』是 iPLoT 隨附的模組，更新時會整個換掉，所以不能在這裡分岔。想改它的話，先新增一個自己的模組，把程式抄過去再改",
    "forked": "『{title}』回到了舊版，現在用的是新的一支 {version}（原本的 {was} 還在，可以在「版本與分支…」換回去）。編輯器已經打開，改好存檔就好",
    "switched": "『{title}』現在用的是 {version}。要換回去，一樣在「版本與分支…」選",
    "failed": "沒有換成，『{title}』的檔案都沒動：{message}。確認模組沒有被別的程式開著，再試一次",
    "no_snaps": "還沒有舊版。按過這個模組、而且改過程式之後，iPLoT 會自動存舊版。",
    "same_key": "現在這一支和要換的那一支版本號一樣，分不出來。先在現在這一支的 CHANGELOG.md 最上面加一節新版本號，再換",
}


def run(app):
    app.log(T["hello"])


def items(app, info):
    """右鍵選單上多一項；隨附的模組不給。"""
    return [] if _bundled(app, info) else [(T["menu"], "open_versions")]


def _bundled(app, info):
    top = (app.home / "modules").resolve()
    return any(f.parent == top and f.name in BUNDLED for f in (info.folder.resolve(), *info.folder.resolve().parents))


class Api:
    """頁面上能按的：state（畫面要的資料）、fork（從這一版再改）、use（換用這一支）。"""

    def __init__(self, app, info):
        self._app, self._info = app, info

    def state(self):
        """現在這一支、其他幾支、.history 裡的舊版（新到舊）。"""
        f = self._info.folder
        return {"branches": vbranch.branches(f), "snapshots": vbranch.snapshots(f)[:30], "none": T["no_snaps"]}

    def fork(self, snapshot):
        """回到這一個舊版再改（傳那一列的時間或版本）：現在這一支留著，改用從這一版長出來的新的一支，並打開編輯器。"""
        snapshot = next((x["name"] for x in vbranch.snapshots(self._info.folder)
                         if str(snapshot) in (x["name"], x["time"], x["version"])), snapshot)
        was = vbranch.version(self._info.folder) or vbranch.UNVERSIONED
        try:
            row = vbranch.fork(self._info.folder, str(snapshot))
        except (OSError, ValueError) as exc:
            return {"error": T["failed"].format(title=self._info.title, message=type(exc).__name__)}
        self._app.log(T["forked"].format(title=self._info.title, version=row["version"], was=was))
        self._app.edit(self._info.file)
        self._app.rescan()
        return {"ok": row["version"], **self.state()}

    def use(self, key):
        """換用存著的這一支（傳那一列的版本）：現在這一支會存起來，隨時能換回來。"""
        key = next((b["key"] for b in vbranch.branches(self._info.folder)
                    if not b["current"] and str(key) in (b["key"], b["version"])), key)
        try:
            v = vbranch.switch(self._info.folder, str(key))
        except FileExistsError:
            return {"error": T["same_key"]}
        except (OSError, ValueError) as exc:
            return {"error": T["failed"].format(title=self._info.title, message=type(exc).__name__)}
        self._app.log(T["switched"].format(title=self._info.title, version=v))
        self._app.rescan()
        return {"ok": v, **self.state()}


def open_versions(app, info):
    if _bundled(app, info):
        return app.log(T["protected"].format(name=info.name))
    api = Api(app, info)
    page = PAGE.replace("__TITLE__", html.escape(T["title"].format(title=info.title)))
    state = api.state()
    page = page.replace("__STATE__", json.dumps(state, ensure_ascii=False).replace("</", "<\\/"))
    page = page.replace("__BRANCHES__", _branches_html(state)).replace("__SNAPS__", _snaps_html(state))
    app.page(T["title"].format(title=info.title), page, api)
    return None


def _li(text, sub, button="", now=False):
    b = f"<button>{html.escape(button)}</button>" if button else ""
    return (f'<li{" class=now" if now else ""}><span>{html.escape(text)}<span class="muted">  {html.escape(sub)}</span></span>'
            f"{b}</li>")


def _branches_html(state):
    """頁面一打開就看得到的清單（不等 JS）；按了之後由 JS 照回傳的資料重畫。"""
    return "".join(_li(b["version"], "現在用的" if b["current"] else "", "" if b["current"] else "換用這一支", b["current"])
                   for b in state["branches"])


def _snaps_html(state):
    if not state["snapshots"]:
        return _li(T["no_snaps"], "")
    return "".join(_li(s["version"] or "（沒標版本）", s["time"], "從這一版再改") for s in state["snapshots"])


PAGE = """<!doctype html><meta charset="utf-8"><style>
body{font:14px -apple-system,sans-serif;margin:16px;color:#222}h1{font-size:17px}h2{font-size:14px;margin:18px 0 6px}
ul{list-style:none;padding:0;margin:0}li{display:flex;justify-content:space-between;align-items:center;padding:6px 8px;border-bottom:1px solid #eee}
button{font:inherit;padding:3px 10px}.now{font-weight:600}.muted{color:#888}#msg{margin:10px 0;color:#05603a}#msg.err{color:#b42318}
</style><h1>__TITLE__</h1>
<p class="muted">同一個模組可以有好幾支，同時只用一支。回到舊版再改，原本這一支會留著，隨時換得回來。</p>
<div id="msg"></div>
<h2>每一支</h2><ul id="branches">__BRANCHES__</ul>
<h2>舊版（從哪一版再改）</h2><ul id="snaps">__SNAPS__</ul>
<script>
let S = __STATE__;
function row(text, sub, label, fn){
  const li=document.createElement('li'), l=document.createElement('span'), s=document.createElement('span');
  l.textContent=text; s.className='muted'; s.textContent=sub?'  '+sub:''; l.appendChild(s); li.appendChild(l);
  if(label){const b=document.createElement('button'); b.textContent=label; b.onclick=fn; li.appendChild(b);}
  return li;
}
function done(r){
  const m=document.getElementById('msg');
  if(r.error){m.className='err'; m.textContent=r.error; return;}
  m.className=''; m.textContent='現在用的是 '+r.ok; S=r; draw();
}
function draw(){
  const b=document.getElementById('branches'), s=document.getElementById('snaps'); b.replaceChildren(); s.replaceChildren();
  for(const x of S.branches){
    const li=row(x.version, x.current?'現在用的':'', x.current?null:'換用這一支', ()=>pywebview.api.use(x.key).then(done));
    if(x.current) li.classList.add('now'); b.appendChild(li);
  }
  if(!S.snapshots.length) s.appendChild(row(S.none,'',null));
  for(const x of S.snapshots)
    s.appendChild(row(x.version||'（沒標版本）', x.time, '從這一版再改', ()=>pywebview.api.fork(x.name).then(done)));
}
// 一打開時的清單是 Python 畫的；按鈕先接上同樣的動作
document.querySelectorAll('#branches button').forEach((b,i)=>{const x=S.branches.filter(y=>!y.current)[i]; b.onclick=()=>pywebview.api.use(x.key).then(done);});
document.querySelectorAll('#snaps button').forEach((b,i)=>{const x=S.snapshots[i]; b.onclick=()=>pywebview.api.fork(x.name).then(done);});
</script>"""
