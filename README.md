# APEX-OS Online Server

A FastAPI server for the APEX-OS iOS application with public accounts, device registration, admin authentication, player stats, announcements, sessions, and real-time kick/ban notifications.

## Requirements

- Python 3.10+
- Windows, macOS, or Linux

## Local Setup (Windows PowerShell)

```powershell
cd apex-online-server-final

# 1. Create and activate a virtual environment
python -m venv venv
.\venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create your local environment file
Copy-Item .env.example .env
notepad .env   # replace ADMIN_API_KEY with a strong private key
```

> `config.py` raises an error at startup if `ADMIN_API_KEY` is not set in `.env` or the process environment.

### Run locally

```powershell
python main.py
# or
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

Open the admin panel at <http://127.0.0.1:8000/admin> and enter your `ADMIN_API_KEY` into the password field.

## Deploying on Render

Use these settings:

- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `uvicorn main:app --host 0.0.0.0 --port $PORT`
- **Environment variable:** `ADMIN_API_KEY` = your private admin key

The server creates `data/` automatically on startup and puts no runtime files in a subfolder such as `apex-online-server/`. The admin panel is mounted from the `admin/` folder next to `main.py`. CORS currently allows the configured Lovable preview origin and local development; add the final production website origin to `allow_origins` in `main.py` before browser requests from the published site.

> Render's default filesystem is ephemeral: bans, kicks, sessions, and stats are reset whenever the service restarts or redeploys. Attach a Render persistent disk and point the data directory at it (or switch to a managed database) before relying on moderation records in production.

## Endpoints

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/` | GET | No | Service status landing response |
| `/online` | GET | No | Online service availability response |
| `/health` | GET | No | Health check |
| `/auth/register` | POST | No | Public account registration; returns a 30-day Bearer token |\n| `/auth/login` | POST | No | Account login; returns a 30-day Bearer token |\n| `/auth/me` | GET | Bearer token | Get the authenticated account |\n| `/auth/logout` | POST | Bearer token | Revoke the current access token |\n| `/auth/device` | POST | Bearer token | Register a device identifier (stored as a SHA-256 digest) |\n| `/api/stats?playerId=...` | GET | No | Get player statistics |
| `/api/stats` | PUT | `X-Admin-Key` | Update player stats |
| `/announcements.json` | GET | No | Get app announcements |
| `/announcements` | POST | `X-Admin-Key` | Create an announcement |
| `/game-files.json` | GET | No | Returns an empty unavailable manifest until verified files are configured |
| `/online/session/create` or `/session/create` | POST | No | Create a game session; lobby passwords are salted PBKDF2 hashes |
| `/online/session/join` or `/session/join` | POST | No | Join a game session; send `password` when the lobby is protected |
| `/online/sessions` or `/sessions` | GET | No | List active sessions without exposing passwords or hashes |
| `/admin` | GET | Key in page | Admin panel |
| `/admin/kick` | POST | `X-Admin-Key` | Kick a player and remove them from sessions |
| `/admin/ban` | POST | `X-Admin-Key` | Ban a player and remove them from sessions |
| `/admin/unban/{player_id}` | DELETE | `X-Admin-Key` | Remove a player's ban |
| `/admin/reports` | GET | `X-Admin-Key` | List ban/kick records |
| `/ws` or `/ws/kick` | WebSocket | No | Real-time kick events for a player |

### Public accounts

Registration is open: no invite code, administrator approval, or Telegram/Discord verification is required. Register with a username (3-24 letters, numbers, or underscores), email address, and password (10-128 characters). Email addresses and usernames are unique (case-insensitive). The server stores passwords using salted PBKDF2-HMAC-SHA256 and returns an opaque random Bearer token; only a SHA-256 digest of each token is stored. Tokens expire after 30 days. Use `Authorization: Bearer <accessToken>` for protected account endpoints. Logout revokes the current token.

Example registration:

```json
POST /auth/register
{
  "username": "Player_One",
  "email": "player@example.com",
  "password": "a-long-unique-password"
}
```

