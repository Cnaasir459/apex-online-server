"""PostgreSQL-backed account authentication for APEX-OS."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from typing import Any

import psycopg

from storage import connect

PBKDF2_ITERATIONS = 310_000
TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
EMAIL_RE = re.compile(r"^[^\s@]{1,64}_[^\s@]{1,255}\.[^\s@]{2,}$".replace("_", "@", 1))

def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)

def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "username": row["username"], "email": row["email"], "createdAt": row["created_at"]}

def create_user(username: str, email: str, password: str):
    username, email = username.strip(), email.strip().lower()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("Username must be 3-24 characters using letters, numbers, or underscores.")
    if not EMAIL_RE.fullmatch(email):
        raise ValueError("Enter a valid email address.")
    if not 10 <= len(password) <= 128:
        raise ValueError("Password must be between 10 and 128 characters.")
    salt = secrets.token_bytes(16)
    digest = _hash(password, salt)
    user_id, now = secrets.token_urlsafe(18), int(time.time())
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        with connect() as conn:
            conn.execute(
                """INSERT INTO users(id,username,username_norm,email,email_norm,password_salt,password_hash,created_at)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (user_id, username, username.casefold(), email, email, salt, digest, now),
            )
            conn.execute(
                "INSERT INTO auth_tokens(token_hash,user_id,expires_at,created_at) VALUES(%s,%s,%s,%s)",
                (token_hash, user_id, now + TOKEN_TTL_SECONDS, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id=%s", (user_id,)).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        if "username_norm" in str(exc):
            raise ValueError("That username is already registered.") from exc
        raise ValueError("That email address is already registered.") from exc
    return _public(row), token

def login(email: str, password: str):
    email = email.strip().lower()
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email_norm=%s", (email,)).fetchone()
        if row is None:
            _hash(password, b"\0" * 16)
            return None
        candidate = _hash(password, bytes(row["password_salt"]))
        if not hmac.compare_digest(candidate, bytes(row["password_hash"])):
            return None
        now, token = int(time.time()), secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO auth_tokens(token_hash,user_id,expires_at,created_at) VALUES(%s,%s,%s,%s)",
            (hashlib.sha256(token.encode("utf-8")).hexdigest(), row["id"], now + TOKEN_TTL_SECONDS, now),
        )
        return _public(row), token

def user_for_token(token: str):
    token_hash, now = hashlib.sha256(token.encode("utf-8")).hexdigest(), int(time.time())
    with connect() as conn:
        row = conn.execute(
            """SELECT u.* FROM auth_tokens t JOIN users u ON u.id=t.user_id
               WHERE t.token_hash=%s AND t.expires_at>%s""",
            (token_hash, now),
        ).fetchone()
    return _public(row) if row else None

def revoke_token(token: str):
    with connect() as conn:
        conn.execute("DELETE FROM auth_tokens WHERE token_hash=%s", (hashlib.sha256(token.encode("utf-8")).hexdigest(),))

def register_device(user_id: str, device_id: str, device_name: str):
    digest, now = hashlib.sha256(device_id.encode("utf-8")).hexdigest(), int(time.time())
    with connect() as conn:
        conn.execute(
            """INSERT INTO devices(user_id,device_hash,device_name,created_at,last_seen)
               VALUES(%s,%s,%s,%s,%s)
               ON CONFLICT(user_id,device_hash) DO UPDATE SET
               device_name=excluded.device_name,last_seen=excluded.last_seen""",
            (user_id, digest, device_name[:80], now, now),
        )
    return {"registered": True, "deviceName": device_name[:80], "lastSeen": now}
