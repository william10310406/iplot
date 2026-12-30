"""誰接在誰後面（D205）：新拿到的這一版，對我裝著的那一版來說是更新、分岔、合併，還是別人的。

每一版寫著自己的上一版：第一版沒有，一般的有一個，把兩個人的修改合起來的有兩個。編號是內容算出來的，所以接不出圈圈。
任何人都能說自己接在你的後面，所以只有「我正在跟的作者簽的、又真的接在我這一版後面」才叫更新，其他的一律先問。"""

import unicodedata

import pkg_format as fmt

BLOCKED = {"revoked", "recovery"}  # 不給裝
PLAIN = {"new", "same", "update"}  # 不用另外確認；還是要人按「安裝」
SAY = {
    "new": "這是第一次裝這個模組。",
    "same": "跟你裝著的是同一版。",
    "update": "這是同一位作者的新版，接在你裝著的那一版後面。",
    "older": "這一版比你裝過的舊。如果不是你自己要換回舊版，就不要裝。",
    "fork": "這是同一位作者的另一條分支，沒有接在你裝著的那一版後面。裝了會換掉你現在的版本。",
    "incomplete": "這一版的紀錄不完整，看不出它是不是接在你裝著的那一版後面，所以不算更新。",
    "theirs": "這是別人接在你這一版後面做的，不是你正在跟的作者發的更新。",
    "stranger": "這是另一位作者的模組，只是名字一樣，跟你裝著的沒有關係。",
    "revoked": "作者已經換過金鑰，這一版是用作廢的舊金鑰簽的，所以不能裝。請跟作者拿新的。",
    "recovery": "作者的復原金鑰跟你記得的不一樣，又沒有換金鑰的證明，可能有人冒充，所以不能裝。請用別的方式問作者本人。",
}


def ancestors(history, start):
    """start 前面的每一版，和紀錄完不完整（有一版只聽過編號、不知道它的上一版，就是不完整）。"""
    seen, todo, complete = set(), [start], True
    while todo:
        here = todo.pop()
        if here not in history:
            complete = False
            continue
        fresh = [p for p in history[here] if p not in seen]
        seen.update(fresh)
        todo.extend(fresh)
    return seen, complete


def full_history(package):
    return {**package.manifest["history"], package.id: package.manifest["parents"]}


def trim(history, starts):
    """只留 starts 與它們的祖先，從近的開始，最多 MAX_HISTORY 筆；太久以前的會變成「紀錄不完整」。"""
    kept, line = {}, list(starts)
    for here in line:
        if len(kept) == fmt.MAX_HISTORY:
            break
        if here in history and here not in kept:
            kept[here] = history[here]
            line.extend(history[here])
    return kept


def successor(old, recovery, package):
    """old 這位作者換過金鑰之後是不是就是簽這一包的人：每一步都要是前一把復原金鑰簽的。"""
    for before, after, next_recovery, signer in package.rotations:
        if before == old and signer == recovery:
            old, recovery = after, next_recovery
    return (old, recovery) == (package.author, package.manifest["author"]["recovery"])


def replaced(authors, package):
    """這一包證明了哪些我認得的作者換成了現在這一把（舊的指紋）。"""
    return [k for k, a in authors.items() if k != package.author and successor(k, a["recovery"], package)]


def judge(head, package, authors, revoked):
    """回 SAY 的一個鍵。head：現在裝著的這個名字的紀錄，沒有就是 None；authors、revoked：我認得的與已經作廢的作者。"""
    known = authors.get(package.author)
    if package.author in revoked:
        return "revoked"
    if known and known["recovery"] != package.manifest["author"]["recovery"]:
        return "recovery"
    if head is None:
        return "new"
    if head["id"] == package.id:
        return "same"
    line, complete = ancestors(full_history(package), package.id)
    if head["author"] != package.author and head["author"] not in replaced(authors, package):
        return "theirs" if head["id"] in line else "stranger"
    if (package.id in ancestors(head["history"], head["id"])[0]
            or fmt.version_key(package.version) < fmt.version_key(head["newest"])):
        return "older"
    if head["id"] in line:
        return "update"
    return "fork" if complete else "incomplete"


def _look(name):
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def lookalikes(package, authors):
    """名字跟我認得的作者一樣、金鑰卻不同：可能是同名，也可能是冒充。"""
    gone = replaced(authors, package)
    return [a["name"] for k, a in authors.items() if k != package.author and k not in gone
            and _look(a["name"]) == _look(package.manifest["author"]["name"])]
