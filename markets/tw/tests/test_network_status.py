import os
import re
import sys
import types
import unittest

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class NetworkStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.app.test_client()
        cls.html = cls.client.get("/").get_data(as_text=True)

    def test_offline_notice_starts_empty(self):
        match = re.search(
            r'<div id="networkNotice"[^>]*>(.*?)</div>', self.html, re.S)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).strip(), "")

    def test_frontend_verifies_server_instead_of_trusting_navigator_flag(self):
        self.assertIn("_origFetch('/healthz?_=' + Date.now()", self.html)
        self.assertIn("if (_networkFailures >= 2)", self.html)
        self.assertIn("if (isApi) markNetworkReachable();", self.html)
        self.assertNotIn("classList.toggle('show', !navigator.onLine)", self.html)

    def test_health_check_is_public_and_not_cacheable(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ok")
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))


if __name__ == "__main__":
    unittest.main()
