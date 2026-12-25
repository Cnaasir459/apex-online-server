# APEX-OS Online Server

FastAPI backend for APEX-OS. PostgreSQL is the persistent source of truth for accounts, tokens, registered devices, multiplayer sessions, player statistics, announcements, and moderation records.

## Requirements

- Python 3.10+
- PostgreSQL 14+ (Neon supported)
- A PostgreSQL connection string supplied through `DATABASE_URL`

## Local setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

Set `ADMIN_API_KEY` to a long random secret and set `DATABASE_URL` to the Neon **development branch** connection string. Never commit `.env`, publish the connection string, or paste it into chat.

Run locally:

```powershell
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

The app applies the additive schema in `schema/migrations/001_initial_postgres.sql` at startup. The migration uses `CREATE TABLE/INDEX IF NOT EXISTS`; it does not drop tables or erase rows. Startup skips tables and indexes that already exist, so a least-privilege runtime role (such as `apex_render_app`) with schema, table, and sequence grants can boot against a schema provisioned by the database owner. If an existing table is missing one of its indexes, the table owner must create it (or grant ownership); `CREATE INDEX` cannot be run by a non-owner role, even with `IF NOT EXISTS`.

## Neon migration workflow

1. Use the isolated `apex-os-migration-test` branch while developing.
2. Set its connection string as `DATABASE_URL` in a local environment or a separate staging service.
3. Run the test suite and exercise the API.
4. Back up and verify any legacy data before importing it.
5. Only after approval, configure the production branch connection string in Render and deploy.

Do not point the current live Render service at the development branch. Do not switch production until the client compatibility and staging checks are complete.

## Render configuration (not yet applied)

- Build: `pip install -r requirements.txt`
- Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Environment variables:
  - `ADMIN_API_KEY`: existing private admin key
  - `DATABASE_URL`: Neon production branch connection string (only at cutover)

Render's ephemeral filesystem is no longer used for application records. Server logs remain in standard output.

## API endpoints

| Endpoint | Method | Authentication | Purpose |
|---|---|---|---|
| `/`, `/online`, `/health` | GET | Public | Service status; health checks database |
| `/auth/register` | POST | Public | Create account and issue 30-day token |
| `/auth/login` | POST | Public | Authenticate account |
| `/auth/me` | GET | Bearer | Current account |
| `/auth/logout` | POST | Bearer | Revoke current token |
| `/auth/device` | POST | Bearer | Store a one-way device-ID digest |
| `/api/stats?playerId=...` | GET | Public | Read player stats |
| `/api/stats` | PUT | Admin key | Update player stats |
| `/announcements.json` | GET | Public | Read announcements |
| `/announcements` | POST | Admin key | Publish announcement |
| `/session/create`, `/online/session/create` | POST | Bearer | Create lobby bound to the authenticated account |
| `/session/join`, `/online/session/join` | POST | Bearer | Join lobby as the authenticated account |
| `/sessions`, `/online/sessions` | GET | Public | List lobbies |
| `/admin/kick`, `/admin/ban` | POST | Admin key | Moderation action |
| `/admin/unban/{player_id}` | DELETE | Admin key | Remove active ban |
| `/admin/reports` | GET | Admin key | Moderation history |
| `/ws`, `/ws/kick` | WebSocket | Bearer (`Authorization` header or `?token=`) | Kick/ban notifications for the authenticated account |

## Security and compatibility notes

- Passwords use salted PBKDF2-HMAC-SHA256. Bearer tokens are random; only SHA-256 token digests are stored.
- Session passwords are stored as salted PBKDF2 hashes and are never returned in API responses.
- Existing session routes and response field names are retained for compatibility.
- Session creation and join require a valid Bearer token. Player identity (`host`, `players`, ban/kick matching) is derived from the authenticated account's `id`; any client-supplied `playerId` field is accepted only for legacy request compatibility and is ignored.
- WebSocket connections require a valid Bearer token in the `Authorization` header or `?token=` query parameter. Client-supplied `playerId` query parameters and `PLAYER_ID:` messages are ignored.
- No Five Star Port service replacement, real-time global game networking, or iOS binary changes are included in this backend. The authenticated session API and kick notifications are the account-bound multiplayer control plane; the game client still uses its own UDP transport for gameplay packets.
- Existing SQLite accounts and JSON records are not automatically imported. A separate, verified import is required if those files contain data worth preserving.

## Tests

`python -m unittest discover -s tests -v`

GitHub Actions runs tests against an ephemeral PostgreSQL service. PostgreSQL integration tests use unique test records and do not touch the Neon project.
