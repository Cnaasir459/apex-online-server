"""APEX-OS Online Server - complete FastAPI implementation.

Endpoints:
- GET  /                                 (service status)
- GET  /online                           (online service status)
- GET  /health
- GET  /api/stats
- PUT  /api/stats                         (admin)
- GET  /announcements.json
- POST /announcements                     (admin)
- GET  /game-files.json
- POST /online/session/create
- POST /online/session/join
- GET  /online/sessions
- GET  /admin                             (static admin panel)
- POST /admin/kick                        (admin)
- POST /admin/ban                         (admin)
- DELETE /admin/unban/{player_id}         (admin)
- GET  /admin/reports                     (admin)
- WS   /ws and /ws/kick                   (real-time kick notifications)
"""

from __future__ import annotations

import asyncio
import copy
import hmac
import hashlib
import secrets
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiofiles
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import config
import auth as account_auth

BASE_DIR = Path(__file__).resolve().parent
ADMIN_DIR = BASE_DIR / "admin"
APP_VERSION = "1.0.0"


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def default_bans() -> dict[str, list[dict[str, Any]]]:
    return {"banned": [], "kicked": []}


def default_sessions() -> list[dict[str, Any]]:
    return []


def default_announcements() -> list[dict[str, Any]]:
    return [
        {
            "title": "Welcome to GTA V RP",
            "body": "Play online with everyone on APEX-OS!",
            "timestamp": utc_now(),
            "isImportant": True,
        }
    ]


def default_player_stats(player_id: str) -> dict[str, Any]:
    return {
        "playerId": player_id,
        "kills": 0,
        "deaths": 0,
        "playtime": 0,
        "level": 1,
        "xp": 0,
    }


def configure_logging() -> logging.Logger:
    """Configure console logging and, if possible, file logging.

    DATA_DIR is created before the FileHandler is opened so the server does not
    crash on startup when the directory does not exist yet (for example on a
    fresh Render deployment).
    """
    app_logger = logging.getLogger("apex_online_server")
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False

    if app_logger.handlers:
        return app_logger

    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    app_logger.addHandler(stream_handler)

    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(config.DATA_DIR / "server.log", encoding="utf-8")
        file_handler.setFormatter(formatter)
        app_logger.addHandler(file_handler)
    except OSError as exc:
        # Console logging still works if the filesystem is read-only.
        app_logger.warning("File logging disabled (%s): %s", config.DATA_DIR, exc)

    return app_logger


logger = configure_logging()

# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------


class RequestModel(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class RegisterRequest(RequestModel):
    username: str = Field(min_length=3, max_length=24)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=10, max_length=128)


class LoginRequest(RequestModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class DeviceRegisterRequest(RequestModel):
    deviceId: str = Field(min_length=16, max_length=256)
    deviceName: str = Field(default="iOS device", min_length=1, max_length=80)


class PlayerStats(RequestModel):
    playerId: str = Field(min_length=1, max_length=128)
    kills: int = Field(default=0, ge=0)
    deaths: int = Field(default=0, ge=0)
    playtime: int = Field(default=0, ge=0)
    level: int = Field(default=1, ge=1)
    xp: int = Field(default=0, ge=0)


class Announcement(RequestModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=2000)
    timestamp: str = Field(default_factory=utc_now)
    isImportant: bool = False


class SessionCreate(RequestModel):
    sessionName: str = Field(min_length=1, max_length=100)
    # Accepted for legacy clients but ignored: identity comes from the Bearer token.
    playerId: Optional[str] = Field(default=None, max_length=128)
    password: Optional[str] = Field(default=None, max_length=128)
    maxPlayers: int = Field(default=16, ge=1, le=64)


class SessionJoin(RequestModel):
    sessionId: str = Field(min_length=1, max_length=128)
    # Accepted for legacy clients but ignored: identity comes from the Bearer token.
    playerId: Optional[str] = Field(default=None, max_length=128)
    password: Optional[str] = Field(default=None, max_length=128)


class KickRequest(RequestModel):
    playerId: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="Admin request", min_length=1, max_length=500)


