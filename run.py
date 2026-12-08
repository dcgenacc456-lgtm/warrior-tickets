"""Start Discord bot + web dashboard together.

Layout:
* The Discord bot runs in a supervised background thread and is restarted on crash,
  so a single failure can no longer leave the process alive with a dead bot (which is
  what made the bot appear to randomly go on/off).
* The web dashboard runs in the main thread on a production WSGI server and exposes
  ``/health`` so Railway can health-check the service.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

log = logging.getLogger("warrior.runner")

_DB_INIT_ATTEMPTS = 6


def _init_db() -> None:
    from shared import mongo_db

    for attempt in range(1, _DB_INIT_ATTEMPTS + 1):
        try:
            if not mongo_db.ping_db():
                raise RuntimeError("MongoDB did not respond to ping")
            mongo_db.import_from_json_files_if_empty()
            mongo_db.ensure_indexes()
            log.info("MongoDB ready.")
            return
        except Exception as exc:
            delay = min(30, 3 * attempt)
            log.warning(
                "Database initialisation failed (attempt %s/%s): %s. Retrying in %ss.",
                attempt,
                _DB_INIT_ATTEMPTS,
                exc,
                delay,
            )
            time.sleep(delay)
    # Do not abort: the bot and dashboard both retry lazily and /health reports the state.
    log.error("Database could not be initialised. Starting anyway; the app will retry on demand.")


def _bot_main() -> None:
    from bot.client import main as bot_main

    try:
        asyncio.run(bot_main())
    except Exception:
        logging.getLogger("warrior.runner").exception("Bot supervisor exited")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _init_db()

    bot_thread = threading.Thread(target=_bot_main, daemon=True, name="discord-bot")
    bot_thread.start()

    from web.app import run_web

    run_web()


if __name__ == "__main__":
    main()
