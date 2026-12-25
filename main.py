"""APEX-OS server entrypoint.

Use the legacy file-backed service until DATABASE_URL is configured.
This keeps an existing Render deployment online during the Neon cutover.
Set DATABASE_URL only on a staging service until API/client validation passes.
"""
import os

if os.getenv("DATABASE_URL", "").strip():
    from postgres_main import app
else:
    from legacy_main import app

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
