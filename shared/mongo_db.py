"""MongoDB persistence (sync) for bot + dashboard."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Optional

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.collection import Collection

from shared.defaults import DEFAULT_STATS, default_config, normalize_config

_client: Optional[MongoClient] = None
_client_lock = threading.Lock()

# Log trimming is expensive (find + sort over the whole collection). Running it on
# every single insert blocked the event loop and was a major source of interaction
# timeouts / gateway stalls. It now runs at most once every N inserts.
_LOG_TRIM_EVERY = 250
_log_insert_counter = 0
_log_trim_lock = threading.Lock()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def mongo_uri() -> str:
    u = os.environ.get("MONGODB_URI", "").strip()
    if not u:
        raise RuntimeError("MONGODB_URI is required in .env")
    return u


def mongo_db_name() -> str:
    return (os.environ.get("MONGODB_DB", "warrior_ticket") or "warrior_ticket").strip()


def get_client() -> MongoClient:
    """Thread-safe lazily created MongoClient with sane timeouts/pooling.

    Every dashboard request and every bot task shares this client, so the pool has
    to be large enough and the timeouts short enough that a slow Atlas round-trip
    never stalls the Discord event loop for long.
    """
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = MongoClient(
                    mongo_uri(),
                    serverSelectionTimeoutMS=8000,
                    connectTimeoutMS=8000,
                    socketTimeoutMS=20000,
                    retryWrites=True,
                    retryReads=True,
                    maxPoolSize=50,
                    minPoolSize=5,
                    appname="warrior-ticket-system",
                )
    return _client


def close_client() -> None:
    global _client
    with _client_lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
            _client = None


def ping_db() -> bool:
    """Return True when MongoDB is reachable. Used by /health and startup retries."""
    try:
        get_client().admin.command("ping")
        return True
    except Exception:
        return False


def get_db() -> Any:
    return get_client()[mongo_db_name()]


def _config_col() -> Collection:
    return get_db()["bot_config"]


def _tickets_col() -> Collection:
    return get_db()["open_tickets"]


def _stats_col() -> Collection:
    return get_db()["bot_stats"]


def _logs_col() -> Collection:
    return get_db()["bot_logs"]


def _meta_col() -> Collection:
    return get_db()["bot_meta"]


def ensure_indexes() -> None:
    _logs_col().create_index([("ts", DESCENDING)])
    _tickets_col().create_index([("user_id", ASCENDING)])
    _tickets_col().create_index([("guild_id", ASCENDING)])
    _tickets_col().create_index([("last_activity_at", ASCENDING)])


def load_config() -> dict[str, Any]:
    doc = _config_col().find_one({"_id": "main"})
    if not doc or "data" not in doc:
        cfg = default_config()
        _config_col().replace_one({"_id": "main"}, {"_id": "main", "data": cfg}, upsert=True)
        return normalize_config(cfg)
    return normalize_config(doc["data"])


def save_config_full(cfg: dict[str, Any]) -> None:
    cfg = normalize_config(cfg)
    _config_col().replace_one({"_id": "main"}, {"_id": "main", "data": cfg}, upsert=True)


def update_config(mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    cur = load_config()
    mutator(cur)
    cur = normalize_config(cur)
    _config_col().replace_one({"_id": "main"}, {"_id": "main", "data": cur}, upsert=True)
    return cur


def list_open_tickets() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for doc in _tickets_col().find({}):
        d = dict(doc)
        d.pop("_id", None)
        out.append(d)
    return out


def find_open_ticket(channel_id: Any) -> Optional[dict[str, Any]]:
    """Indexed single-ticket lookup.

    Previously every button click loaded the *entire* open-ticket collection to find
    one row. On a long-running server that scan (plus network latency) regularly
    pushed button handlers past Discord's 3 second response window, which is what
    surfaced as "This interaction failed". This is a primary-key lookup instead.
    """
    cid = _safe_int(channel_id, 0)
    if not cid:
        return None
    doc = _tickets_col().find_one({"_id": cid})
    if not doc:
        return None
    d = dict(doc)
    d.pop("_id", None)
    d["channel_id"] = cid
    return d


def list_open_tickets_for_user(user_id: Any) -> list[dict[str, Any]]:
    """Indexed per-user lookup (used for quota checks and inactivity DM actions)."""
    uid = _safe_int(user_id, 0)
    if not uid:
        return []
    out: list[dict[str, Any]] = []
    for doc in _tickets_col().find({"user_id": uid}):
        d = dict(doc)
        d.pop("_id", None)
        d["channel_id"] = _safe_int(d.get("channel_id"), 0)
        out.append(d)
    return out


def upsert_open_ticket(doc: dict[str, Any]) -> None:
    cid = _safe_int(doc.get("channel_id"), 0)
    if not cid:
        return
    payload = dict(doc)
    payload["channel_id"] = cid
    payload["_id"] = cid
    if "last_activity_at" not in payload:
        payload["last_activity_at"] = payload.get("opened_at") or datetime.now(timezone.utc).isoformat()
    _tickets_col().replace_one({"_id": cid}, payload, upsert=True)


def delete_open_ticket(channel_id: Any) -> None:
    cid = _safe_int(channel_id, 0)
    if not cid:
        return
    _tickets_col().delete_one({"_id": cid})


def update_open_ticket(channel_id: Any, fields: dict[str, Any]) -> None:
    cid = _safe_int(channel_id, 0)
    if not cid:
        return
    _tickets_col().update_one({"_id": cid}, {"$set": fields})


def update_ticket_activity(channel_id: int, last_message_by: int | str = "user") -> None:
    """Update last activity timestamp and clear any active warning."""
    now_iso = datetime.now(timezone.utc).isoformat()
    update_open_ticket(
        channel_id,
        {
            "last_activity_at": now_iso,
            "last_message_by": last_message_by,
            "warning_sent_at": None,
        },
    )


def record_ticket_warning(channel_id: int) -> None:
    """Record timestamp when inactivity warning DM was delivered."""
    now_iso = datetime.now(timezone.utc).isoformat()
    update_open_ticket(channel_id, {"warning_sent_at": now_iso})


def record_ticket_stay_open(channel_id: int, cooldown_seconds: float = 7200.0) -> None:
    """User clicked Stay Open — reset timer and set cooldown to avoid repeated immediate warnings."""
    now = datetime.now(timezone.utc)
    until = (now + timedelta(seconds=cooldown_seconds)).isoformat()
    update_open_ticket(
        channel_id,
        {
            "last_activity_at": now.isoformat(),
            "warning_sent_at": None,
            "stay_open_until": until,
        },
    )


# ---------------------------------------------------------------------------
# Per-Member Ticket Limit Reset & Quota Tracking
# ---------------------------------------------------------------------------


def reset_user_ticket_limit(user_id: int, admin_id: int | str = "Admin") -> dict[str, Any]:
    """
    Reset a member's ticket opening limit WITHOUT closing or disturbing their existing tickets.
    Existing open tickets are marked as exempt from the member's active limit count.
    """
    uid = _safe_int(user_id, 0)
    uid_str = str(uid)
    user_tickets = list_open_tickets_for_user(uid)
    exempt_ids = [_safe_int(t.get("channel_id")) for t in user_tickets if t.get("channel_id")]
    now_iso = datetime.now(timezone.utc).isoformat()

    def mut(cfg: dict[str, Any]) -> None:
        resets = cfg.get("user_limit_resets")
        if not isinstance(resets, dict):
            resets = {}
            cfg["user_limit_resets"] = resets
        resets[uid_str] = {
            "reset_at": now_iso,
            "admin_id": str(admin_id),
            "exempt_channel_ids": exempt_ids,
        }

    update_config(mut)
    insert_log(
        "INFO",
        f"Reset ticket limit for user {uid} by {admin_id}. {len(exempt_ids)} existing ticket(s) exempted from limit counter.",
        "warrior.limits",
    )
    return {
        "user_id": uid,
        "exempt_count": len(exempt_ids),
        "exempt_channel_ids": exempt_ids,
        "reset_at": now_iso,
        "admin_id": str(admin_id),
    }


def get_user_ticket_usage(user_id: int) -> dict[str, Any]:
    """Calculate effective open tickets count, honoring exempt channel IDs from limit resets."""
    uid = _safe_int(user_id, 0)
    cfg = load_config()
    max_open = _safe_int(cfg.get("max_open_per_user"), 3) or 3
    uid_str = str(uid)
    all_open = list_open_tickets_for_user(uid)
    total_open = len(all_open)

    resets = cfg.get("user_limit_resets", {})
    reset_info = resets.get(uid_str) if isinstance(resets, dict) else None

    exempt_ids: set[int] = set()
    if reset_info and isinstance(reset_info, dict):
        for cid in reset_info.get("exempt_channel_ids", []):
            cid_i = _safe_int(cid, -1)
            if cid_i >= 0:
                exempt_ids.add(cid_i)

    active_counted = sum(1 for t in all_open if _safe_int(t.get("channel_id")) not in exempt_ids)
    remaining = max(0, max_open - active_counted)

    return {
        "user_id": uid,
        "total_open": total_open,
        "active_counted": active_counted,
        "exempt_count": len(exempt_ids.intersection({_safe_int(t.get('channel_id')) for t in all_open})),
        "max_limit": max_open,
        "can_open": active_counted < max_open,
        "remaining": remaining,
        "last_reset": reset_info,
    }


# ---------------------------------------------------------------------------
# Category Welcome Configuration
# ---------------------------------------------------------------------------


def get_category_welcome(type_id: str) -> dict[str, Any] | None:
    cfg = load_config()
    welcomes = cfg.get("category_welcomes", {})
    return welcomes.get(str(type_id)) if isinstance(welcomes, dict) else None


def save_category_welcome(type_id: str, data: dict[str, Any]) -> None:
    def mut(cfg: dict[str, Any]) -> None:
        welcomes = cfg.get("category_welcomes")
        if not isinstance(welcomes, dict):
            welcomes = {}
            cfg["category_welcomes"] = welcomes
        welcomes[str(type_id)] = data

    update_config(mut)


def delete_category_welcome(type_id: str) -> None:
    def mut(cfg: dict[str, Any]) -> None:
        welcomes = cfg.get("category_welcomes")
        if isinstance(welcomes, dict):
            welcomes.pop(str(type_id), None)

    update_config(mut)


# ---------------------------------------------------------------------------
# Dashboard Settings, Bot Presence & 24/7 Voice AFK
# ---------------------------------------------------------------------------


def update_dashboard_password(new_password: str) -> None:
    def mut(cfg: dict[str, Any]) -> None:
        cfg["dashboard_password_override"] = str(new_password).strip()

    update_config(mut)
    insert_log("INFO", "Dashboard password updated from settings", "warrior.dashboard")


def update_dashboard_theme(accent_color: str, custom_logo_url: str = "") -> None:
    def mut(cfg: dict[str, Any]) -> None:
        theme = cfg.get("dashboard_theme") or {}
        theme["accent_color"] = str(accent_color).strip() or "#C41E3A"
        if custom_logo_url:
            theme["custom_logo_url"] = str(custom_logo_url).strip()
        cfg["dashboard_theme"] = theme

    update_config(mut)


# Presence statuses selectable from the dashboard. "mobile" and "vr" are platform
# presets: the bot is online and the presence is reported as coming from that client.
VALID_PRESENCE_STATUSES = {"online", "idle", "dnd", "invisible", "mobile", "vr"}
VALID_ACTIVITY_TYPES = {"playing", "watching", "listening", "streaming", "competing", "custom"}


def update_bot_presence(status: str, activity_type: str, activity_name: str, streaming_url: str = "") -> None:
    status_clean = str(status).strip().lower()
    if status_clean not in VALID_PRESENCE_STATUSES:
        status_clean = "online"

    type_clean = str(activity_type).strip().lower()
    if type_clean not in VALID_ACTIVITY_TYPES:
        type_clean = "watching"

    def mut(cfg: dict[str, Any]) -> None:
        cfg["bot_presence"] = {
            "status": status_clean,
            "activity_type": type_clean,
            "activity_name": str(activity_name).strip(),
            "streaming_url": str(streaming_url).strip(),
        }

    update_config(mut)
    insert_log(
        "INFO",
        f"Updated bot presence: status={status_clean}, activity={type_clean} '{activity_name}'",
        "warrior.presence",
    )


def update_voice_afk(enabled: bool, channel_id: int | None, self_deaf: bool = True, self_mute: bool = False) -> None:
    def mut(cfg: dict[str, Any]) -> None:
        cfg["voice_afk"] = {
            "enabled": bool(enabled),
            "channel_id": int(channel_id) if channel_id else None,
            "self_deaf": bool(self_deaf),
            "self_mute": bool(self_mute),
        }

    update_config(mut)
    insert_log(
        "INFO",
        f"Updated 24/7 Voice AFK: enabled={enabled}, channel_id={channel_id}, self_deaf={self_deaf}, self_mute={self_mute}",
        "warrior.voice",
    )


# ---------------------------------------------------------------------------
# Stats & Metrics
# ---------------------------------------------------------------------------


def get_stats() -> dict[str, Any]:
    doc = _stats_col().find_one({"_id": "main"})
    if not doc:
        st = dict(DEFAULT_STATS)
        _stats_col().replace_one({"_id": "main"}, {"_id": "main", **st}, upsert=True)
        return st
    d = dict(doc)
    d.pop("_id", None)
    return d


def update_stats(mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    cur = dict(get_stats())
    mutator(cur)
    cur["_id"] = "main"
    _stats_col().replace_one({"_id": "main"}, cur, upsert=True)
    cur.pop("_id", None)
    return cur


def reset_stats() -> None:
    st = dict(DEFAULT_STATS)
    st["_id"] = "main"
    _stats_col().replace_one({"_id": "main"}, st, upsert=True)


def reset_overview_dashboard_metrics() -> None:
    """Reset counters used on Overview + Bot stats (totals + cached live snapshot). Does not delete open tickets or logs."""
    reset_stats()
    _meta_col().delete_one({"_id": "snapshot"})


def _trim_logs_if_needed() -> None:
    try:
        col = _logs_col()
        n = col.estimated_document_count()
        if n <= 8000:
            return
        # trim oldest beyond 6000
        cutoff = list(col.find({}, {"ts": 1}).sort("ts", ASCENDING).limit(max(1, n - 6000)))
        if cutoff:
            oldest = cutoff[-1]["ts"]
            col.delete_many({"ts": {"$lt": oldest}})
    except Exception:
        pass


def insert_log(level: str, message: str, logger_name: str = "") -> None:
    """Insert a log row.

    Trimming used to run on *every* insert. With more than 8000 stored rows that
    meant a full find+sort on every log line, executed synchronously on the Discord
    event loop — the bot stalled, heartbeats slipped and interactions died. Trimming
    is now amortised and only runs on a worker thread.
    """
    global _log_insert_counter
    try:
        _logs_col().insert_one(
            {
                "ts": datetime.now(timezone.utc),
                "level": str(level)[:16],
                "logger": str(logger_name)[:120],
                "message": str(message)[:4000],
            }
        )
    except Exception:
        return

    with _log_trim_lock:
        _log_insert_counter += 1
        should_trim = _log_insert_counter >= _LOG_TRIM_EVERY
        if should_trim:
            _log_insert_counter = 0
    if should_trim:
        threading.Thread(target=_trim_logs_if_needed, name="log-trim", daemon=True).start()


def recent_logs(limit: int = 200) -> list[dict[str, Any]]:
    lim = max(1, min(_safe_int(limit, 200), 500))
    rows: list[dict[str, Any]] = []
    for doc in _logs_col().find().sort("ts", DESCENDING).limit(lim):
        ts = doc.get("ts")
        rows.append(
            {
                "ts": ts.isoformat() if hasattr(ts, "isoformat") else str(ts or ""),
                "level": doc.get("level", ""),
                "logger": doc.get("logger", ""),
                "message": doc.get("message", ""),
            }
        )
    rows.reverse()
    return rows


def set_bot_snapshot(data: dict[str, Any]) -> None:
    payload = dict(data)
    payload["_id"] = "snapshot"
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    _meta_col().replace_one({"_id": "snapshot"}, payload, upsert=True)


def get_bot_snapshot() -> dict[str, Any]:
    doc = _meta_col().find_one({"_id": "snapshot"})
    if not doc:
        return {}
    d = dict(doc)
    d.pop("_id", None)
    return d


def db_counts() -> dict[str, int]:
    db = get_db()
    return {
        "open_tickets": _tickets_col().estimated_document_count(),
        "logs": _logs_col().estimated_document_count(),
        "collections": len(db.list_collection_names()),
    }


def import_from_json_files_if_empty() -> None:
    """One-time migration from legacy data/*.json if Mongo config missing."""
    from pathlib import Path
    import json

    if _config_col().find_one({"_id": "main"}):
        return
    root = Path(__file__).resolve().parent.parent / "data"
    cfg_path = root / "config.json"
    if cfg_path.is_file():
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            save_config_full(cfg if isinstance(cfg, dict) else default_config())
        except Exception:
            save_config_full(default_config())
    else:
        save_config_full(default_config())
    tickets_path = root / "tickets.json"
    if tickets_path.is_file():
        try:
            with open(tickets_path, "r", encoding="utf-8") as f:
                t = json.load(f)
            for row in (t or {}).get("open", []) or []:
                if isinstance(row, dict) and row.get("channel_id"):
                    upsert_open_ticket(row)
        except Exception:
            pass
    stats_path = root / "stats.json"
    if stats_path.is_file():
        try:
            with open(stats_path, "r", encoding="utf-8") as f:
                s = json.load(f)
            if isinstance(s, dict):
                s2 = dict(DEFAULT_STATS)
                s2.update({k: s.get(k, s2[k]) for k in s2})
                s2["_id"] = "main"
                _stats_col().replace_one({"_id": "main"}, s2, upsert=True)
        except Exception:
            pass
