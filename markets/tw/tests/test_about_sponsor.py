import json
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
    def test_who_body_and_three_island_buttons(self):
        self.assertIn("大盤環境與產業趨勢", app.PAGE)
        self.assertIn("歡迎小額贊助", app.PAGE)
        self.assertIn('class="ab-sponsor"', app.PAGE)
        self.assertIn("小額支持", app.PAGE)
        self.assertIn("一起維護網站", app.PAGE)
        self.assertIn("支持網站", app.PAGE)
        self.assertIn("協助分攤營運成本", app.PAGE)
        self.assertIn("支持伺服器", app.PAGE)
        self.assertIn("協助分攤主機與資料成本", app.PAGE)
        self.assertNotIn("贊助罐裝咖啡", app.PAGE)
        self.assertNotIn("剛好一杯", app.PAGE)
        self.assertNotIn("撐一個月的電", app.PAGE)
        self.assertIn("NT$50", app.PAGE)
        self.assertIn("NT$150", app.PAGE)
        self.assertIn("NT$500", app.PAGE)
        self.assertIn('data-sponsor-plan="can"', app.PAGE)
        self.assertIn('data-sponsor-plan="specialty"', app.PAGE)
        self.assertIn('data-sponsor-plan="server"', app.PAGE)
        self.assertIn("ab-sponsor-btn featured", app.PAGE)
        self.assertIn("所有功能維持免費。贊助為自願支持，不會取得額外功能或投資服務。", app.PAGE)
        self.assertEqual(app.SPONSOR_PLANS[0]["label_zh"], "小額支持")
        self.assertEqual(app.SPONSOR_PLANS[1]["label_zh"], "支持網站")
        self.assertEqual(app.SPONSOR_PLANS[2]["label_zh"], "支持伺服器")

    def test_coming_soon_dialog_is_wired(self):
        self.assertIn('id="sponsorSoonDialog"', app.PAGE)
        self.assertIn("功能將於近期上線", app.PAGE)
        self.assertIn("[data-sponsor-plan]", app.PAGE)
        self.assertIn('id="sponsorSoonOk"', app.PAGE)

    def test_english_keys_cover_sponsor_copy(self):
        for key in (
            "ab.sponsorKicker", "ab.sponsor50", "ab.sponsor50sub", "ab.sponsor150",
            "ab.sponsor150sub", "ab.sponsor500", "ab.sponsor500sub", "ab.sponsorNote",
            "ab.sponsorSoonTitle",
            "ab.sponsorSoonBody", "ab.sponsorSoonOk",
        ):
            self.assertIn('"%s":' % key, app.PAGE)

    def test_newebpay_stub_routes(self):
        client = app.app.test_client()
        plans = client.get("/api/sponsor/plans")
        self.assertEqual(plans.status_code, 200)
        body = plans.get_json()
        self.assertEqual(body["provider"], "newebpay")
        self.assertEqual(body["status"], "coming_soon")
        self.assertEqual([p["amount"] for p in body["plans"]], [50, 150, 500])

        checkout = client.post(
            "/api/sponsor/newebpay",
            data=json.dumps({"plan": "specialty"}),
            content_type="application/json",
        )
        self.assertEqual(checkout.status_code, 503)
        pay = checkout.get_json()
        self.assertEqual(pay["status"], "coming_soon")
        self.assertEqual(pay["plan"]["amount"], 150)
        self.assertEqual(pay["message"], "功能將於近期上線")

        bad = client.post(
            "/api/sponsor/newebpay",
            data=json.dumps({"plan": "gold"}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        notify = client.post("/api/sponsor/newebpay/notify")
        self.assertEqual(notify.status_code, 503)
        ret = client.post("/api/sponsor/newebpay/return")
        self.assertEqual(ret.status_code, 503)


if __name__ == "__main__":
    unittest.main()