Device registration requires an authenticated token and a client-generated stable device identifier of at least 16 characters. The server stores only its SHA-256 digest, not the raw identifier. This is account-level device registration, not proof of device integrity or anti-cheat.

**Persistence requirement:** accounts, tokens, and device records are stored in SQLite. The default path is `data/accounts.sqlite3`. Render's default filesystem is ephemeral, so accounts can be lost on restart/redeploy unless `AUTH_DB_PATH` is pointed at a mounted persistent disk or a managed database. Do not open public registration to real users until durable storage is configured. The current free Render deployment has not been configured or tested for durable account storage.

**Integration limitation:** existing game-session endpoints still accept client-supplied player IDs and are not yet bound to account tokens. Do not treat those IDs as authenticated identities. This change establishes the account API only; it does not complete Five Star Port replacement or global multiplayer.

### Session passwords

Lobby passwords are stored as salted PBKDF2-HMAC-SHA256 hashes and are never returned by session-create, session-join, or session-list responses. A protected lobby must be joined with a JSON `password` field. Existing plaintext lobby passwords are upgraded to hashes when sessions are listed or joined. The response includes `hasPassword` instead of a password value.

### WebSocket kick notifications

Connect to `ws://HOST/ws?playerId=PLAYER_ID` (or `/ws/kick?playerId=PLAYER_ID`). A client can also connect first and send `PLAYER_ID:<id>`; sending `ping` returns `{"type": "pong"}`.

**Security limitation:** WebSocket player IDs are still client-asserted and are not authenticated. Do not treat these notifications as proof of player identity or as an authoritative anti-cheat/moderation channel. A real player account/token system is still required before trusting player IDs.

When an admin kicks or bans that player, the server sends:

```json
{
  "type": "kick",
  "action": "kick",
  "playerId": "PLAYER_ID",
  "reason": "Reason text",
  "timestamp": "2026-01-01T00:00:00+00:00"
}
```

`action` is `"ban"` for bans. Clients should close their connection and return to the main menu on receiving this event.

## PowerShell test commands

Set your key in a shell variable first (use the same value as your `.env`):

```powershell
$adminKey = "your-private-admin-key"
$headers = @{ "X-Admin-Key" = $adminKey }
$base = "http://127.0.0.1:8000"
```

### Health check

```powershell
Invoke-RestMethod -Uri "$base/health"
```

### Admin panel HTML

```powershell
(Invoke-WebRequest -Uri "$base/admin").StatusCode
```

### Verify admin auth is enforced

```powershell
try {
    Invoke-RestMethod -Uri "$base/admin/reports"
} catch {
    $_.Exception.Response.StatusCode.value__
}
# Expected: 403
```

### Create and join a session

```powershell
$session = Invoke-RestMethod -Method Post -Uri "$base/online/session/create" `
    -ContentType "application/json" `
    -Body (@{ sessionName = "Test lobby"; playerId = "player-1" } | ConvertTo-Json)

Invoke-RestMethod -Method Post -Uri "$base/online/session/join" `
    -ContentType "application/json" `
    -Body (@{ sessionId = $session.sessionId; playerId = "player-2" } | ConvertTo-Json)
```

### Kick a player

```powershell
Invoke-RestMethod -Method Post -Uri "$base/admin/kick" -Headers $headers `
    -ContentType "application/json" `
    -Body (@{ playerId = "player-2"; reason = "Testing kick" } | ConvertTo-Json)
```

`player-2` is removed from the session and any matching WebSocket receives the kick event.

### Ban, view reports, and unban

```powershell
Invoke-RestMethod -Method Post -Uri "$base/admin/ban" -Headers $headers `
    -ContentType "application/json" `
    -Body (@{ playerId = "player-1"; reason = "Testing ban" } | ConvertTo-Json)

Invoke-RestMethod -Uri "$base/admin/reports" -Headers $headers

Invoke-RestMethod -Method Delete -Uri "$base/admin/unban/player-1" -Headers $headers
```

## Data files

Runtime files are written under `data/` beside `main.py`:

- `data/bans.json`
- `data/player_stats.json` (starts as `{}`)
- `data/announcements.json`
- `data/sessions.json`
- `data/server.log`
