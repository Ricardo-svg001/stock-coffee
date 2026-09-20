# 版本更新資料來源

台／美股頁尾都呼叫同站 `/api/version-updates`。後端讀取 GitHub 的 closed PR，排除沒有 `merged_at` 或非 main 的紀錄，依合併時間降冪顯示最近 10 筆。PR 編號及最後留言時間都不是版本排序依據。

GitHub API 按更新時間分頁；即使舊 PR 新增留言，也會繼續往下讀，直到確認後面的頁面不可能改變最近 10 筆。每頁 100 筆，最多 5 頁；無法確認完整結果時使用 fallback，不回傳可能錯誤的「最近 10 筆」。每次請求有連線 3 秒、讀取 5 秒逾時。

成功結果在每個 worker 快取 5 分鐘。同時到達的請求共用一次更新。GitHub 逾時、限流、HTTP 錯誤、JSON 格式錯誤或無有效合併紀錄時，改讀部署包的 `version_updates.json`，60 秒後才能重試 GitHub。瀏覽器回應使用 `Cache-Control: no-store`。若連本機檔案也無法讀取，API 回傳 503，由既有視窗顯示暫時無法取得更新。

目前 `Ricardo-svg001/stock-coffee` 是私有 repo，匿名 GitHub API 回傳 404。正式環境必須設定可讀取此 repo 的 `GITHUB_TOKEN`（fine-grained token 的 Pull requests: Read 權限）；未設定時使用本機備援。token 只放在伺服器對 GitHub 的請求標頭，不回傳前端，也不寫進版本檔或日誌。不要把開發機的個人 token 寫入部署檔案。JSON 的 `source` 為 `github` 或 `bundled`，方便診斷。

`version_updates.json` 是離線備援快照，只放已合併 PR，依實際合併時間排序。新 PR 未合併前不預先加入；合併後 GitHub 來源會自動發現。備援快照可能比即時 GitHub 舊，修改版本功能時應一併更新。

## 2026-09-20 缺漏調查

- #48 將來源改成只讀部署內 JSON，當時移除了 runtime GitHub 依賴。
- #58 的部署快照首筆是 #58；#59 才把首筆更新成 #59。
- #60（dde1fd7）、#61（0ee389b）、#62（17fc9dc）只改台／美股 app.py，沒有更新 JSON，因此即使功能已部署，紀錄仍停在 #59。
- 本次調查時正式站 `/api/version-updates` 首筆為 #59，#60～#62 缺漏。歷史上曾顯示到 #58 與讀到 #58 的部署快照一致；缺少當時部署日誌，無法進一步確認當時是否有部署延遲或舊 worker。
- #63 的 JSON 也未補回 #60～#62。本次以 GitHub 真實合併時間重新建立 10 筆備援快照，包含 #63、#62、#61、#60。

執行回歸測試：`python -m pytest tests/test_version_updates.py tests/test_version_history.py -q`。
