"""Configuration management - loads from environment variables."""
import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env file if it exists
env_path = Path(__file__).parent / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)

ADMIN_API_KEY = os.getenv("ADMIN_API_KEY")
if not ADMIN_API_KEY:
    raise ValueError(
        "ADMIN_API_KEY is not set! "
        "Add 'ADMIN_API_KEY=your-key' to .env file or environment variable."
    )

SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key-change-in-production")

# File paths
DATA_DIR = Path(__file__).parent / "data"
BANS_FILE = DATA_DIR / "bans.json"
PLAYER_STATS_FILE = DATA_DIR / "player_stats.json"
ANNOUNCEMENTS_FILE = DATA_DIR / "announcements.json"
SESSIONS_FILE = DATA_DIR / "sessions.json"