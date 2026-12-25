# Changelog

「語言模型」這個模組的版本紀錄，格式跟 iPLoT 的 CHANGELOG.md 一樣（[Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)）。

## [Unreleased]

## [0.1.0] - 2026-12-22

第一版：在 iPLoT 裡問自己架的語言模型（OpenAI 的 chat completions 格式），別的模組也能透過角色 `llm.ask` 問（D202）。

### 新增
- 網址、模型名稱、逾時秒數、context 上限、回答長度上限在頁面的「設定」改，存在這台電腦的 `.local/設定.json`。金鑰只從環境變數 `IPLOT_LLM_KEY` 讀，不存檔。
- 一次只送一個問題，其他的排隊；伺服器忙或斷線會再試兩次，逾時不重送。
- 模型的思考（`<think>`）不顯示；一律請它用台灣繁體中文回答；對話太長時從最舊的開始丟。
