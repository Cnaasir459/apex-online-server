import tempfile
import unittest
from pathlib import Path

import auth


class AccountAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "accounts.sqlite3"
        auth.initialize(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_register_login_and_revoke(self):
        user, token = auth.create_user(self.db, "Player_One", "PLAYER@example.com", "correct horse battery")
        self.assertEqual(user["username"], "Player_One")
        self.assertIsNotNone(auth.user_for_token(self.db, token))

        login_result = auth.login(self.db, "player@example.com", "correct horse battery")
        self.assertIsNotNone(login_result)
        logged_user, login_token = login_result
        self.assertEqual(logged_user["id"], user["id"])
        self.assertIsNotNone(auth.user_for_token(self.db, login_token))

        auth.revoke_token(self.db, token)
        self.assertIsNone(auth.user_for_token(self.db, token))

    def test_wrong_password_is_rejected(self):
        auth.create_user(self.db, "Player_Two", "two@example.com", "correct horse battery")
        self.assertIsNone(auth.login(self.db, "two@example.com", "wrong password"))

    def test_duplicate_username_is_rejected_case_insensitively(self):
        auth.create_user(self.db, "Player_Three", "three@example.com", "correct horse battery")
        with self.assertRaises(ValueError):
            auth.create_user(self.db, "player_three", "other@example.com", "correct horse battery")

    def test_device_identifier_is_not_returned_or_stored_raw(self):
        user, _ = auth.create_user(self.db, "Player_Four", "four@example.com", "correct horse battery")
        result = auth.register_device(self.db, user["id"], "stable-device-identifier-123", "iPhone")
        self.assertTrue(result["registered"])
        with auth._database(self.db) as conn:
            stored = conn.execute("SELECT device_hash FROM devices").fetchone()["device_hash"]
        self.assertNotEqual(stored, "stable-device-identifier-123")
        self.assertEqual(len(stored), 64)


if __name__ == "__main__":
    unittest.main()
