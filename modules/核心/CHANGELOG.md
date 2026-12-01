# Changelog

「核心」這個模組的版本紀錄，格式跟 iPLoT 的 CHANGELOG.md 一樣（[Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)）。`tools/publish.py` 取最上面那一節的版本號當工作坊裡的版本，取那一節的第一段當清單頁上的「這一版」。

## [Unreleased]

## [1.1.0] - 2026-12-01

記憶與使用紀錄（D181、D182）、角色是契約與讓使用者選提供者（D185、D186）、面板可以換掉開工作程序的方式（D184）；核心邏輯 1059 行。

### 新增
- 每按一次、每次角色被叫，記一筆事件到 iPLoT 資料夾的 `.local/events/YYYY-MM-DD.jsonl`（JSON Lines）：只記形狀不記內容，工作程序交回主程序寫；`IPLOT_EVENT_SOURCE`、`IPLOT_EVENT_TAGS` 蓋在每一筆上（D182）。
- `app.memory` 存進模組自己的 `.local/memory.json`，iPLoT 關掉再開還在；只收 JSON 的值，放了別的東西那一次不存、訊息區說一句。程序之間傳的 memory 改成 JSON 文字，不再是 pickle（D181）。
- 面板可以放一個 `core.spawner` 換掉開工作程序的方式（預熱池用的，D184）；核心的行數不變。

### 變更
- `call`、`call_here` 找到兩個以上的提供者時，在訊息區說會用哪一個（D185）。
- 新的 `prefer(role, info)`：記住使用者選哪個模組負責一個角色（`.local/roles.json`），`providers`／`call`／`each` 先用它（D186）。
- 後備的 tkinter 面板縮成救援面板，拿掉右鍵選單、「回報這個問題」與自動問要不要回報；核心不再認得 `menu.module`、`panel.error` 這兩個角色名（D176）。
- 拿掉沒人用的 `history.restore`、`create.template`（D173）。
- 面板停在哪一層由面板自己記，核心不記（`api_version` 8、`panel_api` 2）：`app.modules` 是最上層，`app.run("名稱")` 先找叫的模組旁邊（D177）。
- 舊版的主控面板（`MIN_API` 不到 8）不開，改用救援面板並請你按「更新」，不會開出一片空白（D177）。
- 新增 `Core.panel_api = 1`：面板能用的核心成員，見 `docs/api.md`「面板介面」（D175）。

### 修正
- 登記表：沒改過的 `iplot.py` 不再重新解析，掃描時每個資料夾只讀一次目錄；模組很多時找角色不再變慢（D178）。
- 工作程序只拿用到的 memory，交回時只帶改過的，不會再把別的程序改過的蓋回舊的（D178）。
- 面板第一次畫出模組才把這一份記成 `.local/核心.good`；只 import 得過、畫不出來的不算（D173）。

## [1.0.1] - 2026-11-26

從工作坊裝過的隨附模組，沒改過的話，更新時也跟著換成新版（D172）：修好從工作坊裝過「主控面板」的人升 1.0.0 後只剩備用面板的問題。

## [1.0.0] - 2026-11-25

iPLoT 的核心搬進這個資料夾，變成一個隨附的模組（D167）。iPLoT 資料夾的 main.py 只是開機程式：先用這一份，載不起來就退回上一次開得起來的那一份（`.local/核心.good/`），再不行用包裡帶的種子。

### 新增
- 按這顆：說出核心的版本，打開它的程式碼。取代原本的「打開核心原始碼」。
