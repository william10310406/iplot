"""修 H200（qwen3）產的軌跡裡「能修」的毛病，修過的標出來，跟原樣過關的分開算。

William 2026-12-23：不合規的資料能修就修，不要只是丟掉；「假的行為也可以，這樣可以增加不可預測性」。
- 鬼打牆：同一個畫面上連著做一模一樣的動作，只留第一次（後面幾次不帶新資訊）。
- 做了畫面上沒有的動作：iPLoT 什麼都沒做、畫面沒變，所以拿掉那一步，後面畫面裡那句「沒有這個動作」也擦掉，
  這段接著用（預設，標 edited）。--strict 改成從那一步截斷、只留前面（不編任何東西，標 truncated）。
- 改程式卻送空的程式碼：從那一步截斷（空檔案已經存下去，後面的畫面都接在它之後）。
不改任何一步的動作或想法。剩不到 MIN_STEPS 步的段整段不收。
修過的段（repair 不是 none）只拿來訓練，不當評測題：分數只量原樣的行為（to_train.py 照這個欄位排除）。

  python3 tools/simulate/repair.py 來源資料夾 輸出資料夾 [--strict]
來源要有 trace.jsonl（可以有 summary.json、events.jsonl，原樣複製）。輸出的每一步多一個 "repair" 欄位：
none（原樣）或用 + 連起來的修法（collapsed、edited、truncated）。統計寫在 repair.json。
"""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

MIN_STEPS = 3
INVALID = "（沒有這個動作："
EDITS = ("edit_code",)


def _move(a: dict) -> str:
    return json.dumps({k: v for k, v in a.items() if k not in ("think", "wish")}, ensure_ascii=False, sort_keys=True)


def run_key(r: dict) -> str:
    """一段＝一個人物按下去到結束（sim_run）。按「重新啟動」核心的 run 會換，用 run 分會把一段切成兩段。"""
    return str(r.get("sim_run") or f'{r.get("persona")}/{r.get("run")}')


