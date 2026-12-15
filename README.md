# ai-worker-playground

第一版 AI Worker 讓中央派工系統透過子程序派送任務。需要 Python 3.10 以上與 Git，無須安裝 Python 套件。

## 架構與派工介面

1. 派工系統先將目標 Repo 準備為本機 Git 簽出，再啟動一次 `python3 worker.py`。將一個 JSON 物件寫入 stdin 並關閉串流。`task_id` 由派工系統指定，`repo` 指向 Git 工作目錄根目錄。
2. Worker 驗證任務、取得 `HEAD` 提交 SHA，並以同一筆提交讀取一般檔案。工作目錄中未提交的修改、符號連結與子模組內容排除在讀取範圍外。
3. Worker 逐行將 JSON 事件寫入 stdout，每行立即 flush。事件帶有 `task_id`，包含 `accepted`、`running`（`reading_repo`、`executing` 階段）以及終止狀態 `completed` 或 `failed`。輸入格式錯誤且無法取得任務 ID 時，`task_id` 為 `null`。
4. `completed` 事件提供 `commit`、`result`，程式結束碼為 `0`。`failed` 提供 `error`，結束碼為 `1`。派工系統可用 `task_id` 關聯事件並保存終止結果。

## 執行範例

以下指令從本專案根目錄執行。`list_files` 可離線運作，回傳指定提交的檔案路徑。

```sh
python3 worker.py <<'JSON'
{"task_id":"demo-1","repo":".","action":"list_files"}
JSON
```

`summarize_file` 接受相對於 Repo 根目錄的 `path`。Worker 將選定的 UTF-8 文字檔（最多 32 KiB）送至 OpenAI Responses API，並在 `result.summary` 回傳摘要。請先透過執行環境注入 `OPENAI_API_KEY`，並允許連線至 `api.openai.com`。可使用 `OPENAI_MODEL` 指定模型，預設為 `gpt-4.1-mini`。

```sh
python3 worker.py <<'JSON'
{"task_id":"demo-2","repo":".","action":"summarize_file","path":"README.md"}
JSON
```

派工系統應只傳入已授權讀取的本機 Repo 路徑，並且只對允許送往 OpenAI 的檔案使用摘要功能。Worker 以執行帳號權限讀取 Git，中央派工系統負責存取控制、排程與重試。

## 測試

```sh
python3 -m unittest -v
```

測試會建立暫存 Git Repo，驗證命令列事件、提交內容、失敗回報，以及摘要請求與回應處理。模型 API 由測試替身模擬，可離線執行。
