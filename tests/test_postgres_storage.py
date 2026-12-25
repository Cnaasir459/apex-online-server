import os
import unittest
import uuid

if not os.getenv("DATABASE_URL"):
    raise unittest.SkipTest("DATABASE_URL is not configured for PostgreSQL integration tests")

import storage
import postgres_auth


class PostgreSQLPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.initialize()

    def test_account_login_token_and_device_persist(self):
        suffix = uuid.uuid4().hex[:10]
        user, token = postgres_auth.create_user("Test_" + suffix, suffix + "@example.com", "a-long-test-password")
        self.assertEqual(postgres_auth.user_for_token(token)["id"], user["id"])
        self.assertIsNotNone(postgres_auth.login(suffix + "@example.com", "a-long-test-password"))
        self.assertIsNone(postgres_auth.login(suffix + "@example.com", "wrong-password"))
        device = postgres_auth.register_device(user["id"], "stable-device-id-" + suffix, "Test phone")
        self.assertTrue(device["registered"])
        postgres_auth.revoke_token(token)
        self.assertIsNone(postgres_auth.user_for_token(token))

    def test_unbanned_players_disappear_from_active_ban_reports(self):
        player_id = "ban-test-" + uuid.uuid4().hex
        storage.add_moderation(player_id, "test ban", "ban")
        self.assertTrue(any(row["playerId"] == player_id for row in storage.get_moderation()["banned"]))
        self.assertEqual(storage.unban_player(player_id), 1)
        self.assertFalse(any(row["playerId"] == player_id for row in storage.get_moderation()["banned"]))

    def test_stats_and_session_persist(self):
        suffix = uuid.uuid4().hex
        stats = {"playerId": suffix, "kills": 3, "deaths": 1, "playtime": 90, "level": 2, "xp": 15}
        storage.put_stats(stats)
        self.assertEqual(storage.get_stats(suffix)["kills"], 3)
        session = {"sessionId": str(uuid.uuid4()), "sessionName": "CI lobby", "players": [suffix],
                   "host": suffix, "createdAt": "2026-01-01T00:00:00+00:00",
                   "password": None, "maxPlayers": 8}
        storage.create_session(session)
        loaded = storage.get_session(session["sessionId"])
        self.assertEqual(loaded["players"], [suffix])
        loaded["players"].append("second-player")
        storage.update_session(loaded)
        self.assertIn("second-player", storage.get_session(session["sessionId"])["players"])


if __name__ == "__main__":
    unittest.main()
