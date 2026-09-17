# Taiwan Stock Coffee guardrails

## Voluntary support CTA

The Taiwan market site includes a voluntary support flow that is a product requirement.

- Keep the support entry points in the sidebar, Taiwan homepage, About page, and footer.
- The only destination is `https://buymeacoffee.com/stock.coffee`.
- Every support link must use `target="_blank"` and `rel="noopener noreferrer"`.
- State clearly that core features remain free, support is optional, and support does not change product access, privileges, investment advice, or recommendations.
- Do not add an on-site checkout, cart, membership-purchase flow, fixed donation amounts, or payment-provider endpoints unless the product owner explicitly requests it.
- Preserve the Taiwan site palette used by the CTA: `#F3EBDD`, `#8A4F2D`, and `#2F4A3A`.

The regression check is `markets/tw/tests/test_about_sponsor.py`. Run it whenever changing `markets/tw/app.py` or the support experience. Do not remove or weaken that check unless the product owner explicitly requests a change to the support flow.
