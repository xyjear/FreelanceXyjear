from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


def _first_env(*names: str) -> str:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return ""


@dataclass(frozen=True)
class RuntimeConfig:
    api_id: int
    api_hash: str
    bot_token: str
    admin_chat_id: int
    database_path: Path
    user_session_path: Path
    bot_session_path: Path
    catch_up_limit: int
    poll_interval: int
    log_level: str

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        load_dotenv()

        api_id_raw = _first_env("TELEGRAM_API_ID", "API_ID")
        api_hash = _first_env("TELEGRAM_API_HASH", "API_HASH")
        bot_token = _first_env("TELEGRAM_BOT_TOKEN", "BOT_TOKEN")
        admin_chat_id_raw = _first_env("ADMIN_CHAT_ID")
        missing = [
            name
            for name, value in {
                "TELEGRAM_API_ID/API_ID": api_id_raw,
                "TELEGRAM_API_HASH/API_HASH": api_hash,
                "TELEGRAM_BOT_TOKEN/BOT_TOKEN": bot_token,
                "ADMIN_CHAT_ID": admin_chat_id_raw,
            }.items()
            if not value
        ]
        if missing:
            joined = ", ".join(missing)
            raise RuntimeError(f"Missing required environment variables: {joined}")

        try:
            api_id = int(api_id_raw)
        except ValueError as exc:
            raise RuntimeError("TELEGRAM_API_ID must be an integer") from exc

        try:
            admin_chat_id = int(admin_chat_id_raw)
        except ValueError as exc:
            raise RuntimeError("ADMIN_CHAT_ID must be an integer") from exc

        return cls(
            api_id=api_id,
            api_hash=api_hash,
            bot_token=bot_token,
            admin_chat_id=admin_chat_id,
            database_path=Path(os.getenv("DATABASE_PATH", "data/leads.sqlite3")),
            user_session_path=Path(os.getenv("USER_SESSION_PATH", "sessions/freelancer_user")),
            bot_session_path=Path(os.getenv("BOT_SESSION_PATH", "sessions/freelancer_delivery_bot")),
            catch_up_limit=max(0, int(os.getenv("CATCH_UP_LIMIT", "25"))),
            poll_interval=max(1, int(os.getenv("POLL_INTERVAL", "5"))),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )
