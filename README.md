# APEX-OS Online Server

A FastAPI-based server for the GTA V RP iOS application with ban/kick functionality.

## Requirements
- Python 3.10+
- Windows, macOS, or Linux

## Quick Setup (Windows PowerShell)

### 1. Install Dependencies
```powershell
cd apex-online-server
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Create .env File
```powershell
Copy-Item .env.example .env
notepad .env  # Edit the ADMIN_API_KEY value
```

**⚠️ IMPORTANT**: Edit the `.env` file and change `ADMIN_API_KEY` to a secure key you'll remember!

### 3. Run the Server
```powershell
python main.py
# OR: uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

### 4. Access Admin Panel
Open your browser to: http://127.0.0.1:8000/admin

Enter your ADMIN_API_KEY when prompted.

## Test Commands

```powershell
$adminKey = "your-secure-admin-key-here-change-it"
$headers = @{ "X-Admin-Key" = $adminKey }

# Ban a player
$body = @{ playerId = "test-player-123"; reason = "Testing ban" } | ConvertTo-Json
curl -X POST http://127.0.0.1:8000/admin/ban -H $headers -Body $body -ContentType "application/json"

# Kick a player
$body = @{ playerId = "test-player-456"; reason = "Testing kick" } | ConvertTo-Json
curl -X POST http://127.0.0.1:8000/admin/kick -H $headers -Body $body -ContentType "application/json"

# View reports
curl http://127.0.0.1:8000/admin/reports -H $headers
```

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/stats` | GET | Get player statistics |
| `/announcements.json` | GET | Get app announcements |
| `/game-files.json` | GET | Get download links |
| `/online/session/create` | POST | Create game session |
| `/online/session/join` | POST | Join session |
| `/admin` | GET | Admin panel |
| `/admin/ban` | POST | Ban player (requires `X-Admin-Key` header) |
| `/admin/kick` | POST | Kick player (requires `X-Admin-Key` header) |
| `/admin/reports` | GET | Get ban/kick reports (requires `X-Admin-Key` header) |
| `/ws/kick` | WebSocket | Real-time kick notifications |