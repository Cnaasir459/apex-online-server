"""Account-bound multiplayer API contract tests.

These tests run against both the file-backed legacy application and the
PostgreSQL application. On CI, PostgreSQL is an ephemeral service database.
"""
from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path

ADMIN_KEY = os.environ.get("ADMIN_API_KEY") or "api-contract-test-admin-key"
os.environ["ADMIN_API_KEY"] = ADMIN_KEY


class AccountBoundAPIContract:
    """Shared test cases; mixed into one TestCase per backend implementation."""

    client = None  # type: ignore[assignment]

    def _register(self, prefix: str = "Api") -> tuple[dict, str]:
        suffix = uuid.uuid4().hex[:12]
        response = self.client.post(
            "/auth/register",
            json={
                "username": f"{prefix}_{suffix}",
                "email": f"{prefix.lower()}-{suffix}@example.com",
                "password": "correct horse battery staple",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["tokenType"], "Bearer")
        self.assertTrue(body["accessToken"])
        self.assertEqual(body["user"]["username"], f"{prefix}_{suffix}")
        return body["user"], body["accessToken"]

    def _auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def test_register_login_me_device_logout(self) -> None:
        user, token = self._register("Auth")
        me = self.client.get("/auth/me", headers=self._auth(token))
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["user"]["id"], user["id"])
        self.assertTrue(me.json()["authenticated"])

        email = user["email"]
        login = self.client.post(
            "/auth/login", json={"email": email, "password": "correct horse battery staple"}
        )
        self.assertEqual(login.status_code, 200, login.text)
        new_token = login.json()["accessToken"]
        self.assertNotEqual(new_token, token)
        self.assertEqual(login.json()["user"]["id"], user["id"])

        device_raw_id = "device-" + uuid.uuid4().hex
        device = self.client.post(
            "/auth/device",
            headers=self._auth(new_token),
            json={"deviceId": device_raw_id, "deviceName": "CI test device"},
        )
        self.assertEqual(device.status_code, 200, device.text)
        self.assertTrue(device.json()["success"])
        self.assertTrue(device.json()["device"]["registered"])
        self.assertNotIn(device_raw_id, device.text)

        unauthenticated_device = self.client.post(
            "/auth/device", json={"deviceId": device_raw_id, "deviceName": "No auth"}
        )
        self.assertEqual(unauthenticated_device.status_code, 401)

        logout = self.client.post("/auth/logout", headers=self._auth(token))
        self.assertEqual(logout.status_code, 200, logout.text)
        self.assertTrue(logout.json()["success"])
        self.assertEqual(self.client.get("/auth/me", headers=self._auth(token)).status_code, 401)
        self.assertEqual(self.client.post("/auth/logout", headers=self._auth(token)).status_code, 401)
        # The second login token remains valid until it is separately revoked.
        self.assertEqual(self.client.get("/auth/me", headers=self._auth(new_token)).status_code, 200)

    def test_sessions_require_bearer_and_derive_identity_from_account(self) -> None:
        host, host_token = self._register("Host")
        guest, guest_token = self._register("Guest")
        spoofed = "client-supplied-player-" + uuid.uuid4().hex

        anonymous_create = self.client.post(
            "/online/session/create",
            json={"sessionName": "Anonymous", "playerId": spoofed, "maxPlayers": 4},
        )
        self.assertEqual(anonymous_create.status_code, 401)
        self.assertEqual(
            self.client.post(
                "/online/session/create", json={"sessionName": "Bad token", "playerId": spoofed},
                headers=self._auth("not-a-real-token"),
            ).status_code,
            401,
        )

        created = self.client.post(
            "/online/session/create",
            headers=self._auth(host_token),
            json={
                "sessionName": "SP-1234",
                "playerId": spoofed,
                "maxPlayers": 4,
            },
        )
        self.assertEqual(created.status_code, 200, created.text)
        session = created.json()
        session_id = session["sessionId"]
        self.assertEqual(session["players"], [host["id"]])
        self.assertEqual(session["host"], host["id"])
        self.assertNotIn(spoofed, session["players"])
        self.assertFalse(session["hasPassword"])

        anonymous_join = self.client.post(
            "/online/session/join",
            json={"sessionId": session_id, "playerId": spoofed},
        )
        self.assertEqual(anonymous_join.status_code, 401)

        joined = self.client.post(
            "/online/session/join",
            headers=self._auth(guest_token),
            json={"sessionId": session_id, "playerId": spoofed},
        )
        self.assertEqual(joined.status_code, 200, joined.text)
        joined_session = joined.json()["session"]
        self.assertEqual(set(joined_session["players"]), {host["id"], guest["id"]})
        self.assertNotIn(spoofed, joined_session["players"])

        listed = self.client.get("/online/sessions")
        self.assertEqual(listed.status_code, 200)
        matches = [s for s in listed.json()["sessions"] if s["sessionId"] == session_id]
        self.assertEqual(len(matches), 1)
        self.assertEqual(set(matches[0]["players"]), {host["id"], guest["id"]})

        # Same-account join is idempotent and cannot add a second copy.
        again = self.client.post(
            "/online/session/join",
            headers=self._auth(guest_token),
            json={"sessionId": session_id},
        )
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["session"]["players"].count(guest["id"]), 1)

    def test_password_protected_session(self) -> None:
        _, host_token = self._register("Locked")
        _, guest_token = self._register("LockedGuest")
        created = self.client.post(
            "/online/session/create",
            headers=self._auth(host_token),
            json={"sessionName": "Protected", "password": "lobby-password", "maxPlayers": 2},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["hasPassword"])
        self.assertNotIn("lobby-password", created.text)
        session_id = created.json()["sessionId"]

        wrong = self.client.post(
            "/online/session/join",
            headers=self._auth(guest_token),
            json={"sessionId": session_id, "password": "wrong password"},
        )
        self.assertEqual(wrong.status_code, 403)
        right = self.client.post(
            "/online/session/join",
            headers=self._auth(guest_token),
            json={"sessionId": session_id, "password": "lobby-password"},
        )
        self.assertEqual(right.status_code, 200, right.text)

    def test_websocket_requires_token_and_kick_targets_account_identity(self) -> None:
        target, target_token = self._register("Target")
        _other, other_token = self._register("Other")
        spoofed = "spoofed-" + uuid.uuid4().hex

        for path in ("/ws", "/ws/kick", f"/ws?playerId={target['id']}", "/ws?token=invalid-token"):
            with self.subTest(path=path):
                with self.assertRaises(Exception):
                    with self.client.websocket_connect(path):
                        pass

        with self.client.websocket_connect(f"/ws?token={target_token}") as websocket:
            websocket.send_text("ping")
            self.assertEqual(websocket.receive_json(), {"type": "pong"})
            # Legacy client-supplied identity messages must not change the bound account.
            websocket.send_text(f"PLAYER_ID:{spoofed}")

            kicked = self.client.post(
                "/admin/kick",
                headers={"X-Admin-Key": ADMIN_KEY},
                json={"playerId": target["id"], "reason": "api contract test"},
            )
            self.assertEqual(kicked.status_code, 200, kicked.text)
            event = websocket.receive_json()
            self.assertEqual(event["type"], "kick")
            self.assertEqual(event["action"], "kick")
            self.assertEqual(event["playerId"], target["id"])
            self.assertNotEqual(event["playerId"], spoofed)

        # Another authenticated account does not receive events for the target.
        with self.client.websocket_connect(
            "/ws/kick", headers=self._auth(other_token)
        ) as other_socket:
            other_socket.send_text("ping")
            self.assertEqual(other_socket.receive_json(), {"type": "pong"})

    def test_moderation_ban_blocks_sessions_and_unban_restores(self) -> None:
        target, token = self._register("Ban")
        banned = self.client.post(
            "/admin/ban",
            headers={"X-Admin-Key": ADMIN_KEY},
            json={"playerId": target["id"], "reason": "api contract ban"},
        )
        self.assertEqual(banned.status_code, 200, banned.text)
        blocked = self.client.post(
            "/online/session/create",
            headers=self._auth(token),
            json={"sessionName": "Should fail", "maxPlayers": 2},
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["detail"], "Banned user")

        reports = self.client.get("/admin/reports", headers={"X-Admin-Key": ADMIN_KEY})
        self.assertEqual(reports.status_code, 200)
        self.assertTrue(any(row["playerId"] == target["id"] for row in reports.json()["banned"]))

        unban = self.client.delete(
            f"/admin/unban/{target['id']}", headers={"X-Admin-Key": ADMIN_KEY}
        )
        self.assertEqual(unban.status_code, 200, unban.text)
        self.assertTrue(unban.json()["removed"])
        restored = self.client.post(
            "/online/session/create",
            headers=self._auth(token),
            json={"sessionName": "Allowed again", "maxPlayers": 2},
        )
        self.assertEqual(restored.status_code, 200, restored.text)

    def test_statistics_and_announcements(self) -> None:
        suffix = uuid.uuid4().hex[:12]
        updated = self.client.put(
            "/api/stats",
            headers={"X-Admin-Key": ADMIN_KEY},
            json={
                "playerId": suffix,
                "kills": 7,
                "deaths": 2,
                "playtime": 123,
                "level": 3,
                "xp": 45,
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        stats = self.client.get("/api/stats", params={"playerId": suffix})
        self.assertEqual(stats.status_code, 200, stats.text)
        self.assertEqual(stats.json()["kills"], 7)
        self.assertEqual(stats.json()["level"], 3)

        title = "CI announcement " + suffix
        created = self.client.post(
            "/announcements",
            headers={"X-Admin-Key": ADMIN_KEY},
            json={"title": title, "body": "Disposable test announcement", "isImportant": False},
        )
        self.assertEqual(created.status_code, 200, created.text)
        announcements = self.client.get("/announcements.json")
        self.assertEqual(announcements.status_code, 200)
        self.assertTrue(any(item["title"] == title for item in announcements.json()))


class LegacyAccountBoundAPITests(AccountBoundAPIContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import config
        import legacy_main
        from fastapi.testclient import TestClient

        cls._temp = tempfile.TemporaryDirectory()
        root = Path(cls._temp.name)
        cls._previous = {
            "DATA_DIR": config.DATA_DIR,
            "BANS_FILE": config.BANS_FILE,
            "SESSIONS_FILE": config.SESSIONS_FILE,
            "ANNOUNCEMENTS_FILE": config.ANNOUNCEMENTS_FILE,
            "PLAYER_STATS_FILE": config.PLAYER_STATS_FILE,
            "ADMIN_API_KEY": config.ADMIN_API_KEY,
            "AUTH_DB_PATH": legacy_main.AUTH_DB_PATH,
        }
        config.DATA_DIR = root
        config.BANS_FILE = root / "bans.json"
        config.SESSIONS_FILE = root / "sessions.json"
        config.ANNOUNCEMENTS_FILE = root / "announcements.json"
        config.PLAYER_STATS_FILE = root / "player_stats.json"
        config.ADMIN_API_KEY = ADMIN_KEY
        legacy_main.AUTH_DB_PATH = root / "accounts.sqlite3"
        cls._context = TestClient(legacy_main.app)
        cls.client = cls._context.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._context.__exit__(None, None, None)
        import config
        import legacy_main

        for key, value in cls._previous.items():
            if key == "AUTH_DB_PATH":
                legacy_main.AUTH_DB_PATH = value
            else:
                setattr(config, key, value)
        cls._temp.cleanup()


@unittest.skipUnless(os.getenv("DATABASE_URL"), "DATABASE_URL is not configured for PostgreSQL API tests")
class PostgresAccountBoundAPITests(AccountBoundAPIContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import postgres_main
        from fastapi.testclient import TestClient

        cls._context = TestClient(postgres_main.app)
        cls.client = cls._context.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._context.__exit__(None, None, None)


if __name__ == "__main__":
    unittest.main()
