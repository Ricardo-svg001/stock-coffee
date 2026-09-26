import os
import unittest
from unittest.mock import patch

from flask import Flask

import member_system


class MemberSystemTests(unittest.TestCase):
    def test_free_and_paid_limits_are_separate(self):
        self.assertEqual(member_system._plan_limits("free")["alerts"], 3)
        self.assertEqual(member_system._plan_limits("pro")["alerts"], 100)
        self.assertEqual(member_system._plan_limits("free")["watchlist"], 10)

    @patch.dict(
        os.environ,
        {
            "FIREBASE_API_KEY": "test-api-key",
            "FIREBASE_AUTH_DOMAIN": "stock-coffee-test.firebaseapp.com",
            "FIREBASE_PROJECT_ID": "stock-coffee-test",
            "FIREBASE_APP_ID": "1:123:web:abc",
            "FIREBASE_MESSAGING_SENDER_ID": "123",
        },
        clear=False,
    )
    def test_public_firebase_config_endpoint(self):
        app = Flask(__name__)
        member_system.attach_member_api(app, market="tw")
        with app.test_client() as client:
            response = client.get("/api/account/config")
            self.assertEqual(response.status_code, 200)
            body = response.get_json()
            self.assertTrue(body["enabled"])
            self.assertEqual(body["market"], "tw")
            self.assertEqual(body["firebase"]["projectId"], "stock-coffee-test")
            self.assertNotIn("FIREBASE_SERVICE_ACCOUNT_JSON", body["firebase"])

    def test_symbol_normalization(self):
        self.assertEqual(member_system._clean_symbol(" 2330 "), "2330")
        self.assertEqual(member_system._clean_symbol("aapl"), "AAPL")

    @patch.dict(os.environ, {"PRIVATE_RESEARCH_EMAILS": "", "PRIVATE_RESEARCH_UIDS": ""}, clear=False)
    def test_private_research_fails_closed_without_allowlist(self):
        self.assertFalse(member_system._private_research_configured())
        self.assertFalse(member_system._private_research_allowed({"email": "owner@example.com", "uid": "owner"}))

    @patch.dict(os.environ, {"PRIVATE_RESEARCH_EMAILS": "Owner@Example.com", "PRIVATE_RESEARCH_UIDS": ""}, clear=False)
    def test_private_research_email_allowlist_is_case_insensitive(self):
        self.assertTrue(member_system._private_research_configured())
        self.assertTrue(member_system._private_research_allowed({"email": "owner@example.com"}))
        self.assertFalse(member_system._private_research_allowed({"email": "other@example.com"}))


if __name__ == "__main__":
    unittest.main()


def test_semiconductor_snapshot_is_only_returned_to_authorized_owner():
    from types import SimpleNamespace
    market = SimpleNamespace(get_semiconductor_2x_signal=lambda: {"as_of": "2026-09-25"})
    application = Flask('private-semiconductor-regression')
    member_system.attach_member_api(application, market='us', market_module=market)
    endpoint = '/api/account/semiconductor-2x-signal'
    with patch.dict(os.environ, {'PRIVATE_RESEARCH_EMAILS': 'owner@example.com',
                                 'PRIVATE_RESEARCH_UIDS': ''}, clear=False):
        with application.test_client() as client:
            assert client.get(endpoint).status_code == 401
            with patch.object(member_system, '_verify_id_token',
                              return_value={'email': 'other@example.com', 'uid': 'other'}):
                response = client.get(endpoint, headers={'Authorization': 'Bearer test'})
                assert response.status_code == 403
                assert 'data' not in response.get_json()
            with patch.object(member_system, '_verify_id_token',
                              return_value={'email': 'owner@example.com', 'uid': 'owner'}):
                response = client.get(endpoint, headers={'Authorization': 'Bearer test'})
                assert response.status_code == 200
                assert response.get_json() == {'ok': True, 'data': {'as_of': '2026-09-25'}}
