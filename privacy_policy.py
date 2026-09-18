"""Current Stock Coffee privacy policy shown by the Taiwan privacy route.

Kept outside the legacy giant market module so account-related privacy changes can
be reviewed and rolled back independently.
"""

PRIVACY_PAGE = r"""<!DOCTYPE html>
<html lang="zh-Hant-TW">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>隱私權政策 - Stock Coffee</title>
<meta name="description" content="Stock Coffee 隱私權政策：說明 Google / Firebase 登入、會員雲端同步、瀏覽器本機資料、推播提醒與第三方服務的資料處理方式。">
<link rel="canonical" href="https://stock-coffee.com/privacy">
<meta name="robots" content="index,follow">
<style>
  html{min-height:100%;background:#F3EBDD;overscroll-behavior-y:none}
  body{box-sizing:border-box;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang TC","Noto Sans TC",sans-serif;max-width:760px;min-height:100vh;min-height:100dvh;margin:0 auto;padding:28px 22px 56px;line-height:1.9;color:#2F4A3A}
  h1{margin:0 0 8px;color:#2F4A3A;font-size:30px;line-height:1.3}
  h2{font-size:18px;margin:30px 0 8px;color:#8A4F2D}
  p,li{font-size:15px}
  ul{padding-left:22px}
  .updated{margin:0 0 26px;color:#6f645c;font-size:13px}
  .note{padding:13px 15px;border-radius:14px;background:#fffaf2;border:1px solid #dfd0ba}
  a{color:#8A4F2D}
  code{font-size:.92em;background:#fffaf2;padding:1px 5px;border-radius:5px}
  footer{margin-top:34px;padding-top:18px;border-top:1px solid #d8c9b4;font-size:13px;color:#6f645c}
</style>
</head>
<body>
<h1>隱私權政策</h1>
<p class="updated">最後更新日期：2026 年 9 月 18 日</p>

<p class="note">Stock Coffee 的公開研究與核心工具可在不登入的情況下使用。Google 登入是為了提供會員辨識、跨裝置同步與提醒等便利功能；目前不提供 Email / 密碼登入。</p>

<h2>一、Google 登入與會員帳號資料</h2>
<p>當你選擇「使用 Google 登入」時，本站透過 <b>Firebase Authentication</b> 驗證你的 Google 帳號。依 Google / Firebase 實際回傳內容，本站可能取得並保存以下基本資料：</p>
<ul>
  <li>Firebase 使用者識別碼（Firebase UID）</li>
  <li>Google 帳號電子郵件地址</li>
  <li>Google 顯示名稱</li>
  <li>Google 個人頭像網址</li>
</ul>
<p>這些資料用於辨識會員、顯示登入狀態及把你的會員功能資料連結到正確帳號。本站<b>不會取得或保存你的 Google 密碼</b>，也不會因為 Google 登入而取得 Gmail、Google Drive、聯絡人、日曆或其他未經你授權的 Google 內容。</p>

<h2>二、會員功能資料</h2>
<p>登入後，本站可能將你主動建立或設定的會員功能資料保存於本站資料庫，以便跨裝置使用，包括：</p>
<ul>
  <li>台股自選股清單與風控狀態</li>
  <li>已儲存的篩選條件</li>
  <li>價格提醒設定、提醒狀態及必要的推播訂閱資訊</li>
  <li>會員方案、帳號狀態及維持服務所需的基本時間資訊</li>
</ul>
<p>這些資料只用於提供登入、會員辨識、雲端同步、價格提醒及相關網站功能，不會出售會員資料，也不會把會員資料拿來建立與投資研究無關的個人檔案。</p>

<h2>三、未登入使用者與瀏覽器本機資料</h2>
<p>未登入時，部分功能仍會把你的設定保存在目前裝置的瀏覽器 <code>localStorage</code> 或其他瀏覽器儲存空間，例如自選股、風控輸入、試算資料及已儲存篩選條件。這些本機資料通常不會因瀏覽器本機儲存本身而自動上傳；當你登入並啟用會員同步時，支援同步的資料才可能與本站伺服器合併並保存。</p>

<h2>四、Cookie、登入狀態與訪客統計</h2>
<p>本站會使用維持網站運作所需的瀏覽器儲存機制。Firebase Authentication 可能在瀏覽器中保存必要的登入狀態，以便你重新開啟網站時維持登入。</p>
<p>本站另使用第一方訪客統計 Cookie <code>sc_vid</code>，用於估算全站不同瀏覽器的造訪規模。此 Cookie 約保存 12 個月、限本站網域使用；伺服器保存的是經雜湊的識別值與彙總統計，不以此進行會員身分辨識或個人化廣告。</p>

<h2>五、價格提醒與推播</h2>
<p>若你主動建立價格提醒，本站會保存股票代號、目標價格、提醒狀態及瀏覽器提供的推播訂閱資訊，以便發送你要求的通知。登入會員的提醒可與會員帳號連結；未登入時，提醒可能以瀏覽器端識別方式運作。你可以在網站提供的功能中刪除提醒。</p>

<h2>六、第三方服務</h2>
<p>本站使用 Google / Firebase 提供 Google 登入與 Firebase Authentication。Google 與 Firebase 可能依其服務條款與隱私政策處理提供服務所必要的資訊。你可閱讀：</p>
<ul>
  <li><a href="https://policies.google.com/privacy?hl=zh-TW" rel="noopener noreferrer">Google 隱私權政策</a></li>
  <li><a href="https://firebase.google.com/support/privacy" rel="noopener noreferrer">Firebase Privacy and Security</a></li>
</ul>
<p>股價、財報與市場資料可能來自台灣證券交易所、公開資訊觀測站、FinMind 或其他公開資料來源；推播通知可能透過 Google、Apple、Mozilla 等瀏覽器或作業系統供應商的推播服務傳送。</p>
<p>本站的瀏覽器網頁可能使用 Google AdSense 刊登廣告。Google 及其他第三方廣告供應商可能使用 Cookie 或類似技術提供及衡量廣告。你可以前往 <a href="https://adssettings.google.com/" rel="noopener noreferrer">Google 廣告設定</a> 管理廣告偏好，也可閱讀 <a href="https://policies.google.com/technologies/partner-sites?hl=zh-TW" rel="noopener noreferrer">Google 如何使用合作夥伴網站或應用程式的資訊</a>。</p>

<h2>七、資料保存與刪除</h2>
<p>瀏覽器本機資料可以透過網站提供的清除功能，或由你自行清除瀏覽器網站資料。價格提醒可由提醒列表刪除。</p>
<p>會員帳號與雲端同步資料會在提供會員功能所合理需要的期間保存。若你希望刪除 Stock Coffee 會員帳號資料、會員對應資料或雲端同步資料，可來信 <a href="mailto:seer51000@gmail.com?subject=Stock%20Coffee%20會員資料刪除">seer51000@gmail.com</a> 提出要求。我們可能需要先確認提出要求的人是該帳號本人。刪除本站會員資料不等於刪除你的 Google 帳號。</p>

<h2>八、資料安全</h2>
<p>本站採用 HTTPS、Firebase 驗證及伺服器端權限檢查等措施降低未授權存取風險，但任何網路服務都無法保證絕對安全。請妥善保護自己的 Google 帳號與裝置。</p>

<h2>九、投資免責聲明</h2>
<p>本站提供的篩選、指標、計算、統計與研究內容僅為資料整理與試算工具，<b>不構成任何投資建議</b>。投資決策應由使用者依自身情況獨立判斷。</p>

<h2>十、政策更新與聯絡方式</h2>
<p>當會員功能、使用的第三方服務或資料處理方式有重大變更時，本政策可能隨之更新，並在本頁標示最新日期。</p>
<p>如對本隱私權政策或會員資料處理有疑問，請聯絡：<a href="mailto:seer51000@gmail.com">seer51000@gmail.com</a></p>

<footer>Stock Coffee · 隱私權政策</footer>
</body>
</html>"""
