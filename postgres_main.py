"""APEX-OS Online API backed by Neon PostgreSQL."""
from __future__ import annotations

import asyncio, copy, hashlib, hmac, logging, os, secrets, uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import config
import storage
import postgres_auth as account_auth

BASE_DIR = Path(__file__).resolve().parent
ADMIN_DIR = BASE_DIR / "admin"
APP_VERSION = "1.1.0"
logger = logging.getLogger("apex_online_server")
logging.basicConfig(level=logging.INFO)
websocket_players: dict[WebSocket, Optional[str]] = {}

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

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

class ModerationRequest(RequestModel):
    playerId: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="Admin request", min_length=1, max_length=500)

def _bearer_token(value: Optional[str]) -> str:
    if not value:
        raise HTTPException(status_code=401, detail="Authentication required")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="A valid Bearer token is required")
    return token.strip()

async def require_account(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    user = await asyncio.to_thread(account_auth.user_for_token, _bearer_token(authorization))
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired access token")
    return user

def require_admin(x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key")) -> None:
    if not x_admin_key or not hmac.compare_digest(x_admin_key.encode(), config.ADMIN_API_KEY.encode()):
        raise HTTPException(status_code=403, detail="Admin access required")

def hash_session_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"

def verify_session_password(password: Optional[str], stored: Optional[str]) -> bool:
    if stored is None:
        return password is None
    if not password:
        return False
    try:
        prefix, salt_hex, digest_hex = stored.split("$", 2)
        if prefix != "pbkdf2_sha256":
            return hmac.compare_digest(password.encode(), stored.encode())
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 310_000)
        return hmac.compare_digest(actual, bytes.fromhex(digest_hex))
    except (ValueError, TypeError):
        return False

def public_session(record: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(record)
    result["hasPassword"] = result.pop("password", None) is not None
    return result

async def broadcast_kick(player_id: str, reason: str, action: str) -> int:
    payload = {"type":"kick","action":action,"playerId":player_id,"reason":reason,"timestamp":utc_now()}
    sent = 0
    for ws, registered in list(websocket_players.items()):
        if registered == player_id:
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                websocket_players.pop(ws, None)
    return sent

@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(storage.initialize)
    logger.info("APEX-OS PostgreSQL storage initialized")
    yield

app = FastAPI(title="APEX-OS Online Server", version=APP_VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[
    "http://localhost:8080",
    "https://id-preview--48d7fbc3-1101-44ec-ac1e-d11d1c881947.lovable.app",
], allow_credentials=False, allow_methods=["GET","POST","PUT","DELETE","OPTIONS"],
allow_headers=["Content-Type","Authorization","X-Admin-Key"])

@app.get("/")
async def root():
    return {"status":"ok","service":"apex-online-server","message":"APEX-OS Online Server is running","version":APP_VERSION,"time":utc_now()}

@app.get("/online")
async def online():
    return {"status":"ok","online":True,"service":"apex-online-server","message":"APEX-OS Online is available","version":APP_VERSION,"time":utc_now()}

@app.get("/health")
async def health():
    try:
        await asyncio.to_thread(storage.get_announcements)
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status":"ok","service":"apex-online-server","version":APP_VERSION,"time":utc_now()}

@app.post("/auth/register", status_code=201)
async def register_account(request: RegisterRequest):
    try:
        user, token = await asyncio.to_thread(account_auth.create_user, request.username, request.email, request.password)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"success":True,"user":user,"accessToken":token,"tokenType":"Bearer","expiresIn":account_auth.TOKEN_TTL_SECONDS}

@app.post("/auth/login")
async def login_account(request: LoginRequest):
    result = await asyncio.to_thread(account_auth.login, request.email, request.password)
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    user, token = result
    return {"success":True,"user":user,"accessToken":token,"tokenType":"Bearer","expiresIn":account_auth.TOKEN_TTL_SECONDS}

@app.get("/auth/me")
async def get_current_account(user: dict[str, Any] = Depends(require_account)):
    return {"authenticated":True,"user":user}

@app.post("/auth/logout")
async def logout_account(authorization: Optional[str] = Header(default=None), _: dict[str, Any] = Depends(require_account)):
    await asyncio.to_thread(account_auth.revoke_token, _bearer_token(authorization))
    return {"success":True}

@app.post("/auth/device")
async def register_device(request: DeviceRegisterRequest, user: dict[str, Any] = Depends(require_account)):
    result = await asyncio.to_thread(account_auth.register_device,user["id"],request.deviceId,request.deviceName)
    return {"success":True,"device":result}

@app.get("/api/stats")
async def get_player_stats(playerId: str = Query(min_length=1,max_length=128)):
    return await asyncio.to_thread(storage.get_stats,playerId)

@app.put("/api/stats")
async def update_player_stats(stats: PlayerStats, _: None = Depends(require_admin)):
    record = stats.model_dump()
    await asyncio.to_thread(storage.put_stats,record)
    return {"success":True,"stats":record}

@app.get("/announcements.json")
async def get_announcements():
    return await asyncio.to_thread(storage.get_announcements)

@app.post("/announcements")
async def create_announcement(announcement: Announcement, _: None = Depends(require_admin)):
    record = announcement.model_dump()
    await asyncio.to_thread(storage.add_announcement,record)
    return {"success":True,"announcement":record}

@app.get("/game-files.json")
async def get_game_files():
    return {"files":[],"available":False,"message":"No verified game files are configured.","lastUpdated":utc_now()}

@app.post("/session/create")
@app.post("/online/session/create")
async def create_session(session: SessionCreate, user: dict[str, Any] = Depends(require_account)):
    player_id = user["id"]
    if await asyncio.to_thread(storage.is_banned,player_id):
        raise HTTPException(status_code=403,detail="Banned user")
    record = {"sessionId":str(uuid.uuid4()),"sessionName":session.sessionName,"players":[player_id],
              "host":player_id,"createdAt":utc_now(),
              "password":hash_session_password(session.password) if session.password else None,
              "maxPlayers":session.maxPlayers}
    await asyncio.to_thread(storage.create_session,record)
    return public_session(record)

@app.post("/session/join")
@app.post("/online/session/join")
async def join_session(join: SessionJoin, user: dict[str, Any] = Depends(require_account)):
    player_id = user["id"]
    if await asyncio.to_thread(storage.is_banned,player_id):
        raise HTTPException(status_code=403,detail="Banned user")
    try:
        record = await asyncio.to_thread(storage.get_session,join.sessionId)
    except ValueError:
        record = None
    if record is None:
        raise HTTPException(status_code=404,detail="Session not found")
    if not verify_session_password(join.password,record.get("password")):
        raise HTTPException(status_code=403,detail="Incorrect session password")
    players = record.get("players") or []
    if player_id not in players:
        if len(players) >= record["maxPlayers"]:
            raise HTTPException(status_code=400,detail="Session full")
        players.append(player_id)
        record["players"] = players
        await asyncio.to_thread(storage.update_session,record)
    return {"success":True,"session":public_session(record)}

@app.get("/sessions")
@app.get("/online/sessions")
async def list_sessions():
    sessions = await asyncio.to_thread(storage.list_sessions)
    return {"sessions":[public_session(s) for s in sessions]}

async def moderate(player_id: str, reason: str, action: str):
    entry = await asyncio.to_thread(storage.add_moderation,player_id,reason,action)
    removed = await asyncio.to_thread(storage.remove_player_from_sessions,player_id)
    await broadcast_kick(player_id,reason,action)
    return entry,removed

@app.post("/admin/kick")
async def kick_player(request: ModerationRequest, _: None = Depends(require_admin)):
    entry,removed = await moderate(request.playerId,request.reason,"kick")
    return {"success":True,"message":f"Player {request.playerId} kicked: {request.reason}","kicked":entry,"removedFromSessions":removed}

@app.post("/admin/ban")
async def ban_player(request: ModerationRequest, _: None = Depends(require_admin)):
    entry,removed = await moderate(request.playerId,request.reason,"ban")
    return {"success":True,"message":f"Player {request.playerId} banned: {request.reason}","ban":entry,"removedFromSessions":removed}

@app.delete("/admin/unban/{player_id}")
async def unban_player(player_id: str, _: None = Depends(require_admin)):
    removed = await asyncio.to_thread(storage.unban_player,player_id)
    return {"success":True,"message":f"Ban removed from {player_id}" if removed else f"No active ban found for {player_id}","removed":removed}

@app.get("/admin/reports")
async def get_reports(_: None = Depends(require_admin)):
    return await asyncio.to_thread(storage.get_moderation)

async def _websocket_account(websocket: WebSocket, token: Optional[str]) -> Optional[dict[str, Any]]:
    authorization = websocket.headers.get("authorization")
    if not authorization and token:
        authorization = f"Bearer {token}"
    try:
        bearer = _bearer_token(authorization)
    except HTTPException:
        return None
    return await asyncio.to_thread(account_auth.user_for_token, bearer)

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
                await websocket.send_json({"type":"pong"})
    except WebSocketDisconnect:
        pass
    finally:
        websocket_players.pop(websocket,None)

app.mount("/admin",StaticFiles(directory=str(ADMIN_DIR),html=True),name="admin")

if __name__ == "__main__":
    uvicorn.run(app,host="0.0.0.0",port=int(os.getenv("PORT","8000")))
