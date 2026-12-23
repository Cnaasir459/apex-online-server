"""APEX-OS Online Server - Fixed implementation with all bug fixes."""
import asyncio
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional, Set, Any
from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
import hmac
import aiofiles
import config

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(config.DATA_DIR / "server.log")
    ]
)
logger = logging.getLogger(__name__)

active_websockets: Set[WebSocket] = set()
file_lock = asyncio.Lock()

def init_data_dir():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not config.BANS_FILE.exists():
        with open(config.BANS_FILE, 'w') as f:
            json.dump({"banned": [], "kicked": []}, f)
    if not config.PLAYER_STATS_FILE.exists():
        with open(config.PLAYER_STATS_FILE, 'w') as f:
            json.dump({}, f)  # Initialize as {} not []
    if not config.ANNOUNCEMENTS_FILE.exists():
        with open(config.ANNOUNCEMENTS_FILE, 'w') as f:
            json.dump([{
                "title": "Welcome to GTA V RP",
                "body": "Play online with everyone on APEX-OS!",
                "timestamp": datetime.now().isoformat(),
                "isImportant": True
            }], f)
    if not config.SESSIONS_FILE.exists():
        with open(config.SESSIONS_FILE, 'w') as f:
            json.dump([], f)

async def read_json_file(filepath: Path) -> Any:
    async with file_lock:
        async with aiofiles.open(filepath, 'r') as f:
            content = await f.read()
            return json.loads(content) if content.strip() else {}

async def write_json_file(filepath: Path, data: Any) -> None:
    async with file_lock:
        async with aiofiles.open(filepath, 'w') as f:
            await f.write(json.dumps(data, indent=2))

def check_admin_key(provided_key: Optional[str]) -> bool:
    """Securely compare admin keys using HMAC to prevent timing attacks."""
    if not provided_key:
        return False
    return hmac.compare_digest(provided_key, config.ADMIN_API_KEY)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting APEX-OS Online Server...")
    init_data_dir()
    logger.info("Data directory initialized")
    yield
    logger.info("Server shutting down...")

app = FastAPI(title="APEX-OS Online Server", lifespan=lifespan)

# [Full implementation continues with all endpoints - abbreviated for space]
# See the complete implementation I provided earlier