class BanRequest(RequestModel):
    playerId: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="Admin request", min_length=1, max_length=500)


# ---------------------------------------------------------------------------
# Shared state
# ---------------------------------------------------------------------------

# WebSocket -> registered playerId (or None until the client registers).
websocket_players: dict[WebSocket, Optional[str]] = {}

# Serializes read-modify-write operations across all JSON data files.
file_lock = asyncio.Lock()
AUTH_DB_PATH = account_auth.database_path(config.DATA_DIR)

# ---------------------------------------------------------------------------
# File initialization and locked JSON helpers
# ---------------------------------------------------------------------------


def _write_json_sync(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    temp_path.replace(path)


def init_data_dir() -> None:
    """Create DATA_DIR and initialize or repair the JSON data files."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    files: list[tuple[Path, Any]] = [
        (config.BANS_FILE, default_bans()),
        (config.PLAYER_STATS_FILE, {}),
        (config.ANNOUNCEMENTS_FILE, default_announcements()),
        (config.SESSIONS_FILE, default_sessions()),
    ]

    for path, default in files:
        existing: Any = None
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = None

        if not isinstance(existing, type(default)):
            _write_json_sync(path, default)
            logger.info("Initialized %s", path.name)
            continue

        if path == config.BANS_FILE:
            # Repair a partial bans object without discarding existing entries.
            changed = False
            for key in ("banned", "kicked"):
                if not isinstance(existing.get(key), list):
                    existing[key] = []
                    changed = True
            if changed:
                _write_json_sync(path, existing)
                logger.info("Repaired %s", path.name)


async def _read_json_unlocked(path: Path, default: Any) -> Any:
    try:
        async with aiofiles.open(path, "r", encoding="utf-8") as handle:
            content = await handle.read()
    except FileNotFoundError:
        return copy.deepcopy(default)

    if not content.strip():
        return copy.deepcopy(default)

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        logger.error("Invalid JSON in %s; using an empty default in memory", path)
        return copy.deepcopy(default)


async def _write_json_unlocked(path: Path, data: Any) -> None:
    """Atomically write JSON. Caller must hold file_lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.tmp")
    async with aiofiles.open(temp_path, "w", encoding="utf-8") as handle:
        await handle.write(json.dumps(data, indent=2, ensure_ascii=False))
    temp_path.replace(path)


async def read_json_file(path: Path, default: Any) -> Any:
    async with file_lock:
        return await _read_json_unlocked(path, default)


async def write_json_file(path: Path, data: Any) -> None:
    async with file_lock:
        await _write_json_unlocked(path, data)


# ---------------------------------------------------------------------------
# Auth and data helpers
# ---------------------------------------------------------------------------


def check_admin_key(provided_key: Optional[str]) -> bool:
    """Constant-time comparison of the X-Admin-Key header and configured key."""
    if not provided_key:
        return False
    return hmac.compare_digest(
        provided_key.encode("utf-8"),
        config.ADMIN_API_KEY.encode("utf-8"),
    )


def require_admin(x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key")) -> None:
    if not check_admin_key(x_admin_key):
        raise HTTPException(status_code=403, detail="Admin access required")


def normalize_bans(data: Any) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(data, dict):
        return default_bans()
    banned = data.get("banned")
    kicked = data.get("kicked")
    return {
        "banned": banned if isinstance(banned, list) else [],
        "kicked": kicked if isinstance(kicked, list) else [],
    }


def normalize_sessions(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        return []
    return [session for session in data if isinstance(session, dict)]

def hash_session_password(password: str) -> str:
    """Hash a lobby password with PBKDF2-HMAC-SHA256 and a random salt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def verify_session_password(password: Optional[str], stored: Optional[str]) -> bool:
    """Verify current hashes and safely accept legacy plaintext records during migration."""
    if stored is None:
        return password is None
    if not password:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, salt_hex, digest_hex = stored.split("$", 2)
            salt = bytes.fromhex(salt_hex)
            expected = bytes.fromhex(digest_hex)
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
            return hmac.compare_digest(actual, expected)
        except (ValueError, TypeError):
            return False
    return hmac.compare_digest(password.encode("utf-8"), str(stored).encode("utf-8"))


def public_session(session: dict[str, Any]) -> dict[str, Any]:
    """Return lobby metadata without exposing a stored password or password hash."""
    result = copy.deepcopy(session)
    stored_password = result.pop("password", None)
    result["hasPassword"] = stored_password is not None
    return result


def is_player_banned(bans: Any, player_id: str) -> bool:
    for entry in normalize_bans(bans)["banned"]:
        if isinstance(entry, dict) and entry.get("playerId") == player_id:
            return True
    return False


def remove_player_from_sessions(sessions: list[dict[str, Any]], player_id: str) -> int:
    """Remove player_id from every session. Returns sessions modified."""
    modified = 0
    for session in sessions:
        players = session.get("players")
        if isinstance(players, list) and player_id in players:
            session["players"] = [player for player in players if player != player_id]
            modified += 1
    return modified


async def broadcast_kick(player_id: str, reason: str, action: str = "kick") -> int:
    """Send a kick/disconnect event to every socket registered for player_id."""
    payload = {
        "type": "kick",
        "action": action,
        "playerId": player_id,
        "reason": reason,
        "timestamp": utc_now(),
    }

    notified = 0
    for websocket, registered_player in list(websocket_players.items()):
        if registered_player != player_id:
            continue
        try:
            await websocket.send_json(payload)
            notified += 1
        except Exception:
            websocket_players.pop(websocket, None)

    if notified:
        logger.info("Notified %d WebSocket connection(s) for player %s", notified, player_id)
    return notified


async def apply_moderation_action(
    player_id: str,
    reason: str,
    category: str,
    action: str,
) -> tuple[dict[str, Any], int]:
    """Record a kick/ban and remove the player from all active sessions."""
    async with file_lock:
        bans = normalize_bans(await _read_json_unlocked(config.BANS_FILE, default_bans()))
        sessions = normalize_sessions(await _read_json_unlocked(config.SESSIONS_FILE, default_sessions()))

        entry = {
            "playerId": player_id,
            "reason": reason,
            "timestamp": utc_now(),
            "admin": "admin-api",
        }
        bans[category].append(entry)
        removed_from = remove_player_from_sessions(sessions, player_id)

        await _write_json_unlocked(config.BANS_FILE, bans)
        await _write_json_unlocked(config.SESSIONS_FILE, sessions)

    await broadcast_kick(player_id, reason, action=action)
    return entry, removed_from


# ---------------------------------------------------------------------------
# Application lifecycle
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting APEX-OS Online Server v%s...", APP_VERSION)
    init_data_dir()
    logger.info("Data directory ready at %s", config.DATA_DIR)
    await asyncio.to_thread(account_auth.initialize, AUTH_DB_PATH)
    logger.info("Account database initialized at %s", AUTH_DB_PATH)
    yield
    logger.info("Server shutting down...")


app = FastAPI(title="APEX-OS Online Server", version=APP_VERSION, lifespan=lifespan)

# Allow the website preview and local development to read public GET endpoints.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8080",
        "https://id-preview--48d7fbc3-1101-44ec-ac1e-d11d1c881947.lovable.app",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


# ---------------------------------------------------------------------------
# Public account authentication endpoints
# ---------------------------------------------------------------------------


def _bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Authentication required")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="A valid Bearer token is required")
    return token.strip()


async def require_account(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    token = _bearer_token(authorization)
    user = await asyncio.to_thread(account_auth.user_for_token, AUTH_DB_PATH, token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired access token")
    return user


@app.post("/auth/register", status_code=201)
async def register_account(request: RegisterRequest) -> dict[str, Any]:
    try:
        user, token = await asyncio.to_thread(
            account_auth.create_user, AUTH_DB_PATH, request.username, request.email, request.password
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "success": True,
        "user": user,
        "accessToken": token,
        "tokenType": "Bearer",
        "expiresIn": account_auth.TOKEN_TTL_SECONDS,
    }


@app.post("/auth/login")
async def login_account(request: LoginRequest) -> dict[str, Any]:
    result = await asyncio.to_thread(
        account_auth.login, AUTH_DB_PATH, request.email, request.password
    )
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    user, token = result
    return {
        "success": True,
        "user": user,
        "accessToken": token,
        "tokenType": "Bearer",
        "expiresIn": account_auth.TOKEN_TTL_SECONDS,
    }


@app.get("/auth/me")
async def get_current_account(user: dict[str, Any] = Depends(require_account)) -> dict[str, Any]:
    return {"authenticated": True, "user": user}


@app.post("/auth/logout")
async def logout_account(
    authorization: Optional[str] = Header(default=None),
    _: dict[str, Any] = Depends(require_account),
) -> dict[str, bool]:
    token = _bearer_token(authorization)
    await asyncio.to_thread(account_auth.revoke_token, AUTH_DB_PATH, token)
    return {"success": True}


@app.post("/auth/device")
async def register_account_device(
    request: DeviceRegisterRequest,
    user: dict[str, Any] = Depends(require_account),
) -> dict[str, Any]:
    result = await asyncio.to_thread(
        account_auth.register_device,
        AUTH_DB_PATH,
        user["id"],
        request.deviceId,
        request.deviceName,
    )
    return {"success": True, "device": result}


# ---------------------------------------------------------------------------
# Public API endpoints
# ---------------------------------------------------------------------------


@app.get("/")
async def root() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "apex-online-server",
        "message": "APEX-OS Online Server is running",
        "version": APP_VERSION,
        "time": utc_now(),
    }


@app.get("/online")
async def online() -> dict[str, Any]:
    return {
        "status": "ok",
        "online": True,
        "service": "apex-online-server",
        "message": "APEX-OS Online is available",
        "version": APP_VERSION,
        "time": utc_now(),
    }


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "apex-online-server",
        "version": APP_VERSION,
        "time": utc_now(),
    }


@app.get("/api/stats")
async def get_player_stats(playerId: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    all_stats = await read_json_file(config.PLAYER_STATS_FILE, {})

    result = default_player_stats(playerId)
    if isinstance(all_stats, dict):
        stored = all_stats.get(playerId)
        if isinstance(stored, dict):
            result.update(stored)
            result["playerId"] = playerId
    return result


@app.put("/api/stats")
async def update_player_stats(
    stats: PlayerStats,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    async with file_lock:
        all_stats = await _read_json_unlocked(config.PLAYER_STATS_FILE, {})
        if not isinstance(all_stats, dict):
            all_stats = {}
        record = stats.model_dump()
        all_stats[stats.playerId] = record
        await _write_json_unlocked(config.PLAYER_STATS_FILE, all_stats)

    logger.info("Updated stats for player %s", stats.playerId)
    return {"success": True, "stats": record}


@app.get("/announcements.json")
async def get_announcements() -> list[dict[str, Any]]:
    announcements = await read_json_file(config.ANNOUNCEMENTS_FILE, [])
    return announcements if isinstance(announcements, list) else []


@app.post("/announcements")
async def create_announcement(
    announcement: Announcement,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    record = announcement.model_dump()

    async with file_lock:
        announcements = await _read_json_unlocked(config.ANNOUNCEMENTS_FILE, [])
        if not isinstance(announcements, list):
            announcements = []
        announcements.insert(0, record)
        await _write_json_unlocked(config.ANNOUNCEMENTS_FILE, announcements)

    logger.info("New announcement: %s", announcement.title)
    return {"success": True, "announcement": record}


@app.get("/game-files.json")
async def get_game_files() -> dict[str, Any]:
    # Do not advertise placeholder URLs or fabricated hashes as downloadable game files.
    return {"files": [], "available": False, "message": "No verified game files are configured.", "lastUpdated": utc_now()}


@app.post("/session/create")
@app.post("/online/session/create")
async def create_session(
    session: SessionCreate,
    user: dict[str, Any] = Depends(require_account),
) -> dict[str, Any]:
    player_id = user["id"]
    async with file_lock:
        bans = await _read_json_unlocked(config.BANS_FILE, default_bans())
        if is_player_banned(bans, player_id):
            logger.warning("Blocked session creation for banned player %s", player_id)
            raise HTTPException(status_code=403, detail="Banned user")

        sessions = normalize_sessions(await _read_json_unlocked(config.SESSIONS_FILE, default_sessions()))
        session_data = {
            "sessionId": str(uuid.uuid4()),
            "sessionName": session.sessionName,
            "players": [player_id],
            "host": player_id,
            "createdAt": utc_now(),
            "password": hash_session_password(session.password) if session.password else None,
            "maxPlayers": session.maxPlayers,
        }
        sessions.append(session_data)
        await _write_json_unlocked(config.SESSIONS_FILE, sessions)

    logger.info("Session created: %s by %s", session_data["sessionId"], player_id)
    return public_session(session_data)


@app.post("/session/join")
@app.post("/online/session/join")
async def join_session(
    join: SessionJoin,
    user: dict[str, Any] = Depends(require_account),
) -> dict[str, Any]:
    player_id = user["id"]
    async with file_lock:
        bans = await _read_json_unlocked(config.BANS_FILE, default_bans())
        if is_player_banned(bans, player_id):
            logger.warning("Blocked session join for banned player %s", player_id)
            raise HTTPException(status_code=403, detail="Banned user")

        sessions = normalize_sessions(await _read_json_unlocked(config.SESSIONS_FILE, default_sessions()))
        target_session = next(
            (session for session in sessions if session.get("sessionId") == join.sessionId),
            None,
        )
        if target_session is None:
            raise HTTPException(status_code=404, detail="Session not found")

        stored_password = target_session.get("password")
        if not verify_session_password(join.password, stored_password):
            raise HTTPException(status_code=403, detail="Incorrect session password")
        # Upgrade legacy plaintext lobby passwords after a successful join.
        if stored_password is not None and not str(stored_password).startswith("pbkdf2_sha256$"):
            target_session["password"] = hash_session_password(str(stored_password))

        players = target_session.get("players")
        if not isinstance(players, list):
            players = []
            target_session["players"] = players

        if player_id not in players:
            max_players = target_session.get("maxPlayers", 16)
            if not isinstance(max_players, int) or isinstance(max_players, bool):
                max_players = 16
            if len(players) >= max_players:
                raise HTTPException(status_code=400, detail="Session full")

            players.append(player_id)
            await _write_json_unlocked(config.SESSIONS_FILE, sessions)

        response_session = public_session(target_session)
        await _write_json_unlocked(config.SESSIONS_FILE, sessions)

    logger.info("Player %s joined session %s", player_id, join.sessionId)
    return {"success": True, "session": response_session}


@app.get("/sessions")
@app.get("/online/sessions")
async def list_sessions() -> dict[str, Any]:
    async with file_lock:
        sessions = normalize_sessions(await _read_json_unlocked(config.SESSIONS_FILE, default_sessions()))
        migrated = False
        for session in sessions:
            stored_password = session.get("password")
            if stored_password is not None and not str(stored_password).startswith("pbkdf2_sha256$"):
                session["password"] = hash_session_password(str(stored_password))
                migrated = True
        if migrated:
            await _write_json_unlocked(config.SESSIONS_FILE, sessions)
    return {"sessions": [public_session(session) for session in sessions]}


# ---------------------------------------------------------------------------
# Admin API endpoints (all require X-Admin-Key)
# ---------------------------------------------------------------------------


@app.post("/admin/kick")
async def kick_player(
    kick: KickRequest,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    entry, removed_from = await apply_moderation_action(
        player_id=kick.playerId,
        reason=kick.reason,
        category="kicked",
        action="kick",
    )
    logger.warning("Player %s kicked: %s", kick.playerId, kick.reason)
    return {
        "success": True,
        "message": f"Player {kick.playerId} kicked: {kick.reason}",
        "kicked": entry,
        "removedFromSessions": removed_from,
    }


@app.post("/admin/ban")
async def ban_player(
    ban: BanRequest,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    entry, removed_from = await apply_moderation_action(
        player_id=ban.playerId,
        reason=ban.reason,
        category="banned",
        action="ban",
    )
    logger.warning("Player %s BANNED: %s", ban.playerId, ban.reason)
    return {
        "success": True,
        "message": f"Player {ban.playerId} banned: {ban.reason}",
        "ban": entry,
        "removedFromSessions": removed_from,
    }


@app.delete("/admin/unban/{player_id}")
async def unban_player(
    player_id: str,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    async with file_lock:
        bans = normalize_bans(await _read_json_unlocked(config.BANS_FILE, default_bans()))
        before = len(bans["banned"])
        bans["banned"] = [
            entry
            for entry in bans["banned"]
            if not (isinstance(entry, dict) and entry.get("playerId") == player_id)
        ]
        removed = before - len(bans["banned"])
        await _write_json_unlocked(config.BANS_FILE, bans)

    if removed:
        message = f"Ban removed from {player_id}"
    else:
        message = f"No active ban found for {player_id}"
    logger.info("%s (removed=%d)", message, removed)
    return {"success": True, "message": message, "removed": removed}


@app.get("/admin/reports")
async def get_reports(_: None = Depends(require_admin)) -> dict[str, Any]:
    bans = await read_json_file(config.BANS_FILE, default_bans())
    return normalize_bans(bans)


# ---------------------------------------------------------------------------
# WebSocket endpoint for real-time kick/ban notifications
# ---------------------------------------------------------------------------


async def _websocket_account(websocket: WebSocket, token: Optional[str]) -> Optional[dict[str, Any]]:
    authorization = websocket.headers.get("authorization")
    if not authorization and token:
        authorization = f"Bearer {token}"
    try:
        bearer = _bearer_token(authorization)
    except HTTPException:
        return None
    return await asyncio.to_thread(account_auth.user_for_token, AUTH_DB_PATH, bearer)


@app.websocket("/ws/kick")
@app.websocket("/ws")
async def kick_websocket(
    websocket: WebSocket,
    token: Optional[str] = Query(default=None, max_length=512),
    playerId: Optional[str] = Query(default=None, max_length=128),
) -> None:
    """Authenticated kick/ban notification socket.

    A valid Bearer token is required in the Authorization header or ?token=.
    Identity is derived from that token; any client-supplied playerId or
    PLAYER_ID:<id> message is ignored.
    """
    del playerId
    user = await _websocket_account(websocket, token)
    if user is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    websocket_players[websocket] = user["id"]

    try:
        while True:
            message = await websocket.receive_text()
            if message == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("WebSocket connection error")
    finally:
        websocket_players.pop(websocket, None)


# ---------------------------------------------------------------------------
# Static admin panel (must be mounted after /admin/* API routes)
# ---------------------------------------------------------------------------

app.mount(
    "/admin",
    StaticFiles(directory=str(ADMIN_DIR), html=True),
    name="admin",
)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port)
