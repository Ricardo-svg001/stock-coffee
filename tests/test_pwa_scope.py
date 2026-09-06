"""Installed-app URL bar: manifest scope and apex Digital Asset Links."""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


class ManifestScopeSourceTests(unittest.TestCase):
    def test_tw_and_us_manifest_scope_is_site_root(self):
        for rel in ("markets/tw/app.py", "markets/us/app.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertRegex(
                src,
                r'"scope":\s*"/"',
                msg=f"{rel} manifest scope must be '/' so / and sibling cafés stay in the installed app",
            )
            # Must not keep the market-prefixed scope that caused the URL bar.
            self.assertNotIn(
                '"scope": _market_href("/")',
                src,
                msg=f"{rel} must not scope the PWA to only /tw or /us",
            )

    def test_in_app_only_hides_cross_origin_market_switch(self):
        for rel in ("markets/tw/app.py", "markets/us/app.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("in-app-cross-origin", src)
            self.assertIn("__MARKET_SWITCH_HREF__", src)
            self.assertNotRegex(
                src,
                r"html\.in-app\s+#mktBtn\s*\{",
                msg=f"{rel} must not hide same-origin /tw|/us market switches inside the app",
            )


class ApexAssetLinksTests(unittest.TestCase):
    def test_apex_assetlinks_payload_and_route(self):
        env = {
            "TWA_PACKAGE": "com.stockcafe.twstock",
            "TWA_FINGERPRINT": "AA:BB:CC:DD",
            "TWA_FINGERPRINT2": "11:22:33:44",
            "ENABLE_PREFETCH": "0",
            "ENABLE_DAILY_UPDATE": "0",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            # Import gateway module; avoid full market boot cost when possible.
            import app as gateway_app

            payload = gateway_app._twa_assetlinks_payload()
            self.assertEqual(len(payload), 1)
            self.assertEqual(
                payload[0]["target"]["package_name"], "com.stockcafe.twstock")
            self.assertEqual(
                payload[0]["target"]["sha256_cert_fingerprints"],
                ["AA:BB:CC:DD", "11:22:33:44"])

            with gateway_app.gateway.test_client() as client:
                resp = client.get("/.well-known/assetlinks.json")
            self.assertEqual(resp.status_code, 200)
            body = json.loads(resp.get_data(as_text=True))
            self.assertEqual(body[0]["target"]["package_name"],
                             "com.stockcafe.twstock")


if __name__ == "__main__":
    unittest.main()
