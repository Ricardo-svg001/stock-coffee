# 把網站做成 Android App 上架 Google Play（TWA）

> ## ⏸ Android App 暫時不更新
>
> 作者已不使用 Android App，這份文件**暫時不維護**。下面的網址（`tw-stock-screener-q888.onrender.com`）是舊的 Render 網站，已經停用，若要重啟 Android 上架，需要先改成 `https://stock-coffee.com`、重新打包 .aab 並更新 `TWA_PACKAGE`、`TWA_FINGERPRINT` 等設定。
> 網站本身的部署與更新請看 `docs/deploy.md`。

你的網站已是 PWA，用 TWA（Trusted Web Activity）打包最省力：
一個官方認證的殼全螢幕載入你的 Render 網站，維護一份程式即可，
網站更新 App 內容就跟著更新，不必重新上架。

App 端該補的東西我已經幫你做好（manifest 強化、assetlinks 路由、隱私權政策頁）。
以下是你要操作的流程。

---

## 已決定的固定設定值（三處必須完全一致）

- **應用程式名稱**：台股咖啡館
- **套件名稱 / Package ID**：`com.stockcafe.twstock`
  - Play Console 建立應用時填這個
  - PWABuilder 打包時的「Package ID」欄位填**一模一樣**這個
  - 之後填進 Render 環境變數 `TWA_PACKAGE` 也是這個
  - ⚠️ 上傳 .aab 後永遠不能改
- **預設語言**：繁體中文 zh-TW　**類別**：財經
- **商店圖檔**（已產好，在 `icon_assets/`）：
  - 高解析圖示 512×512 → `play_icon_512.png`
  - Feature graphic 1024×500 → `play_feature_graphic_1024x500.png`
  - 隱私權政策網址 → https://tw-stock-screener-q888.onrender.com/privacy

> ⚠️ 新個人開發者帳號規定：正式上架前需先跑封閉測試（至少 12 位測試者、
> 持續 14 天）才能申請正式版。公司/機構帳號無此限制。

---

## 前置：先把最新版部署上線

雙擊「部署.command」把目前程式推上 GitHub → Render，等變回 Deployed。
確認以下網址都正常：
- 首頁            https://tw-stock-screener-q888.onrender.com
- 隱私權政策      https://tw-stock-screener-q888.onrender.com/privacy
- manifest        https://tw-stock-screener-q888.onrender.com/manifest.json


## 步驟一：用 PWABuilder 打包（不需 Android Studio）

1. 到 https://www.pwabuilder.com
2. 輸入你的網址 https://tw-stock-screener-q888.onrender.com → Start
3. 它會檢測 PWA 並評分，若有紅字缺項先修（多半是圖示或 manifest，已幫你補齊）
4. 按 Package For Stores → Android → Generate
5. 下載到一個 zip，裡面有：
   - `app-release-signed.aab`  ← 上傳 Play 用
   - 簽章金鑰（signing key）與 `assetlinks.json`
   - 裡面會標明 package name（例如 com.你的名稱.twstock）
     和 SHA256 fingerprint（簽章指紋）
   ⚠️ 簽章金鑰檔要自己保管好、備份起來，遺失後就無法再更新這個 App。


## 步驟二：完成 Digital Asset Links 驗證（App 端）

沒做好的話，開 App 上方會出現網址列（TWA 驗證失敗）。

1. 從 PWABuilder 給的資料找出：
   - package name
   - SHA256 cert fingerprint（一長串 AA:BB:CC... 的十六進位）
2. 到 Render → 你的 web 服務 → Environment 新增兩個變數：
   - `TWA_PACKAGE`      = 那個 package name
   - `TWA_FINGERPRINT`  = 那串 SHA256 指紋（若有多組用逗號分隔）
3. 存檔重新部署後，開這個網址確認有內容（不是空陣列 []）：
   https://tw-stock-screener-q888.onrender.com/.well-known/assetlinks.json

   注意：Google Play 用「Play App Signing」時，Play 會再幫你的 App 重新簽章，
   真正要填的指紋要以 Play Console → 測試與發布 → App 完整性（App signing）
   裡顯示的 SHA-256 為準。上傳 aab 後回來把這個指紋補進 TWA_FINGERPRINT。


## 步驟三：在 Google Play Console 建立與送審

1. Play Console → 建立應用程式，填名稱「台股策略選股器」、語言繁中、類別「財經」
2. 商店資訊：
   - 簡短/完整說明（可參考 manifest 的 description）
   - App 圖示（用 icon.png，需 512x512）
   - 手機截圖至少 2 張（開 App 各功能頁截圖即可）
   - 隱私權政策網址：https://tw-stock-screener-q888.onrender.com/privacy
3. 內容分級問卷、資料安全表單（誠實填：資料存裝置、推播訂閱存伺服器、不販售）
4. 正式版 → 建立發布 → 上傳 `app-release-signed.aab`
5. 送出審核（首個 App 常需數天；Google 新開發者帳號可能要求先做 14 天封閉測試）


## 常見審核注意

- 「純 webview 殼」會被擋，但真正的 PWA 用 TWA 通常會過（你有推播、離線、加入主畫面等原生體驗）。
- 金融/投資類：務必保留「不構成投資建議」聲明（App 內選單七與隱私權政策都已寫入）。
- 資料安全表單要與隱私權政策一致，否則會被退。


## iOS（之後再做）

Google 帳號只能上架 Android。iPhone 版要另外用 Apple Developer 帳號（年費 $99）
走 App Store，一樣可用 PWABuilder 產生 iOS 專案，但需要 Mac + Xcode 打包上傳。
建議先把 Android 這條走通、驗證需求後再處理 iOS。
