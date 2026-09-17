import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class AboutSponsorTests(unittest.TestCase):
    def test_support_ctas_use_one_safe_external_destination(self):
        self.assertIn("__BUY_ME_A_COFFEE_URL__", app.PAGE)
        self.assertIn("支持這家咖啡館", app.PAGE)
        self.assertIn("所有主要功能都維持免費", app.PAGE)
        self.assertIn("支持完全自願，不影響任何功能、權限", app.PAGE)
        self.assertIn('target="_blank" rel="noopener noreferrer"', app.PAGE)
        self.assertNotIn('class="navitem nav-support"', app.PAGE)
        self.assertIn('class="navitem menu-action nav-lang"', app.PAGE)
        self.assertIn('id="menuLangBtn"', app.PAGE)
        self.assertIn('class="support-cafe-card"', app.PAGE)
        self.assertIn('class="ab-support-link"', app.PAGE)
        self.assertIn("#F3EBDD", app.PAGE)
        self.assertIn("#8A4F2D", app.PAGE)
        self.assertIn("#2F4A3A", app.PAGE)

        client = app.app.test_client()
        href = 'href="%s" target="_blank" rel="noopener noreferrer"' % app.BUY_ME_A_COFFEE_URL
        home_html = client.get("/").get_data(as_text=True)
        about_html = client.get("/about").get_data(as_text=True)
        start = home_html.index('<nav id="sidebar">')
        sidebar = home_html[start:home_html.index('</nav>', start)]
        self.assertIn('id="menuLangBtn"', sidebar)
        self.assertIn('class="navitem menu-action nav-lang"', sidebar)
        self.assertNotIn(href, sidebar)
        self.assertNotIn("支持本站", sidebar)
        self.assertGreaterEqual(home_html.count(href), 2)  # homepage, footer
        self.assertIn(href, about_html)  # dedicated About-page CTA
        self.assertNotIn("__BUY_ME_A_COFFEE_URL__", home_html)
        self.assertNotIn("__BUY_ME_A_COFFEE_URL__", about_html)

    def test_support_url_has_a_safe_default_and_rejects_non_bmc_override(self):
        self.assertEqual(
            app.BUY_ME_A_COFFEE_URL,
            "https://buymeacoffee.com/stock.coffee",
        )
        previous = os.environ.get("BUY_ME_A_COFFEE_URL")
        try:
            os.environ["BUY_ME_A_COFFEE_URL"] = "https://example.com/not-bmc"
            self.assertEqual(
                app._buy_me_a_coffee_url(),
                "https://buymeacoffee.com/stock.coffee",
            )
        finally:
            if previous is None:
                os.environ.pop("BUY_ME_A_COFFEE_URL", None)
            else:
                os.environ["BUY_ME_A_COFFEE_URL"] = previous

    def test_no_onsite_checkout_or_fixed_amounts_remain(self):
        self.assertNotIn("newebpay", app.PAGE.lower())
        self.assertNotIn("data-sponsor-plan", app.PAGE)
        for amount in ("NT$50", "NT$150", "NT$500"):
            self.assertNotIn(amount, app.PAGE)

        client = app.app.test_client()
        self.assertEqual(client.post("/api/sponsor/newebpay").status_code, 404)
        self.assertEqual(client.get("/api/sponsor/plans").status_code, 404)


if __name__ == "__main__":
    unittest.main()
