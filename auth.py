"""Public APEX-OS account authentication backed by SQLite.

The database path is configurable with AUTH_DB_PATH. On Render, point this
at a persistent mounted disk before relying on accounts across redeploys.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager
from typing import Any

PBKDF2_ITERATIONS = 310_000
TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
EMAIL_RE = re.compile(r"^[^\s@]{1,64}@[^\s@]{1,255}\.[^\s@]{2,}$")


def database_path(default_dir: Path) -> Path:
    configured = os.getenv("AUTH_DB_PATH")
    return Path(configured).expanduser() if configured else default_dir / "accounts.sqlite3"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def _database(path: Path):
    conn = _connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize(path: Path) -> None:
    with _database(path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                username_norm TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL,
                email_norm TEXT NOT NULL UNIQUE,
                password_salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auth_tokens_user ON auth_tokens(user_id);
            CREATE TABLE IF NOT EXISTS devices (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                device_hash TEXT NOT NULL,
                device_name TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                PRIMARY KEY(user_id, device_hash)
            );
        """)


def _password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)


def _public_user(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "createdAt": row["created_at"],
    }


def create_user(path: Path, username: str, email: str, password: str) -> tuple[dict[str, Any], str]:
    username = username.strip()
    email = email.strip().lower()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("Username must be 3-24 characters using letters, numbers, or underscores.")
    if not EMAIL_RE.fullmatch(email):
        raise ValueError("Enter a valid email address.")
    if len(password) < 10 or len(password) > 128:
        raise ValueError("Password must be between 10 and 128 characters.")

    salt = secrets.token_bytes(16)
    digest = _password_hash(password, salt)
    user_id = secrets.token_urlsafe(18)
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    try:
        with _database(path) as conn:
            conn.execute(
                """INSERT INTO users
                   (id, username, username_norm, email, email_norm, password_salt, password_hash, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, username, username.casefold(), email, email, salt, digest, now),
            )
            conn.execute(
                "INSERT INTO auth_tokens(token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (token_hash, user_id, now + TOKEN_TTL_SECONDS, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    except sqlite3.IntegrityError as exc:
        message = str(exc).lower()
        if "username_norm" in message:
            raise ValueError("That username is already registered.") from exc
        raise ValueError("That email address is already registered.") from exc
    return _public_user(row), token


def login(path: Path, email: str, password: str) -> tuple[dict[str, Any], str] | None:
    email = email.strip().lower()
    with _database(path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email_norm = ?", (email,)).fetchone()
        if row is None:
            # Keep the failure path computationally similar to a real password check.
            _password_hash(password, b"\0" * 16)
            return None
        candidate = _password_hash(password, bytes(row["password_salt"]))
        if not hmac.compare_digest(candidate, bytes(row["password_hash"])):
            return None
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        conn.execute(
            "INSERT INTO auth_tokens(token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (token_hash, row["id"], now + TOKEN_TTL_SECONDS, now),
        )
        return _public_user(row), token


def user_for_token(path: Path, token: str) -> dict[str, Any] | None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = int(time.time())
    with _database(path) as conn:
        row = conn.execute(
            """SELECT u.* FROM auth_tokens t JOIN users u ON u.id=t.user_id
               WHERE t.token_hash=? AND t.expires_at>?""",
            (token_hash, now),
        ).fetchone()
    return _public_user(row) if row else None


def revoke_token(path: Path, token: str) -> None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _database(path) as conn:
        conn.execute("DELETE FROM auth_tokens WHERE token_hash=?", (token_hash,))


def register_device(path: Path, user_id: str, device_id: str, device_name: str) -> dict[str, Any]:
    # Only a one-way digest is persisted; the client-provided identifier is not.
    device_hash = hashlib.sha256(device_id.encode("utf-8")).hexdigest()
    now = int(time.time())
    with _database(path) as conn:
        conn.execute(
            """INSERT INTO devices(user_id, device_hash, device_name, created_at, last_seen)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id, device_hash) DO UPDATE SET
                 device_name=excluded.device_name, last_seen=excluded.last_seen""",
            (user_id, device_hash, device_name[:80], now, now),
        )
    return {"registered": True, "deviceName": device_name[:80], "lastSeen": now}
