# 模擬使用者（給共同模型養資料）

用 Claude 扮演多種人物，在全新沙盒裡操作**真的 iPLoT 核心**，產生跟真人同格式的事件。

```sh
pip install anthropic                     # 只有 claude 大腦需要
export SIM_ANTHROPIC_API_KEY=...          # 雲端環境設在環境變數（沒有就退回 ANTHROPIC_API_KEY）；網址固定 api.anthropic.com，可用 SIM_ANTHROPIC_BASE_URL 改
python3 tools/simulate/sim.py --out /Volumes/剪輯素材/iplot-data/sim/2026-12-01 --steps 30
python3 tools/simulate/analyze.py /Volumes/剪輯素材/iplot-data/sim/2026-12-01
```

- `--only ang1 luc1`：只跑某些人物；`--brain random`：不花錢的亂按，只測模擬器本身。
- `--model`：預設 `claude-haiku-5-5`，可用 `SIM_MODEL` 換（例如 `claude-sonnet-5-5` 比較像人但貴 20 倍）。
- `SIM_SANDBOX`：沙盒放哪（預設 /tmp）。每個人物一個子程序、一個沙盒：iPLoT 副本、家目錄都在裡面。

## 產出

- `events.jsonl`：一行一筆，欄位跟核心事件紀錄 v1 一樣（v、t、id、run、module、ver、kind、handler、role、caller、
  args、result、ms、ok、error、source、privacy、tags）。`source` 一律是 `synthetic`，`tags` 帶 persona 與 run_id。
  沙盒裡的核心有 events.py（kernel/events，D181）就用核心自己寫的事件（設 IPLOT_EVENT_SOURCE、IPLOT_EVENT_TAGS），
  沒有就由模擬器照同一格式代記；兩種都只多一種 `kind: "page"`（頁面上的呼叫）。
- `trace.jsonl`：每一步人物看到什麼畫面、心裡想什麼（think）、做了什麼，用 `after_event` 對上事件。
  think 是「意圖文字 → 動作」的訓練材料。
- `summary.json`：每個人物的狀態、事件數、token 用量。

## 跟真的差在哪

- 作業系統模組換成 `sandbox_os.py`：打開檔案、開終端機只記一筆；垃圾桶真的搬進沙盒的 `.Trash`。
- 頁面（app.page）不開視窗：人物直接叫頁面的 api 方法，就像點了頁面上的按鈕。
- 對外只准讀：urllib 只准 GET，瀏覽器不真的開（只記一筆），課程作業不跑 pip。
- 人物自己寫的模組程式碼會在沙盒裡真的執行。

## 資料怎麼用（守住的規矩）

- 每筆標 `synthetic`；訓練時真人資料權重較高，合成資料有比例上限。
- 評測題只用真人資料或人工審過的題目，不用模擬資料。