def _screen(r: dict) -> str:
    """畫面（不含訊息）：訊息每按一次就多一行，算進去的話幾乎沒有兩個畫面一樣。"""
    v = r.get("view")
    if not isinstance(v, dict):
        return ""
    v = {k: x for k, x in v.items() if k != "logs"}
    return hashlib.sha1(json.dumps(v, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _new_logs(before: dict | None, after: dict | None) -> list[str]:
    """after 比 before 多出來的訊息。訊息只留最後幾行，所以找 before 的結尾接在 after 的哪裡；接不上就全算新的。"""
    old = [str(x) for x in (before or {}).get("logs") or []]
    new = [str(x) for x in (after or {}).get("logs") or []]
    for k in range(min(len(old), len(new)), 0, -1):
        if old[-k:] == new[:k]:
            return new[k:]
    return new


def _invalid_msgs(r: dict) -> list[str]:
    """sim.py 對這一步會印的「沒有這個動作」開頭。它印的是模型原樣的動作（含 think、wish），
    軌跡裡 think、wish 另外存，順序不知道，所以每種放法都試（_brief 截在 120 字，… 之後不比）。"""
    a = r["action"]
    have = [k for k in ("think", "wish") if r.get(k) is not None]
    subsets = [[]] + [[k] for k in have] + ([have, have[::-1]] if len(have) == 2 else [])
    out = []
    for sub in subsets:
        extra = {k: r[k] for k in sub}
        for full in ({**a, **extra}, {**extra, **a}):
            s = json.dumps(full, ensure_ascii=False, default=str)
            out.append(INVALID + (s if len(s) <= 120 else s[:120]))
    return list(dict.fromkeys(out))


# 主面板以外的畫面各收哪些 do（跟 sim.py 一樣）。舊資料（12/23 0042c2b 以前）這些畫面做錯沒記 prev_result，照這張表認
SCREEN_DOS = {"page": {"call", "close", "back", "cancel", "quit"}, "ask": {"answer", "cancel", "quit"},
              "confirm": {"yes", "no", "quit"}, "choose_files": {"pick", "cancel", "quit"},
              "choose_folder": {"pick", "cancel", "quit"}, "menu": {"pick", "cancel", "quit"}}


# sim.py 記的另外兩種：格式錯（頁面功能名直接當 do，照做了）、在頁面上做主面板的動作（關頁回面板照做了）。
# 想做的事是對的，不算幻覺，halluc.py 另外數
NOT_HALLUC = ("format", "off_page")


PANEL_DOS = {"press", "enter", "back", "create", "view_code", "edit_code", "menu", "trash"}  # 跟 sim.py 的主面板一樣


def soft_kind(r: dict, nxt: dict | None) -> str | None:
    """format（頁面功能名直接當 do）或 off_page（在頁面上做主面板的動作）。新資料看下一步的 prev_result；
    舊資料（9e3ec46 以前，那時會被當 invalid）照畫面上列的功能名認，新舊用同一把尺。"""
    if nxt is not None and nxt.get("prev_result") in NOT_HALLUC:
        return nxt["prev_result"]
    v, do = r.get("view") or {}, str(r["action"].get("do"))
    if v.get("kind") != "page" or do == "call":
        return None
    names = {str(m).split("(")[0].strip() for m in v.get("methods") or []}
    if do.split("(")[0].strip() in names:
        return "format"
    return "off_page" if do in PANEL_DOS - {"back"} else None  # 頁面上的 back 是關頁（sim.py 不記）


def _wrong_for_screen(r: dict) -> bool:
    kind, a = (r.get("view") or {}).get("kind"), r["action"]
    return kind in SCREEN_DOS and a.get("do") not in SCREEN_DOS[kind] and not (kind == "confirm" and "yes" in a)


def _was_invalid(r: dict, nxt: dict | None) -> bool:
    """r 這一步 iPLoT 有沒有說「沒有這個動作」。新資料看下一步的 prev_result；舊資料比對訊息裡的動作原文。"""
    if soft_kind(r, nxt):
        return False
    if _wrong_for_screen(r):
        return True
    if nxt is None:
        return False  # 最後一步沒有下一個畫面，判斷不了
    if nxt.get("prev_result") == "invalid":
        return True
    want = tuple(_invalid_msgs(r))
    return any(x.startswith(want) for x in _new_logs(r.get("view"), nxt.get("view")))


def _news(prev: dict, cur: dict) -> list[str]:
    """做完 prev 之後 iPLoT 說的新東西。「沒有這個動作」不算；跟之前一字不差的訊息（再按一次「工作坊 完成」）也不算。"""
    seen = {str(x) for x in (prev.get("view") or {}).get("logs") or []}
    return [x for x in _new_logs(prev.get("view"), cur.get("view")) if not x.startswith(INVALID) and x not in seen]


def _unchanged(prev: dict, cur: dict) -> bool:
    """做完 prev 之後畫面沒變：除了訊息都一樣，訊息也沒有新內容。"""
    return _screen(prev) == _screen(cur) and not _news(prev, cur)


def _echo(prev: dict, cur: dict) -> bool:
    """prev 之後 iPLoT 回了話，但都是講過的（環境一直給同樣的回應：尚未設定、抓不下來、完成）。"""
    return any(not x.startswith(INVALID) for x in _new_logs(prev.get("view"), cur.get("view")))


def _empty_code(a: dict) -> bool:
    return (a.get("do") in EDITS or (a.get("do") == "create" and "code" in a)) and not str(a.get("code") or "").strip()


def label(rows: list[dict]) -> list[tuple[str | None, str | None]]:
    """一段（照時間排好）裡每個動作步：（哪一種毛病, 誰造成的）。只算動作步。
    毛病：invalid、empty、repeat（跟上一步一樣、或跟上上一步一樣而且中間來回，畫面都沒變）。
    誰造成的：env＝iPLoT 每次都回同一句話，人照著那句話一直按（環境壞了或沒設好，例如工作坊沒有來源）；
    model＝畫面明明沒有、或什麼都沒回應還一直做（模型自己的）。"""
    acts = [r for r in rows if isinstance(r.get("action"), dict)]
    out: list[tuple[str | None, str | None]] = []
    for n, r in enumerate(acts):
        a, nxt = r["action"], acts[n + 1] if n + 1 < len(acts) else None
        if _was_invalid(r, nxt):
            out.append(("invalid", "model"))
            continue
        if _empty_code(a):
            out.append(("empty", "model"))
            continue
        back = None
        if n >= 1 and _move(acts[n - 1]["action"]) == _move(a) and _unchanged(acts[n - 1], r):
            back = [acts[n - 1]]
        elif n >= 2 and _move(acts[n - 2]["action"]) == _move(a) and _screen(acts[n - 2]) == _screen(r) \
                and not _news(acts[n - 2], r):  # 兩個動作來回（更新、重新啟動、更新…），繞一圈什麼都沒多
            back = [acts[n - 2], acts[n - 1]]
        if back is None:
            out.append((None, None))
            continue
        chain = back + [r]
        env = any(_echo(x, y) for x, y in zip(chain, chain[1:], strict=False))
        out.append(("repeat", "env" if env else "model"))
    return out


def classify(rows: list[dict]) -> list[str | None]:
    """每個動作步是哪一種毛病（見 label），不管誰造成的。"""
    return [k for k, _ in label(rows)]


def _scrub(r: dict) -> dict:
    """畫面裡拿掉「沒有這個動作」那幾句（那一步被拿掉了，iPLoT 本來也什麼都沒做）。"""
    v = r.get("view")
    if not isinstance(v, dict) or not any(str(x).startswith(INVALID) for x in v.get("logs") or []):
        return r
    return {**r, "view": {**v, "logs": [x for x in v["logs"] if not str(x).startswith(INVALID)]}}


def fix_run(rows: list[dict], strict: bool = False) -> tuple[list[dict], str, dict]:
    """一段（同一個 sim_run，照時間排好）。回（留下的步、修法、細節）。"""
    acts = [i for i, r in enumerate(rows) if isinstance(r.get("action"), dict)]
    kinds = dict(zip(acts, classify(rows), strict=True))
    cut = next((i for i in acts if kinds[i] == "empty" or (strict and kinds[i] == "invalid")), None)
    keep = rows if cut is None else rows[:cut]
    invalid = {i for i in acts if kinds[i] == "invalid" and (cut is None or i < cut)}
    repeat = {i for i in acts if kinds[i] == "repeat" and (cut is None or i < cut)}
    # format／off_page 不算幻覺，但 sim.py 是幫它改寫才做到的，留著當答案模型會學到頁面上做做不到的事（12/25 C3a）
    nxt = {i: rows[j] if j is not None else None for i, j in zip(acts, acts[1:] + [None], strict=False)}
    invalid |= {i for i in acts if i not in repeat and (cut is None or i < cut) and soft_kind(rows[i], nxt[i])}
    out = [_scrub(r) if invalid else r for k, r in enumerate(keep) if k not in invalid | repeat]
    how = "+".join(k for k, on in (("collapsed", bool(repeat)), ("edited", bool(invalid)), ("truncated", cut is not None))
                   if on) or "none"
    tail = sum(isinstance(r.get("action"), dict) for r in rows[cut:]) if cut is not None else 0
    return out, how, {"collapsed_steps": len(repeat), "edited_steps": len(invalid), "truncated_steps": tail}


def repair(src: Path, dst: Path, strict: bool = False) -> dict:
    rows = [json.loads(x) for x in (src / "trace.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    runs: dict[str, list[dict]] = {}
    for r in rows:
        runs.setdefault(run_key(r), []).append(r)
    stats = {"runs": len(runs), "kinds": {}, "too_short": 0, "collapsed_steps": 0, "edited_steps": 0,
             "truncated_steps": 0, "steps_in": 0, "steps_out": 0}
    dst.mkdir(parents=True, exist_ok=True)
    with (dst / "trace.jsonl").open("w", encoding="utf-8") as f:
        for rs in runs.values():
            rs.sort(key=lambda r: r.get("t", ""))
            out, how, d = fix_run(rs, strict)
            n_in = sum(isinstance(r.get("action"), dict) for r in rs)
            n_out = sum(isinstance(r.get("action"), dict) for r in out)
            stats["steps_in"] += n_in
            for k, v in d.items():
                stats[k] += v
            if n_out < MIN_STEPS:
                stats["too_short"] += 1
                continue
            stats["kinds"][how] = stats["kinds"].get(how, 0) + 1
            stats["steps_out"] += n_out
            for r in out:
                f.write(json.dumps({**r, "repair": how}, ensure_ascii=False, default=str) + "\n")
    for name in ("summary.json", "events.jsonl"):
        if (src / name).exists():
            shutil.copy(src / name, dst / name)
    (dst / "repair.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--strict", action="store_true", help="做了沒有的動作就截斷，不編")
    a = ap.parse_args(argv)
    print(json.dumps(repair(a.src, a.dst, a.strict), ensure_ascii=False))


if __name__ == "__main__":
    main()
