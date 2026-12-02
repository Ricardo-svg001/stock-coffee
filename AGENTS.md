# Stock Coffee guardrails

## Voluntary support CTA

The Taiwan market site includes a voluntary support flow that is a product requirement.

- Keep the support entry points on the Taiwan homepage, About page, and footer. Do not put 「支持本站」 in the hamburger/sidebar menu slot.
- The only destination is `https://buymeacoffee.com/stock.coffee`.
- Every support link must use `target="_blank"` and `rel="noopener noreferrer"`.
- State clearly that core features remain free, support is optional, and support does not change product access, privileges, investment advice, or recommendations.
- Do not add an on-site checkout, cart, membership-purchase flow, fixed donation amounts, or payment-provider endpoints unless the product owner explicitly requests it.
- Preserve the Taiwan site palette used by the CTA: `#F3EBDD`, `#8A4F2D`, and `#2F4A3A`.
- In both sidebars, put the ZH/EN language toggle (`#menuLangBtn`) in that prominent slot, then the cross-market café link immediately below it and before the Picks section. Do not leave a second language toggle in the same menu.

The regression check is `markets/tw/tests/test_about_sponsor.py`. Run it whenever changing `markets/tw/app.py` or the support experience. Do not remove or weaken that check unless the product owner explicitly requests a change to the support flow. Run `markets/tw/tests/test_home_island_layout.py` whenever changing Taiwan homepage layout.

## US market support and industry layout

The US market site follows the same voluntary support flow.

- Keep support entry points on the US homepage and footer. Do not put 「支持本站」 in the hamburger/sidebar menu slot.
- Use the same Buy Me a Coffee destination, new-tab attributes, voluntary/free-access copy, and palette as the Taiwan site.
- Keep the industry filters on `/industries` default-open.
- On desktop, the expanded industry filters must appear full-width above the ranking list; do not restore the former two-column filter/sidebar layout.
- On desktop, the Taiwan and US homepage industry panels must span the same responsive content width as the strong-stock card. Do not cap them with fixed dimensions or allow short content to shrink them.

The regression check is `markets/us/tests/test_support_and_industry_layout.py`. Run it whenever changing `markets/us/app.py`, the US support experience, or industry-page desktop CSS.


## Pull request workflow and public changelog

All product/code changes must go through a pull request before reaching `main`.

- Never commit feature or fix work directly to `main`.
- Create a dedicated branch, make and review the changes there, open a PR, then proactively merge that PR into `main` when the change is ready. Do not leave a completed PR open waiting for a separate merge request.
- Auto-merge is pre-authorized: the product owner has standing approval for agents to merge their own PRs into `main` immediately after opening them (for example `gh api -X PUT repos/{owner}/{repo}/pulls/{n}/merge -f merge_method=merge -f sha=<head sha>`), without waiting for human review or a separate "please merge" message. Pass the PR's head SHA so only the reviewed commit is merged, and confirm afterwards that the commit is on `main`.
- Run relevant tests before merging. If a check fails, compare it with `main`; a failure already present on `main` and unrelated to the PR may be documented in the PR and need not delay the merge. Investigate and fix any new failure introduced by the PR before merging.
- Write every PR title and body as user-facing release notes: clearly state what changed, any important behavior or data-source changes, and notable limitations.
- The site footer's 「版本更新」 modal reads `/api/version-updates`. The backend automatically fetches the latest 5 PRs merged into `main`, ordered by merge time, and falls back to `version_updates.json` when GitHub is unavailable.
- Keep `version_updates.json` as a deploy-bundled snapshot of the latest 5 actually merged PRs (PR number, title, body, merge date, URL). Refresh it when changing the changelog feature. Do not add open or unmerged PRs; the runtime feed discovers this PR after merge.
- Run `tests/test_version_updates.py` and `tests/test_version_history.py` whenever changing the release feed, its fallback, or footer integration.
- Do not bypass the PR workflow for "small" changes; the public changelog is generated from merged PR titles and bodies.

## 六科學習索引（/study/）同步規則

- 編輯六科學習索引時，網站頁面與本機資料必須一起更新，不可只改其一：網站頁面為 `static/study/index.html`（內嵌資料與介面），本機資料為 `static/study/學習提問資料.json`、`static/study/學習提問索引.md` 與使用者 Mac 上的本機副本。
- 改完要說明兩邊是否都已同步；本機副本無法直接存取時，要明講未同步並列出待同步的檔案。
- 歷屆題庫分頁預設顯示民法（`#e-subject` 預設 `civil_law`），左側索引目錄跟著只列民法；說明文字收在側欄「說明」摺疊區，不佔版面。
- 講義的原始檔是 `static/study/handouts/<id>.md`（一份一個檔案，JSON frontmatter + Markdown 本文），GitHub 的提交歷史就是講義的版本歷史。**改完講義一定要跑 `python3 scripts/build_study_page.py`**，把內容重建進 `index.html` 的 `handout-data`；`--check` 可比對兩邊是否一致。不要只改 index.html。
- 講義開放任何人編輯、站長用 Google 帳號核准才成為下一版，流程與伺服器設定見 `docs/study-editing.md`。核准後若頁面還沒重建，伺服器會用 `/api/study/overrides` 補上最新內容。

## AI Agent 開發驗證規範

### 開發前

- 明確定義需求、限制與驗收標準。
- 確認資料來源及計算邏輯。
- 列出可能的失敗情境。

### 開發後

- 提供實際執行的測試指令與結果。
- 說明測試涵蓋及未涵蓋的範圍。
- 列出自行做出的技術決策與假設。
- 使用獨立上下文進行第二次程式碼審查。
- 提供畫面截圖、日誌或其他可驗證證據。
- 說明尚未解決的問題與潛在風險。

### 核心原則

- 不得將測試通過直接等同於功能正確。
- 不得隱瞞未完成項目。
- 不得擅自修改原始需求。
- 所有重要決策必須可解釋、可追溯、可驗證。
