import os
import unittest
from unittest.mock import patch

import member_system


class PrivateResearchAllowlistCompatTest(unittest.TestCase):
    def test_email_in_uids_env_is_treated_as_email(self):
        with patch.dict(os.environ, {
            "PRIVATE_RESEARCH_EMAILS": "",
            "PRIVATE_RESEARCH_UIDS": "owner@example.com",
        }, clear=False):
            emails, uids = member_system._private_research_allowlists()
        self.assertIn("owner@example.com", emails)
        self.assertNotIn("owner@example.com", uids)

    def test_uid_and_email_can_be_mixed_across_both_envs(self):
        with patch.dict(os.environ, {
            "PRIVATE_RESEARCH_EMAILS": "firebaseUid123, Owner@Example.com",
            "PRIVATE_RESEARCH_UIDS": "second@example.com,anotherUid456",
        }, clear=False):
            emails, uids = member_system._private_research_allowlists()
        self.assertEqual(emails, {"owner@example.com", "second@example.com"})
        self.assertEqual(uids, {"firebaseUid123", "anotherUid456"})

    def test_access_still_fails_closed_when_unconfigured(self):
        with patch.dict(os.environ, {
            "PRIVATE_RESEARCH_EMAILS": "",
            "PRIVATE_RESEARCH_UIDS": "",
        }, clear=False):
            self.assertFalse(member_system._private_research_configured())
            self.assertFalse(member_system._private_research_allowed({
                "email": "owner@example.com", "uid": "firebaseUid123"
            }))


if __name__ == "__main__":
    unittest.main()
