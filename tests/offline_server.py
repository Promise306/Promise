"""Playwright fixture with a disposable SQLite database and no model access."""

import uvicorn

from app.config import Settings
from app.main import create_app

if __name__ == "__main__":
    config = Settings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        analytics_database_url="",
        deepseek_api_key="",
    )
    uvicorn.run(create_app(config), host="127.0.0.1", port=8179, log_level="warning")
