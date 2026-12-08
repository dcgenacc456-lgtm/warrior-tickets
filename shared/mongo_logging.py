"""MongoDB log handler — non-blocking.

The original handler wrote every log record to MongoDB synchronously. Because the
``warrior.*`` logger tree is used from inside the Discord event loop, each log line
blocked the loop for the duration of a network round-trip (and occasionally for a
full collection scan during trimming). Under load this stalled heartbeats and pushed
button handlers past Discord's 3 second interaction window.

Records are now queued and flushed by a single background worker thread. If MongoDB
is unavailable the queue is bounded and records are dropped rather than blocking.
"""

from __future__ import annotations

import atexit
import logging
import queue
import threading
from typing import Optional

_MAX_QUEUE = 2000
_queue: "queue.Queue[Optional[logging.LogRecord]]" = queue.Queue(maxsize=_MAX_QUEUE)
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()
_dropped = 0


def _worker_loop() -> None:
    from shared import mongo_db

    while True:
        record = _queue.get()
        if record is None:  # shutdown sentinel
            _queue.task_done()
            return
        try:
            mongo_db.insert_log(record.levelname, _safe_format(record), record.name)
        except Exception:
            # Never let a logging failure kill the worker (or the bot).
            pass
        finally:
            _queue.task_done()


def _safe_format(record: logging.LogRecord) -> str:
    try:
        return record.getMessage()
    except Exception:
        return "<unformattable log record>"


class MongoLogHandler(logging.Handler):
    """Queue-backed handler; emit() never touches the network."""

    def __init__(self) -> None:
        super().__init__()
        self._ensure_worker()

    @staticmethod
    def _ensure_worker() -> None:
        global _worker
        if _worker is not None and _worker.is_alive():
            return
        with _worker_lock:
            if _worker is None or not _worker.is_alive():
                _worker = threading.Thread(
                    target=_worker_loop, name="mongo-log-writer", daemon=True
                )
                _worker.start()
                atexit.register(_shutdown_worker)

    def emit(self, record: logging.LogRecord) -> None:
        global _dropped
        try:
            self._ensure_worker()
            _queue.put_nowait(record)
        except queue.Full:
            _dropped += 1
            if _dropped % 500 == 1:
                # Avoid recursion: use the stdlib fallback channel only.
                try:
                    logging.getLogger("warrior.loghandler").debug(
                        "Dropped %s log records (queue full)", _dropped
                    )
                except Exception:
                    pass
        except Exception:
            pass


def _shutdown_worker() -> None:
    try:
        _queue.put_nowait(None)
    except Exception:
        pass
