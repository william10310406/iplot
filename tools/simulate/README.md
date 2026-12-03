# 模擬使用者（給共同模型養資料）

用 Claude 扮演多種人物，在全新沙盒裡操作**真的 iPLoT 核心**，產生跟真人同格式的事件。
改模擬器或讀結果之前，先看 `docs/模組地圖.md`：哪個模組做什麼、事件裡的角色是誰提供的。

```sh
pip install anthropic                     # 只有 claude 大腦需要
export SIM_ANTHROPIC_API_KEY=...          # 雲端環境設在環境變數（沒有就退回 ANTHROPIC_API_KEY）；網址固定 api.anthropic.com，可用 SIM_ANTHROPIC_BASE_URL 改
python3 tools/simulate/sim.py --out /Volumes/剪輯素材/iplot-data/sim/2026-12-01 --steps 30
python3 tools/simulate/analyze.py /Volumes/剪輯素材/iplot-data/sim/2026-12-01
```

- `--only ang1 luc1`：只跑某些人物；`--brain random`：不花錢的亂按，只測模擬器本身。
- `--model`：預設 `claude-haiku-5-5`，可用 `SIM_MODEL` 換（例如 `claude-sonnet-5-5` 比較像人但貴 20 倍）。
- `--surprise off|on|random`：主面板多一排「你可能想按」（D192）。不給就是 `none`，跟以前一樣沒有建議；`off` 有那一排但只給最常按的 3 個；`on` 偶爾把第 3 格換成神經元自己挑的意外（帶骰子記號）；`random` 意外隨便抽，當對照組。`--surprise-eps`（預設 0.1）、`--surprise-t`（溫度）、`--surprise-prior <events.jsonl>`（先用舊批次教神經元）。每次建議記在 `surprise.jsonl`，`python3 tools/simulate/surprise.py <資料夾>...` 依模式算好意外率。
- `SIM_SANDBOX`：沙盒放哪（預設 /tmp）。每個人物一個子程序、一個沙盒：iPLoT 副本、家目錄都在裡面。

## 產出

- `events.jsonl`：一行一筆，欄位跟核心事件紀錄 v1 一樣（v、t、id、run、module、ver、kind、handler、role、caller、
  args、result、ms、ok、error、source、privacy、tags）。`source` 一律是 `synthetic`，`tags` 帶 persona 與 run_id。
  沙盒裡的核心有 events.py（kernel/events，D182）就用核心自己寫的事件（設 IPLOT_EVENT_SOURCE、IPLOT_EVENT_TAGS），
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

## 轉成訓練資料（MLX-LM）

```sh
python3 tools/simulate/to_train.py <sim 輸出資料夾>... --out /Volumes/剪輯素材/iplot-data/train/<日期> --bootstrap
```

- 每一步變成一題：「最近 8 步 + 現在的畫面」→「think + 下一步動作」（JSON）。不給學生看人物卡。
- `--max-synthetic 0.9`、`--real-weight 3`：合成題最多占九成，真人題重複三次。沒有真人資料要加 `--bootstrap`。
- `test.jsonl` 只放真人題與 `--reviewed` 名單裡人工審過的題；`valid.jsonl` 是整段拿出來的合成 run。
- 產出 `train/valid/test.jsonl`（`{"messages": [...]}`，MLX-LM 直接吃）和 `manifest.json`（比例、丟掉的原因、每份用了哪些 id）。

## 評測題與打分數

- `review_pick.py <sim 資料夾>... --n 200 --out items.json`：挑評測候選題（避開模擬器造成的假問題，人物與動作分散）。
- `review_page.html`：審題頁（對／錯／修改，只用滑鼠），結果存在頁面的資料庫，匯出成 JSONL 給 `to_train.py --reviewed`。
- `eval.py <訓練資料夾> [--pred 答案檔 | --mlx-model … --adapter …]`：在 test 上量合法 JSON、動作對、動作與目標都對，並跟「永遠回最常見動作」的笨辦法比。

## 每天一批（daily.py，2026-12-03 起）

```sh
python3 tools/simulate/daily.py --root /mnt/project-files/sim --budget 5
```

- 人物由程式從 12 個屬性的格子抽（`grid.py`：身分、科系、電腦熟練度、今天的目的、操作習慣、會不會被打斷、好奇心、耐心、出錯後、
  怎麼寫模組、寫出來的品質、取名習慣），一天裡每個值輪流排滿；Haiku 只負責照屬性寫成具體的人。描述跟已有的人太像
  （字的雙字組 Jaccard ≥ 0.45）或撞名就丟掉。
- 每個人都會寫或改模組：第 1 段新增或改一個模組（照那三格寫，品質不好或違反 AGENTS.md 的也照寫），第 2 段做今天的目的。
  `sim.py --keep-home` 讓同一個人的兩段依序跑、用同一個 iPLoT 資料夾，第 2 段的面板上有他自己做的模組（標 `mine`）。
  trace 與事件裡他自己做的模組標 `origin: "own"`、改過的別人的模組標 `"edited"`；報告列寫了幾次、第一次按成功的比例、
  問題種類（只看程式文字）、之後有沒有再用到。
- 每人跑 2 段，`sim.py --seed` 讓每段有不同的狀況與意外（`variety.py`）：什麼時候、熟不熟、上次在做什麼，
  好奇亂點／手快按錯（真的按到旁邊那個）／中途被叫走，某個模組第一次按會壞、用到一半多出一個新模組。
  這些在 trace 記成 `screen: "variety"`，不會變成題目。
- 操作軌跡去重（`audit.py`）：跟以前所有段比動作序列，相似度 ≥ 0.9 算同一種模式，同一種最多收 2 段，其餘放 `daily-dropped/`。
- 「沒見過的人」考卷：頭幾天以人物為單位挑 300 人，紀錄只寫到 `daily-heldout/`，名單 `holdout-personas.json`，永遠不進訓練。
- run 編號避開舊考卷的來源 run（`eval-source-runs.json`）。
- 收尾請 Sonnet（不是寫人的那個模型）抽查「合不合理、跟描述一不一致」，寫 `daily/<日期>/report.md` 與 `day.json`。
- 限制：人物寫的模組跟大腦在同一個程序跑。daily.py 不把金鑰放進 sim.py 的環境變數：給一個權限 600 的檔，
  sim.py 一啟動就讀出來、刪檔，再用管線交給每個人物的子程序（`/proc/self/environ` 與磁碟上都沒有）。但同程序的模組碼仍摸得到大腦的 client；
  要真的隔開得把模組放到另一個程序跑（D195 沒選的第三項）。
  所以模擬用的金鑰最好是另外一把、在 Anthropic Console 設了每月用量上限的，不要用主金鑰。每輪跑完會比對 `--root` 底下帳本與名單的大小和修改時間，被動過就停。
- 花費記在 `spend.json`（每月：之前的花費、保留給審查機器人的、每天）；整月到 `--month-cap` 就不跑。
