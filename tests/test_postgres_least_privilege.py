"""Regression tests for least-privilege PostgreSQL startup migrations.

Run against the same PostgreSQL service as the other integration tests. The
admin URL in DATABASE_URL creates a disposable role and database that mirror a
Neon schema whose existing tables are owned by the database owner while the
Render runtime role has only schema, table, and sequence grants.
"""
from __future__ import annotations

import os
import unittest
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

if not os.getenv("DATABASE_URL"):
    raise unittest.SkipTest("DATABASE_URL is not configured for PostgreSQL integration tests")

import postgres_auth
import storage


class PostgreSQLLeastPrivilegeMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.admin_url = os.environ["DATABASE_URL"]
        suffix = uuid.uuid4().hex[:12]
        self.role = f"apex_app_{suffix}"
        self.database = f"apex_app_db_{suffix}"
        self.password = uuid.uuid4().hex + uuid.uuid4().hex
        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(self.role), sql.Literal(self.password)
                )
            )
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.database)))
        self.owner_url = make_conninfo(self.admin_url, dbname=self.database)
        self.app_url = make_conninfo(
            self.admin_url, dbname=self.database, user=self.role, password=self.password
        )

    def tearDown(self) -> None:
        os.environ["DATABASE_URL"] = self.admin_url
        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(self.database)
                )
            )
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(self.role)))

    def _provision_as_owner(self) -> None:
        """Create the schema as the owner and grant the runtime role least privilege."""
        os.environ["DATABASE_URL"] = self.owner_url
        storage.initialize()
        with psycopg.connect(self.owner_url, autocommit=True) as owner:
            role = sql.Identifier(self.role)
            owner.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(role))
            owner.execute(sql.SQL("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO {}").format(role))
            owner.execute(sql.SQL("GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO {}").format(role))
            owner.execute(
                sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO {}").format(role)
            )
            owner.execute(
                sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO {}").format(role)
            )

    def test_initialize_succeeds_for_restricted_role_with_owner_provisioned_schema(self) -> None:
        self._provision_as_owner()
        os.environ["DATABASE_URL"] = self.app_url

        # Previously failed at CREATE INDEX IF NOT EXISTS because the runtime
        # role does not own the existing tables, even though the indexes exist.
        storage.initialize()
        storage.initialize()

        suffix = uuid.uuid4().hex[:10]
        user, token = postgres_auth.create_user(
            "Least_" + suffix, f"least-{suffix}@example.com", "a-long-test-password"
        )
        self.assertEqual(postgres_auth.user_for_token(token)["id"], user["id"])
        device = postgres_auth.register_device(user["id"], "device-" + suffix, "Test device")
        self.assertTrue(device["registered"])
        postgres_auth.revoke_token(token)

        stats = {"playerId": suffix, "kills": 2, "deaths": 1, "playtime": 30, "level": 2, "xp": 5}
        storage.put_stats(stats)
        self.assertEqual(storage.get_stats(suffix)["kills"], 2)

        session = {
            "sessionId": str(uuid.uuid4()),
            "sessionName": "Least privilege lobby",
            "players": [suffix],
            "host": suffix,
            "createdAt": "2026-01-01T00:00:00+00:00",
            "password": None,
            "maxPlayers": 4,
        }
        storage.create_session(session)
        self.assertEqual(storage.get_session(session["sessionId"])["players"], [suffix])

        announcement = {
            "title": "Privilege test",
            "body": "Insert requires identity sequence access",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "isImportant": False,
        }
        storage.add_announcement(announcement)
        self.assertTrue(any(row["title"] == announcement["title"] for row in storage.get_announcements()))

        storage.add_moderation(suffix, "test ban", "ban")
        self.assertTrue(any(row["playerId"] == suffix for row in storage.get_moderation()["banned"]))
        self.assertEqual(storage.unban_player(suffix), 1)

    def test_missing_index_reports_actionable_ownership_error(self) -> None:
        self._provision_as_owner()
        with psycopg.connect(self.owner_url, autocommit=True) as owner:
            owner.execute("DROP INDEX idx_auth_tokens_user")
        os.environ["DATABASE_URL"] = self.app_url

        with self.assertRaises(RuntimeError) as caught:
            storage.initialize()
        self.assertIn("idx_auth_tokens_user", str(caught.exception))
        self.assertIn("auth_tokens", str(caught.exception))
        self.assertIn("does not own that table", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, psycopg.errors.InsufficientPrivilege)


if __name__ == "__main__":
    unittest.main()
