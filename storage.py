"""PostgreSQL persistence layer for APEX-OS Online.

All database operations use short-lived connections. DATABASE_URL must point to
the Neon development branch during migration testing.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def database_url() -> str:
    value = os.getenv("DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("DATABASE_URL is required; configure the Neon PostgreSQL connection string.")
    return value


def connect():
    return psycopg.connect(database_url(), row_factory=dict_row, connect_timeout=10)


def initialize() -> None:
    migration = Path(__file__).parent / "schema/migrations/001_initial_postgres.sql"
    sql = migration.read_text(encoding="utf-8")
    with connect() as conn:
        for statement in sql.split(";"):
            if statement.strip():
                conn.execute(statement)


def get_stats(player_id: str) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT player_id,kills,deaths,playtime,level,xp FROM player_stats WHERE player_id=%s", (player_id,)).fetchone()
    return {"playerId": player_id, "kills": 0, "deaths": 0, "playtime": 0, "level": 1, "xp": 0} if row is None else {
        "playerId": row["player_id"], "kills": row["kills"], "deaths": row["deaths"],
        "playtime": row["playtime"], "level": row["level"], "xp": row["xp"]
    }


def put_stats(record: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        conn.execute(
            """INSERT INTO player_stats(player_id,kills,deaths,playtime,level,xp)
               VALUES(%s,%s,%s,%s,%s,%s)
               ON CONFLICT(player_id) DO UPDATE SET kills=excluded.kills,deaths=excluded.deaths,
               playtime=excluded.playtime,level=excluded.level,xp=excluded.xp,updated_at=NOW()""",
            (record["playerId"], record["kills"], record["deaths"], record["playtime"], record["level"], record["xp"])
        )
    return record


def get_announcements() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT title,body,published_at,is_important FROM announcements ORDER BY id DESC").fetchall()
    return [{"title": r["title"], "body": r["body"], "timestamp": r["published_at"], "isImportant": r["is_important"]} for r in rows]


def add_announcement(record: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        conn.execute("INSERT INTO announcements(title,body,published_at,is_important) VALUES(%s,%s,%s,%s)",
                     (record["title"], record["body"], record["timestamp"], record["isImportant"]))
    return record


def is_banned(player_id: str) -> bool:
    with connect() as conn:
        row = conn.execute("SELECT 1 FROM moderation_records WHERE player_id=%s AND action='ban' AND active=TRUE LIMIT 1", (player_id,)).fetchone()
    return row is not None


def create_session(record: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        conn.execute(
            """INSERT INTO game_sessions(session_id,session_name,players,host,created_at,password_hash,max_players)
               VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (UUID(record["sessionId"]), record["sessionName"], Jsonb(record["players"]), record["host"],
             record["createdAt"], record["password"], record["maxPlayers"])
        )
    return record


def list_sessions() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM game_sessions ORDER BY created_at").fetchall()
    return [{"sessionId": str(r["session_id"]), "sessionName": r["session_name"], "players": r["players"],
             "host": r["host"], "createdAt": r["created_at"], "password": r["password_hash"],
             "maxPlayers": r["max_players"]} for r in rows]


def update_session(record: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute("UPDATE game_sessions SET players=%s,password_hash=%s WHERE session_id=%s",
                     (Jsonb(record["players"]), record.get("password"), UUID(record["sessionId"])))


def get_session(session_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM game_sessions WHERE session_id=%s", (UUID(session_id),)).fetchone()
    if row is None:
        return None
    return {"sessionId": str(row["session_id"]), "sessionName": row["session_name"], "players": row["players"],
            "host": row["host"], "createdAt": row["created_at"], "password": row["password_hash"],
            "maxPlayers": row["max_players"]}


def add_moderation(player_id: str, reason: str, action: str) -> dict[str, Any]:
    from datetime import datetime, timezone
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        conn.execute("INSERT INTO moderation_records(player_id,action,reason,created_at,admin,active) VALUES(%s,%s,%s,%s,'admin-api',TRUE)",
                     (player_id, action, reason, timestamp))
        if action == "ban":
            conn.execute("UPDATE game_sessions SET players=players-%s WHERE players ? %s", (player_id, player_id))
    return {"playerId": player_id, "reason": reason, "timestamp": timestamp, "admin": "admin-api"}


def unban_player(player_id: str) -> int:
    with connect() as conn:
        cur = conn.execute("UPDATE moderation_records SET active=FALSE WHERE player_id=%s AND action='ban' AND active=TRUE", (player_id,))
        return cur.rowcount


def get_moderation() -> dict[str, list[dict[str, Any]]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT player_id,action,reason,created_at,admin,active
               FROM moderation_records
               WHERE action='kick' OR (action='ban' AND active=TRUE)
               ORDER BY id DESC"""
        ).fetchall()
    result = {"banned": [], "kicked": []}
    for r in rows:
        result["banned" if r["action"] == "ban" else "kicked"].append(
            {"playerId": r["player_id"], "reason": r["reason"], "timestamp": r["created_at"], "admin": r["admin"]}
        )
    return result


def remove_player_from_sessions(player_id: str) -> int:
    with connect() as conn:
        rows = conn.execute("SELECT session_id,players FROM game_sessions WHERE players ? %s", (player_id,)).fetchall()
        for row in rows:
            players = [p for p in row["players"] if p != player_id]
            conn.execute("UPDATE game_sessions SET players=%s WHERE session_id=%s", (Jsonb(players), row["session_id"]))
    return len(rows)
