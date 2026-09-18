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
- Create a dedicated branch, make and review the changes there, open a PR, then merge that PR into `main`.
- Write every PR title and body as user-facing release notes: clearly state what changed, any important behavior or data-source changes, and notable limitations.
- The site footer's 「版本更新」 modal reads `version_updates.json`, which must contain the latest 10 merged PR release notes (PR number, title, body, date, URL).
- Every PR must update `version_updates.json` before merge: add that PR as the newest entry, use the PR title/body as the user-facing release note, use the PR/merge date, and trim the file back to 10 entries. Tool-generated PR footer markup may be omitted.
- Do not bypass the PR workflow for "small" changes; the public changelog depends on this file being updated inside each PR.
