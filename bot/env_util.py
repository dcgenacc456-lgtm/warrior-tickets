"""Load environment and resolve paths."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _req(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return v


def _int_env(name: str, default: int = 0) -> int:
    """Parse an integer env var without raising on malformed values.

    A stray character in GUILD_ID / OWNER_ID / PORT used to raise ValueError during
    import and put the container into a permanent crash loop.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        import logging

        logging.getLogger("warrior.env").error(
            "Environment variable %s is not a valid integer (%r); using %s.", name, raw[:40], default
        )
        return default


def is_cloud() -> bool:
    """True when running on Railway / any platform that injects PORT."""
    return bool(os.environ.get("PORT") or os.environ.get("RAILWAY_ENVIRONMENT"))


def discord_token() -> str:
    return _req("DISCORD_TOKEN")


def guild_id() -> int:
    return _int_env("GUILD_ID", 0)


def owner_id() -> int:
    return _int_env("OWNER_ID", 0)


def dashboard_host() -> str:
    # On Railway / cloud environments where PORT or RAILWAY_ENVIRONMENT is defined, bind to 0.0.0.0
    default_host = "0.0.0.0" if is_cloud() else "127.0.0.1"
    return os.environ.get("DASHBOARD_HOST", default_host).strip() or default_host


def dashboard_port() -> int:
    # Railway provides the assigned port in the PORT environment variable
    port = _int_env("PORT", 0) or _int_env("DASHBOARD_PORT", 8080)
    return port or 8080


def flask_secret_key() -> str:
    return os.environ.get("FLASK_SECRET_KEY", "warrior-default-secret-key-change-in-production")


def dashboard_password() -> str:
    return os.environ.get("DASHBOARD_PASSWORD", "root89")


def mongodb_uri() -> str:
    return os.environ.get("MONGODB_URI", "mongodb://localhost:27017")


def mongodb_database() -> str:
    return (os.environ.get("MONGODB_DB", "warrior_ticket") or "warrior_ticket").strip()
