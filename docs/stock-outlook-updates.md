# 個股未來展望與月度更新

台股及美股個股資訊頁顯示市值前 50 家公司的未來展望。排名優先使用既有市值快取，無快取時使用研究月份的名單並顯示基準日期。Alphabet 的 GOOG、GOOGL 共用一篇，名單按公司計算 50 家。名單由專案既有股票池產生；新增或可疑代碼的上市身分、市值與公司名稱須另行核實，不能把快取當作公告來源。

每月由使用者提出更新需求後，研究並提交新月份檔案；沒有排程或自動生成文章。舊月份檔案保留。若本月尚未完成，頁面保留最近已查核的文章，顯示真實更新日期與「本月尚待更新」。沒有已發布文章時明確標示待更新。

## 研究與發布

1. 重新取得兩個市場的市值快取，按照 `stock_outlook.select_companies` 產生各 50 家公司的名單。保留快取的日期、原始股票順位及公司順位，不把快取日期寫成今天。
2. 逐家公司查閱近期公告、法說會、監管申報及可靠產業資料。每篇至少兩個已實際讀取的來源，其中至少一個公司或監管機關原始來源。確認公司決策及產品計畫的時點；不要以過時的計畫冒充新進度。
3. 寫約 500 字繁體中文，分為「產業趨勢變化」、「公司決策方向」、「未來產品線規劃」。正文總長 400–650 字（不含空白）。每段透過 source_ids 連結支持該段的來源。公司已公告事實與研究推估要在正文清楚區分；未確認的產品或時程不當作公司承諾。
4. 建立 `research/outlooks/YYYY-MM.json`，保留舊月份檔案。完成查核才將文章 status 設為 published；updated_at 是本次實際查核日期。來源標示發布者、文章名稱、HTTPS 網址、查核日期；已知發布日期則填 published_at，未知不虛構。
5. 執行 `python scripts/validate_stock_outlooks.py --month YYYY-MM --require-complete`。只有台美各 50 篇通過檢核，才能聲稱首批或整月更新完成。確認完成後將根物件 publication_status 設為 published；標準 CI 會自動要求已發布月份台美各 50 篇完整。pending 月份允許分批研究，但不能宣稱整月已完成。
6. 透過分支與 PR 提交研究、通過相關測試後合併。每月更新只須新增 JSON 及必要名單調整，無須改動個股頁程式。

## 月度檔案格式

根物件包含 schema_version（1）、month、publication_status（pending 或 published）、selection 及 reports。selection.tw、selection.us 各有 as_of 與 companies（50 個公司物件，symbol、name、company_rank、market_rank）。reports.tw、reports.us 以公司標準代碼作為鍵。

單篇文章範例（以下為欄位示意，不可當作發布內容）：

```json
{
  "status": "draft",
  "updated_at": "2026-10-03",
  "sections": {
    "industry_trends": {"text": "依查核來源撰寫的產業趨勢。", "source_ids": ["ir", "industry"]},
    "company_direction": {"text": "公司已公告的決策與執行方向。", "source_ids": ["ir"]},
    "product_roadmap": {"text": "已公告產品規劃與明確標示的研究推估。", "source_ids": ["ir", "industry"]}
  },
  "sources": [
    {"id": "ir", "title": "實際公告標題", "publisher": "公司投資人關係",
     "url": "https://example.com/actual-announcement", "primary": true,
     "accessed_at": "2026-10-03", "published_at": "2026-10-01"},
    {"id": "industry", "title": "實際產業報告標題", "publisher": "報告發布機構",
     "url": "https://example.com/actual-report", "primary": false,
     "accessed_at": "2026-10-03"}
  ]
}
```

程式檢查完整性、日期、字數、引用及連結格式；來源是否真的支持文章內容仍須由研究者查核。頁面只讀取隨部署附帶的本地資料，沒有逐頁呼叫外部服務。

## 首批 2026 年 10 月資料

首批已完成台股與美股各 50 家、合計 100 篇，查核日期為 2026-10-03。研究名單沿用專案台股 2026-08-27、美股 2026-08-24 的市值快取，並非 10 月 3 日重新取得的即時市值排名。個股頁資格仍優先使用部署環境最新市值快取；名單變動後新進公司須另行研究，未寫的文章會顯示待更新。每篇保留查核來源與更新日期，每月依使用者指示另行更新。
