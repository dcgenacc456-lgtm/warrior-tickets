"""Password-protected control dashboard (Flask) + MongoDB."""

from __future__ import annotations

import json
import logging
import os
import secrets
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from bot import env_util
from bot.panel_ui import generate_panel_preview_data
from shared import mongo_db

_PKG = Path(__file__).resolve().parent
app = Flask(__name__, template_folder=str(_PKG / "templates"), static_folder=str(_PKG / "static"))
app.secret_key = env_util.flask_secret_key()

# --- Session hardening -------------------------------------------------------
# Only mark the cookie Secure on Railway, which terminates TLS. Marking it Secure
# merely because PORT is set would break plain-http local testing.
_ON_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT"))
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_ON_RAILWAY,
    PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
    MAX_CONTENT_LENGTH=4 * 1024 * 1024,  # 4 MB upload cap
)

_ALLOWED_LOGO_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico"}


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _parse_color(raw: Any, default: int = 0xC41E3A) -> int:
    """Accept a decimal colour (``12852794``) or a hex colour (``#C41E3A``)."""
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        if text.startswith("#"):
            value = int(text[1:], 16)
        elif text.lower().startswith("0x"):
            value = int(text, 16)
        else:
            value = int(text)
    except ValueError:
        return default
    # Discord colours are 24-bit; clamp instead of letting Discord reject the payload.
    return max(0, min(0xFFFFFF, value))


_PROCESS_START = datetime.now(timezone.utc)

# The bot writes a snapshot every 15s; anything older than this means the bot is not
# heartbeating.
_BOT_STALE_SECONDS = 60


def _parse_iso(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _health_payload() -> tuple[dict[str, Any], int]:
    """Build the health report. Returns (payload, http_status)."""
    db_ok = mongo_db.ping_db()

    snap: dict[str, Any] = {}
    counts: dict[str, Any] = {}
    stats: dict[str, Any] = {}
    if db_ok:
        try:
            snap = mongo_db.get_bot_snapshot() or {}
            counts = mongo_db.db_counts() or {}
            stats = mongo_db.get_stats() or {}
        except Exception:
            log_exception()

    now = datetime.now(timezone.utc)
    uptime_seconds = int((now - _PROCESS_START).total_seconds())

    last_snapshot = snap.get("updated_at")
    snapshot_dt = _parse_iso(last_snapshot)
    bot_age = int((now - snapshot_dt).total_seconds()) if snapshot_dt else None
    bot_ok = bot_age is not None and bot_age <= _BOT_STALE_SECONDS

    bot_user = snap.get("bot_user") or {}
    voice = snap.get("voice_afk") or {}

    if not db_ok:
        state, status_code = "down", 503
    elif not bot_ok:
        state, status_code = "degraded", 200
    else:
        state, status_code = "operational", 200

    payload = {
        "ok": db_ok,
        "state": state,
        "database": "up" if db_ok else "down",
        "bot": {
            "connected": bot_ok,
            "last_snapshot": last_snapshot,
            "seconds_since_snapshot": bot_age,
            "status": bot_user.get("status"),
            "platform": bot_user.get("platform"),
            "activity": bot_user.get("activity"),
            "latency_ms": snap.get("latency_ms"),
            "guild_member_count": snap.get("guild_member_count"),
        },
        "voice_afk": {
            "connected": bool(voice.get("connected")),
            "channel_name": voice.get("channel_name"),
        },
        "tickets": {
            "open": snap.get("open_ticket_count"),
            "created_total": stats.get("tickets_created_total"),
            "closed_total": stats.get("tickets_closed_total"),
        },
        "database_stats": {
            "open_tickets": counts.get("open_tickets"),
            "logs": counts.get("logs"),
            "collections": counts.get("collections"),
        },
        "uptime_seconds": uptime_seconds,
        "checked_at": now.isoformat(),
    }
    return payload, status_code


def _wants_html() -> bool:
    """HTML for browsers, JSON for monitors.

    Railway/uptime probes send ``*/*`` and therefore keep receiving JSON.
    """
    fmt = str(request.args.get("format", "")).strip().lower()
    if fmt == "json":
        return False
    if fmt == "html":
        return True
    accept = str(request.headers.get("Accept", ""))
    return "text/html" in accept.lower()


@app.route("/health")
@app.route("/health/json")
def health() -> Any:
    """Unauthenticated health check for Railway / uptime monitors.

    ``/health/json`` and ``/health?format=json`` always return JSON; ``/health``
    returns the HTML status page for browsers.
    """
    payload, status_code = _health_payload()
    if request.path.endswith("/json") or not _wants_html():
        return jsonify(payload), status_code
    return render_template("health.html", h=payload), status_code


@app.route("/assets/<path:filename>")
def serve_assets(filename: str) -> Any:
    """Serve custom logos, icons, and static assets from assets directory."""
    assets_dir = _PKG / "static" / "assets"
    return send_from_directory(str(assets_dir), filename)


def _password_ok(pw: str) -> bool:
    cfg = mongo_db.load_config()
    good = cfg.get("dashboard_password_override") or env_util.dashboard_password()
    return secrets.compare_digest(pw.encode("utf-8"), str(good).encode("utf-8"))


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not session.get("auth"):
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def _safe_next(target: str | None) -> str | None:
    """Only allow same-origin relative redirects (prevents open redirect)."""
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return None
    if not target.startswith("/") or target.startswith("//"):
        return None
    return target


@app.route("/login", methods=["GET", "POST"])
def login() -> Any:
    err = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        try:
            ok = _password_ok(pw)
        except Exception:
            log_exception()
            ok = False
        if ok:
            session["auth"] = True
            session.permanent = True
            nxt = _safe_next(request.args.get("next")) or url_for("dashboard")
            return redirect(nxt)
        err = "Invalid password."
    cfg = mongo_db.load_config()
    theme = cfg.get("dashboard_theme") or {}
    return render_template("login.html", error=err, theme=theme)


def log_exception() -> None:
    logging.getLogger("warrior.web").exception("Request failed")


@app.route("/logout")
def logout() -> Any:
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
@login_required
def dashboard() -> Any:
    cfg = mongo_db.load_config()
    stats = mongo_db.get_stats()
    open_list = mongo_db.list_open_tickets()
    snap = mongo_db.get_bot_snapshot()
    counts = mongo_db.db_counts()
    dd_json = json.dumps(cfg.get("panel_dropdown", {}), indent=2, ensure_ascii=False)
    pb_json = json.dumps(cfg.get("panel_buttons", {}), indent=2, ensure_ascii=False)
    sr_json = json.dumps(cfg.get("support_roles", []), indent=2, ensure_ascii=False)
    cdm_json = json.dumps(cfg.get("close_dm_embed", {}), indent=2, ensure_ascii=False)
    auto_json = json.dumps(cfg.get("automation", {}), indent=2, ensure_ascii=False)
    # Embedded inside <script type="application/json">; a literal "</script>" in user
    # config would otherwise break out of the block and execute as HTML.
    cat_welcomes_json = json.dumps(cfg.get("category_welcomes", {}), ensure_ascii=False).replace(
        "</", "<\\/"
    )
    preview = generate_panel_preview_data(cfg)
    theme = cfg.get("dashboard_theme") or {}
    bot_presence = cfg.get("bot_presence") or {}
    voice_afk = cfg.get("voice_afk") or {}
    closed_embed = cfg.get("closed_embed") or {}
    close_dm_embed = cfg.get("close_dm_embed") or {}
    transcript_dm_embed = cfg.get("transcript_dm_embed") or {}

    # Flatten buttons for GUI manager with row indices
    pb = cfg.get("panel_buttons") or {}
    buttons_flat = []
    for r_idx, row in enumerate(pb.get("rows") or []):
        if isinstance(row, list):
            for b in row:
                if isinstance(b, dict):
                    b_copy = dict(b)
                    b_copy["row_idx"] = r_idx
                    buttons_flat.append(b_copy)

    dropdown_options = (cfg.get("panel_dropdown") or {}).get("options", [])
    if not isinstance(dropdown_options, list):
        dropdown_options = []

    # Most recent first, and never let a malformed row break the page.
    def _opened_key(t: dict[str, Any]) -> str:
        return str(t.get("opened_at") or "")

    open_list = [t for t in open_list if isinstance(t, dict)]
    open_list.sort(key=_opened_key, reverse=True)

    return render_template(
        "dashboard.html",
        cfg=cfg,
        stats=stats,
        open_tickets=open_list,
        guild_id=env_util.guild_id(),
        dd_json=dd_json,
        pb_json=pb_json,
        sr_json=sr_json,
        cdm_json=cdm_json,
        auto_json=auto_json,
        cat_welcomes_json=cat_welcomes_json,
        snap=snap,
        counts=counts,
        preview=preview,
        dropdown_options=dropdown_options,
        buttons_flat=buttons_flat,
        theme=theme,
        bot_presence=bot_presence,
        voice_afk=voice_afk,
        closed_embed=closed_embed,
        close_dm_embed=close_dm_embed,
        transcript_dm_embed=transcript_dm_embed,
    )


# ---------------------------------------------------------------------------
# Core API Endpoints
# ---------------------------------------------------------------------------


@app.get("/api/logs")
@login_required
def api_logs() -> Any:
    lim = _safe_int(request.args.get("limit", "200"), 200)
    return jsonify({"logs": mongo_db.recent_logs(lim)})


@app.get("/api/db")
@login_required
def api_db() -> Any:
    return jsonify({"counts": mongo_db.db_counts()})


@app.get("/api/bot")
@login_required
def api_bot() -> Any:
    return jsonify({"snapshot": mongo_db.get_bot_snapshot()})


@app.get("/api/summary")
@login_required
def api_summary() -> Any:
    return jsonify(
        {
            "stats": mongo_db.get_stats(),
            "open": len(mongo_db.list_open_tickets()),
            "snapshot": mongo_db.get_bot_snapshot(),
            "counts": mongo_db.db_counts(),
        }
    )


@app.get("/api/preview/panel")
@login_required
def api_preview_panel() -> Any:
    cfg = mongo_db.load_config()
    return jsonify({"preview": generate_panel_preview_data(cfg)})


# ---------------------------------------------------------------------------
# Ticket Embed Panel Editor API
# ---------------------------------------------------------------------------


@app.post("/api/panel/save-embed")
@login_required
def api_save_panel_embed() -> Any:
    title = str(request.form.get("panel_title", "WARRIOR TICKET")).strip()[:256]
    desc = str(request.form.get("panel_description", "")).strip()[:4096]
    footer = str(request.form.get("panel_footer", "")).strip()[:2048]
    color = _parse_color(request.form.get("panel_color"), 0xC41E3A)

    thumbnail = str(request.form.get("thumbnail_url", "")).strip()[:500]
    image = str(request.form.get("image_url", "")).strip()[:500]
    author_name = str(request.form.get("author_name", "")).strip()[:256]
    author_icon = str(request.form.get("author_icon_url", "")).strip()[:500]

    def mut(cfg: dict[str, Any]) -> None:
        cfg["panel_title"] = title
        cfg["panel_description"] = desc
        cfg["panel_footer"] = footer
        cfg["panel_color"] = color
        pe = cfg.get("panel_embed") or {}
        pe["thumbnail_url"] = thumbnail
        pe["image_url"] = image
        pe["author_name"] = author_name
        pe["author_icon_url"] = author_icon
        cfg["panel_embed"] = pe

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Ticket Panel Embed updated successfully"})


@app.post("/api/closed-embed/save")
@login_required
def api_save_closed_embed() -> Any:
    title = str(request.form.get("title", "🔒 Ticket Closed")).strip()[:256]
    desc = str(request.form.get("description", "")).strip()[:4096]
    color = _parse_color(request.form.get("color"), 0xC41E3A)

    author_name = str(request.form.get("author_name", "")).strip()[:256]
    author_icon = str(request.form.get("author_icon_url", "")).strip()[:500]
    thumbnail = str(request.form.get("thumbnail_url", "")).strip()[:500]
    image = str(request.form.get("image_url", "")).strip()[:500]
    footer_text = str(request.form.get("footer_text", "Ticket closed & archived")).strip()[:2048]
    footer_icon = str(request.form.get("footer_icon_url", "")).strip()[:500]
    delay_raw = request.form.get("delete_delay_seconds", "5")
    try:
        delay = max(0, min(60, int(delay_raw)))
    except ValueError:
        delay = 5

    def mut(cfg: dict[str, Any]) -> None:
        cfg["closed_embed"] = {
            "title": title,
            "description": desc,
            "color": color,
            "author_name": author_name,
            "author_icon_url": author_icon,
            "thumbnail_url": thumbnail,
            "image_url": image,
            "footer_text": footer_text,
            "footer_icon_url": footer_icon,
            "delete_delay_seconds": delay,
        }

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Ticket Closed Embed settings saved successfully"})


@app.post("/api/settings/closed-dm")
@login_required
def api_save_closed_dm() -> Any:
    enabled = request.form.get("enabled") == "on" or request.form.get("enabled") == "true"
    title = str(request.form.get("title", "🔒 Your Ticket Has Been Closed")).strip()[:256]
    desc = str(request.form.get("description", "")).strip()[:4096]
    color = _parse_color(request.form.get("color"), 0xC41E3A)

    author_name = str(request.form.get("author_name", "")).strip()[:256]
    author_icon = str(request.form.get("author_icon_url", "")).strip()[:500]
    thumbnail = str(request.form.get("thumbnail_url", "")).strip()[:500]
    image = str(request.form.get("image_url", "")).strip()[:500]
    footer_text = str(request.form.get("footer_text", "Warrior Support • Ticket Closed")).strip()[:2048]
    footer_icon = str(request.form.get("footer_icon_url", "")).strip()[:500]

    def mut(cfg: dict[str, Any]) -> None:
        cfg["close_dm_embed"] = {
            "enabled": enabled,
            "title": title,
            "description": desc,
            "color": color,
            "author_name": author_name,
            "author_icon_url": author_icon,
            "thumbnail_url": thumbnail,
            "image_url": image,
            "footer_text": footer_text,
            "footer_icon_url": footer_icon,
        }

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Ticket Closed DM Embed settings saved successfully"})


@app.post("/api/settings/transcript-dm")
@login_required
def api_save_transcript_dm() -> Any:
    enabled = request.form.get("enabled") == "on" or request.form.get("enabled") == "true"
    title = str(request.form.get("title", "📄 Ticket Conversation Transcript")).strip()[:256]
    desc = str(request.form.get("description", "")).strip()[:4096]
    live_title = str(request.form.get("live_title", "📄 Live Ticket Transcript")).strip()[:256]
    live_desc = str(request.form.get("live_description", "")).strip()[:4096]
    color = _parse_color(request.form.get("color"), 0x3B82F6)

    author_name = str(request.form.get("author_name", "")).strip()[:256]
    author_icon = str(request.form.get("author_icon_url", "")).strip()[:500]
    thumbnail = str(request.form.get("thumbnail_url", "")).strip()[:500]
    image = str(request.form.get("image_url", "")).strip()[:500]
    footer_text = str(request.form.get("footer_text", "Warrior Ticket Archives")).strip()[:2048]
    footer_icon = str(request.form.get("footer_icon_url", "")).strip()[:500]

    def mut(cfg: dict[str, Any]) -> None:
        cfg["transcript_dm_embed"] = {
            "enabled": enabled,
            "title": title,
            "description": desc,
            "live_title": live_title,
            "live_description": live_desc,
            "color": color,
            "author_name": author_name,
            "author_icon_url": author_icon,
            "thumbnail_url": thumbnail,
            "image_url": image,
            "footer_text": footer_text,
            "footer_icon_url": footer_icon,
        }

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Transcript DM Embed settings saved successfully"})


@app.post("/api/panel/post-now")
@login_required
def api_post_panel_now() -> Any:
    channel_id = _int_or_none(request.form.get("channel_id"))
    if not channel_id:
        return jsonify({"ok": False, "error": "Channel ID is required"}), 400

    def mut(cfg: dict[str, Any]) -> None:
        cfg["pending_post_panel_channel_id"] = channel_id

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": f"Queued panel publish/update to channel {channel_id}"})


# ---------------------------------------------------------------------------
# Dropdown Menu GUI Management
# ---------------------------------------------------------------------------


@app.get("/api/dropdown")
@login_required
def api_get_dropdown() -> Any:
    cfg = mongo_db.load_config()
    return jsonify({"dropdown": cfg.get("panel_dropdown", {})})


@app.post("/api/dropdown/save-settings")
@login_required
def api_save_dropdown_settings() -> Any:
    enabled = request.form.get("enabled") == "on" or request.form.get("enabled") == "true"
    placeholder = str(request.form.get("placeholder", "Select ticket type…")).strip()[:150]

    def mut(cfg: dict[str, Any]) -> None:
        dd = cfg.get("panel_dropdown") or {}
        dd["enabled"] = enabled
        dd["placeholder"] = placeholder
        cfg["panel_dropdown"] = dd

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Dropdown settings updated"})


@app.post("/api/dropdown/option/add")
@login_required
def api_add_dropdown_option() -> Any:
    opt_id = str(request.form.get("id", "")).strip().lower()
    label = str(request.form.get("label", "")).strip()
    description = str(request.form.get("description", "")).strip()
    emoji = str(request.form.get("emoji", "")).strip() or None
    cat_id = _int_or_none(request.form.get("category_id"))

    if not opt_id or not label:
        return jsonify({"ok": False, "error": "ID and Label are required"}), 400

    def mut(cfg: dict[str, Any]) -> None:
        dd = cfg.get("panel_dropdown") or {}
        opts = list(dd.get("options") or [])
        for opt in opts:
            if opt.get("id") == opt_id:
                raise ValueError("Option ID already exists")
        opts.append({
            "id": opt_id,
            "label": label[:100],
            "description": description[:100],
            "emoji": emoji,
            "category_id": cat_id,
            "paused": False,
        })
        dd["options"] = opts
        cfg["panel_dropdown"] = dd

    try:
        mongo_db.update_config(mut)
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400

    return jsonify({"ok": True, "message": f"Option '{label}' added successfully"})


@app.post("/api/dropdown/option/edit")
@login_required
def api_edit_dropdown_option() -> Any:
    opt_id = str(request.form.get("id", "")).strip().lower()
    label = str(request.form.get("label", "")).strip()
    description = str(request.form.get("description", "")).strip()
    emoji = str(request.form.get("emoji", "")).strip() or None
    cat_id = _int_or_none(request.form.get("category_id"))

    if not opt_id or not label:
        return jsonify({"ok": False, "error": "ID and Label are required"}), 400

    def mut(cfg: dict[str, Any]) -> None:
        dd = cfg.get("panel_dropdown") or {}
        opts = list(dd.get("options") or [])
        found = False
        for opt in opts:
            if opt.get("id") == opt_id:
                opt["label"] = label[:100]
                opt["description"] = description[:100]
                opt["emoji"] = emoji
                opt["category_id"] = cat_id
                found = True
                break
        if not found:
            raise KeyError("Option not found")
        dd["options"] = opts
        cfg["panel_dropdown"] = dd

    try:
        mongo_db.update_config(mut)
    except KeyError:
        return jsonify({"ok": False, "error": "Option not found"}), 404

    return jsonify({"ok": True, "message": f"Option '{opt_id}' updated"})


@app.post("/api/dropdown/option/toggle-pause")
@login_required
def api_toggle_dropdown_option() -> Any:
    opt_id = str(request.form.get("id", "")).strip()

    def mut(cfg: dict[str, Any]) -> None:
        dd = cfg.get("panel_dropdown") or {}
        opts = list(dd.get("options") or [])
        for opt in opts:
            if opt.get("id") == opt_id:
                opt["paused"] = not opt.get("paused", False)
                break
        dd["options"] = opts
        cfg["panel_dropdown"] = dd

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Toggled option status"})


@app.post("/api/dropdown/option/delete")
@login_required
def api_delete_dropdown_option() -> Any:
    opt_id = str(request.form.get("id", "")).strip()

    def mut(cfg: dict[str, Any]) -> None:
        dd = cfg.get("panel_dropdown") or {}
        opts = [o for o in (dd.get("options") or []) if o.get("id") != opt_id]
        dd["options"] = opts
        cfg["panel_dropdown"] = dd

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": f"Deleted option '{opt_id}'"})


@app.post("/api/dropdown/reorder")
@login_required
def api_reorder_dropdown_options() -> Any:
    ids_raw = request.form.get("order", "")
    ordered_ids = [x.strip() for x in ids_raw.split(",") if x.strip()]

    def mut(cfg: dict[str, Any]) -> None:
        dd = cfg.get("panel_dropdown") or {}
        opts = dd.get("options") or []
        lookup = {o.get("id"): o for o in opts if isinstance(o, dict)}
        new_opts = []
        for oid in ordered_ids:
            if oid in lookup:
                new_opts.append(lookup[oid])
        for o in opts:
            if o.get("id") not in ordered_ids:
                new_opts.append(o)
        dd["options"] = new_opts
        cfg["panel_dropdown"] = dd

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Options reordered successfully"})


# ---------------------------------------------------------------------------
# Button GUI Management
# ---------------------------------------------------------------------------


@app.get("/api/buttons")
@login_required
def api_get_buttons() -> Any:
    cfg = mongo_db.load_config()
    return jsonify({"panel_buttons": cfg.get("panel_buttons", {})})


@app.post("/api/buttons/save-settings")
@login_required
def api_save_buttons_settings() -> Any:
    enabled = request.form.get("enabled") == "on" or request.form.get("enabled") == "true"

    def mut(cfg: dict[str, Any]) -> None:
        pb = cfg.get("panel_buttons") or {}
        pb["enabled"] = enabled
        cfg["panel_buttons"] = pb

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Buttons settings updated"})


@app.post("/api/button/add")
@login_required
def api_add_button() -> Any:
    btn_id = str(request.form.get("id", "")).strip().lower()
    label = str(request.form.get("label", "")).strip()
    emoji = str(request.form.get("emoji", "")).strip() or None
    style = str(request.form.get("style", "primary")).strip().lower()
    type_id = str(request.form.get("type_id", btn_id)).strip().lower()
    cat_id = _int_or_none(request.form.get("category_id"))
    row_idx = max(0, min(4, int(request.form.get("row_idx", 0))))

    if not btn_id or not label:
        return jsonify({"ok": False, "error": "ID and Label are required"}), 400

    def mut(cfg: dict[str, Any]) -> None:
        pb = cfg.get("panel_buttons") or {}
        rows = list(pb.get("rows") or [])
        while len(rows) <= row_idx:
            rows.append([])
        for r in rows:
            for b in r:
                if b.get("id") == btn_id:
                    raise ValueError("Button ID already exists")
        if len(rows[row_idx]) >= 5:
            raise ValueError("A Discord action row can have at most 5 buttons")
        rows[row_idx].append({
            "id": btn_id,
            "label": label[:80],
            "emoji": emoji,
            "style": style,
            "type_id": type_id,
            "category_id": cat_id,
            "paused": False,
        })
        pb["rows"] = rows
        cfg["panel_buttons"] = pb

    try:
        mongo_db.update_config(mut)
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400

    return jsonify({"ok": True, "message": f"Button '{label}' created"})


@app.post("/api/button/edit")
@login_required
def api_edit_button() -> Any:
    btn_id = str(request.form.get("id", "")).strip().lower()
    label = str(request.form.get("label", "")).strip()
    emoji = str(request.form.get("emoji", "")).strip() or None
    style = str(request.form.get("style", "primary")).strip().lower()
    type_id = str(request.form.get("type_id", btn_id)).strip().lower()
    cat_id = _int_or_none(request.form.get("category_id"))

    if not btn_id or not label:
        return jsonify({"ok": False, "error": "ID and Label are required"}), 400

    def mut(cfg: dict[str, Any]) -> None:
        pb = cfg.get("panel_buttons") or {}
        rows = list(pb.get("rows") or [])
        found = False
        for r in rows:
            for b in r:
                if b.get("id") == btn_id:
                    b["label"] = label[:80]
                    b["emoji"] = emoji
                    b["style"] = style
                    b["type_id"] = type_id
                    b["category_id"] = cat_id
                    found = True
                    break
        if not found:
            raise KeyError("Button not found")
        pb["rows"] = rows
        cfg["panel_buttons"] = pb

    try:
        mongo_db.update_config(mut)
    except KeyError:
        return jsonify({"ok": False, "error": "Button not found"}), 404

    return jsonify({"ok": True, "message": f"Button '{btn_id}' updated"})


@app.post("/api/button/toggle-pause")
@login_required
def api_toggle_button() -> Any:
    btn_id = str(request.form.get("id", "")).strip()

    def mut(cfg: dict[str, Any]) -> None:
        pb = cfg.get("panel_buttons") or {}
        for r in pb.get("rows") or []:
            for b in r:
                if b.get("id") == btn_id:
                    b["paused"] = not b.get("paused", False)
                    break
        cfg["panel_buttons"] = pb

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": "Toggled button pause status"})


@app.post("/api/button/delete")
@login_required
def api_delete_button() -> Any:
    btn_id = str(request.form.get("id", "")).strip()

    def mut(cfg: dict[str, Any]) -> None:
        pb = cfg.get("panel_buttons") or {}
        new_rows = []
        for r in pb.get("rows") or []:
            kept = [b for b in r if b.get("id") != btn_id]
            if kept:
                new_rows.append(kept)
        pb["rows"] = new_rows
        cfg["panel_buttons"] = pb

    mongo_db.update_config(mut)
    return jsonify({"ok": True, "message": f"Button '{btn_id}' deleted"})


# ---------------------------------------------------------------------------
# Category Welcome Embed Configuration
# ---------------------------------------------------------------------------


@app.get("/api/category-welcomes")
@login_required
def api_get_category_welcomes() -> Any:
    cfg = mongo_db.load_config()
    return jsonify({"category_welcomes": cfg.get("category_welcomes", {})})


@app.post("/api/category-welcome/save")
@login_required
def api_save_category_welcome() -> Any:
    type_id = str(request.form.get("type_id", "")).strip().lower()
    if not type_id:
        return jsonify({"ok": False, "error": "Ticket Type / Category identifier required"}), 400

    title = str(request.form.get("title", "")).strip()[:256]
    desc = str(request.form.get("description", "")).strip()[:4096]
    author_name = str(request.form.get("author_name", "")).strip()[:256]
    author_icon_url = str(request.form.get("author_icon_url", "")).strip()[:500]
    footer_text = str(request.form.get("footer_text", "")).strip()[:2048]
    footer_icon_url = str(request.form.get("footer_icon_url", "")).strip()[:500]
    thumbnail_url = str(request.form.get("thumbnail_url", "")).strip()[:500]
    image_url = str(request.form.get("image_url", "")).strip()[:500]
    color_val = request.form.get("color", "").strip()

    try:
        color = int(color_val) if color_val else 0xC41E3A
    except ValueError:
        color = 0xC41E3A

    mention_roles = _parse_id_list(request.form.get("mention_roles", ""))

    fields_raw = request.form.get("fields_json", "").strip()
    fields = []
    if fields_raw:
        try:
            parsed = json.loads(fields_raw)
            if isinstance(parsed, list):
                for fld in parsed:
                    if isinstance(fld, dict) and fld.get("name") and fld.get("value"):
                        fields.append({
                            "name": str(fld["name"])[:256],
                            "value": str(fld["value"])[:1024],
                            "inline": bool(fld.get("inline", True)),
                        })
        except Exception:
            pass

    welcome_payload = {
        "title": title,
        "description": desc,
        "color": color,
        "author_name": author_name,
        "author_icon_url": author_icon_url,
        "footer_text": footer_text,
        "footer_icon_url": footer_icon_url,
        "thumbnail_url": thumbnail_url,
        "image_url": image_url,
        "mention_roles": mention_roles,
        "fields": fields,
        "show_transcript_button": True,
    }

    mongo_db.save_category_welcome(type_id, welcome_payload)
    return jsonify({"ok": True, "message": f"Welcome message for '{type_id}' saved successfully"})


@app.post("/api/category-welcome/delete")
@login_required
def api_delete_category_welcome() -> Any:
    type_id = str(request.form.get("type_id", "")).strip().lower()
    mongo_db.delete_category_welcome(type_id)
    return jsonify({"ok": True, "message": f"Welcome configuration for '{type_id}' deleted (fallback to global)"})


# ---------------------------------------------------------------------------
# Ticket Limits & Member Reset
# ---------------------------------------------------------------------------


@app.get("/api/member-limit")
@login_required
def api_get_member_limit() -> Any:
    user_id_raw = request.args.get("user_id", "").strip()
    uid = _int_or_none(user_id_raw)
    if not uid:
        return jsonify({"ok": False, "error": "Invalid or missing user ID"}), 400

    usage = mongo_db.get_user_ticket_usage(uid)
    return jsonify({"ok": True, "usage": usage})


@app.post("/api/member-limit/reset")
@login_required
def api_reset_member_limit() -> Any:
    user_id_raw = request.form.get("user_id", "").strip()
    uid = _int_or_none(user_id_raw)
    if not uid:
        return jsonify({"ok": False, "error": "Valid Discord User ID required"}), 400

    admin_label = f"Dashboard Admin (session)"
    res = mongo_db.reset_user_ticket_limit(uid, admin_id=admin_label)
    return jsonify({
        "ok": True,
        "message": f"Ticket limit reset for user {uid}. {res.get('exempt_count', 0)} open ticket(s) are preserved and exempted.",
        "result": res,
    })


# ---------------------------------------------------------------------------
# Automation & Inactivity Settings
# ---------------------------------------------------------------------------


@app.post("/save-automation")
@login_required
def save_automation() -> Any:
    auto_close_enabled = request.form.get("auto_close_enabled") == "on"
    warning_enabled = request.form.get("warning_enabled") == "on"
    ignore_bot_messages = request.form.get("ignore_bot_messages") == "on"
    send_transcript = request.form.get("send_transcript_on_auto_close") == "on"

    try:
        inact_hours = max(0.1, float(request.form.get("inactivity_hours", 5.0)))
    except ValueError:
        inact_hours = 5.0

    try:
        warn_hours = max(0.1, float(request.form.get("warning_hours", 4.0)))
    except ValueError:
        warn_hours = 4.0

    try:
        cooldown_hours = max(0.1, float(request.form.get("warning_cooldown_hours", 2.0)))
    except ValueError:
        cooldown_hours = 2.0

    custom_warning = str(
        request.form.get(
            "custom_warning_message",
            "Hello {user_name}, your ticket {ticket_channel} has been inactive for a while. Please choose whether you would like to close it now or keep it open.",
        )
    ).strip()[:1000]

    custom_close = str(
        request.form.get("custom_close_reason", "Inactivity timeout ({hours} hours without activity)")
    ).strip()[:500]

    overrides_raw = request.form.get("category_overrides_json", "").strip()
    overrides = {}
    if overrides_raw:
        try:
            parsed = json.loads(overrides_raw)
            if isinstance(parsed, dict):
                overrides = parsed
        except Exception:
            pass

    def mut(cfg: dict[str, Any]) -> None:
        cfg["automation"] = {
            "auto_close_enabled": auto_close_enabled,
            "inactivity_hours": inact_hours,
            "warning_enabled": warning_enabled,
            "warning_hours": warn_hours,
            "warning_cooldown_hours": cooldown_hours,
            "custom_warning_message": custom_warning,
            "custom_close_reason": custom_close,
            "send_transcript_on_auto_close": send_transcript,
            "ignore_bot_messages": ignore_bot_messages,
            "category_overrides": overrides,
        }

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Dashboard Settings, Bot Profile & Presence, 24/7 Voice AFK
# ---------------------------------------------------------------------------


@app.post("/api/settings/password")
@login_required
def api_settings_password() -> Any:
    new_pw = str(request.form.get("new_password", "")).strip()
    confirm_pw = str(request.form.get("confirm_password", "")).strip()

    if not new_pw:
        return jsonify({"ok": False, "error": "New password cannot be empty"}), 400
    if new_pw != confirm_pw:
        return jsonify({"ok": False, "error": "Passwords do not match"}), 400

    mongo_db.update_dashboard_password(new_pw)
    return jsonify({"ok": True, "message": "Dashboard password changed successfully"})


@app.post("/api/settings/theme")
@login_required
def api_settings_theme() -> Any:
    accent_color = str(request.form.get("accent_color", "#C41E3A")).strip()
    logo_url = str(request.form.get("custom_logo_url", "/assets/logo.png")).strip()

    mongo_db.update_dashboard_theme(accent_color, logo_url)
    return jsonify({"ok": True, "message": "Dashboard theme updated"})


@app.post("/api/settings/presence")
@login_required
def api_settings_presence() -> Any:
    status = str(request.form.get("status", "online")).strip()
    activity_type = str(request.form.get("activity_type", "watching")).strip()
    activity_name = str(request.form.get("activity_name", "Warrior Tickets ⚔️")).strip()
    streaming_url = str(request.form.get("streaming_url", "")).strip()

    mongo_db.update_bot_presence(status, activity_type, activity_name, streaming_url)
    return jsonify({"ok": True, "message": f"Bot presence updated to {status.upper()} ({activity_type}: {activity_name})"})


@app.post("/api/settings/voice-afk")
@login_required
def api_settings_voice_afk() -> Any:
    enabled = request.form.get("enabled") == "on" or request.form.get("enabled") == "true"
    cid = _int_or_none(request.form.get("channel_id"))
    self_deaf = request.form.get("self_deaf") == "on" or request.form.get("self_deaf") == "true"
    self_mute = request.form.get("self_mute") == "on" or request.form.get("self_mute") == "true"

    mongo_db.update_voice_afk(enabled, cid, self_deaf, self_mute)
    msg = f"24/7 Voice AFK {'enabled' if enabled else 'disabled'} for channel {cid or 'None'}"
    return jsonify({"ok": True, "message": msg})


@app.post("/api/settings/upload-logo")
@login_required
def api_settings_upload_logo() -> Any:
    if "logo_file" not in request.files:
        return jsonify({"ok": False, "error": "No file uploaded"}), 400
    file = request.files["logo_file"]
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "Empty filename"}), 400

    ext = Path(file.filename).suffix.lower()
    if ext not in _ALLOWED_LOGO_EXT:
        return jsonify({"ok": False, "error": f"Unsupported file type: {ext or 'unknown'}"}), 400

    # Save to static/assets/logo.png and assets/logo.png
    dest1 = _PKG / "static" / "assets" / "logo.png"
    dest2 = Path(__file__).resolve().parent.parent / "assets" / "logo.png"
    dest1.parent.mkdir(parents=True, exist_ok=True)
    dest2.parent.mkdir(parents=True, exist_ok=True)

    try:
        file.save(str(dest1))
        # Also copy to root assets
        import shutil

        shutil.copyfile(str(dest1), str(dest2))
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Could not save the logo: {exc}"}), 500

    mongo_db.update_dashboard_theme("#C41E3A", "/assets/logo.png")
    return jsonify({"ok": True, "message": "Custom logo uploaded and set successfully!"})


# ---------------------------------------------------------------------------
# Preserved Settings Endpoints
# ---------------------------------------------------------------------------


@app.post("/save-core")
@login_required
def save_core() -> Any:
    def mut(d: dict) -> None:
        d["log_channel_id"] = _int_or_none(request.form.get("log_channel_id"))
        d["transcript_channel_id"] = _int_or_none(request.form.get("transcript_channel_id"))
        d["max_open_per_user"] = max(1, min(99, _safe_int(request.form.get("max_open_per_user"), 3) or 3))
        d["bot_paused"] = request.form.get("bot_paused") == "on"

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-admin-roles")
@login_required
def save_admin_roles() -> Any:
    ids = _parse_id_list(request.form.get("admin_role_ids", ""))

    def mut(d: dict) -> None:
        d["admin_role_ids"] = ids

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-support-matrix")
@login_required
def save_support_matrix() -> Any:
    raw = request.form.get("support_roles_json", "").strip()
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            raise ValueError("must be list")
        clean: list[dict[str, Any]] = []
        for row in parsed:
            if not isinstance(row, dict):
                continue
            try:
                rid = int(row.get("role_id"))
            except (TypeError, ValueError):
                continue
            cats: list[int] = []
            for x in row.get("category_ids") or []:
                try:
                    cats.append(int(x))
                except (TypeError, ValueError):
                    continue
            clean.append({"role_id": rid, "category_ids": cats})
    except (json.JSONDecodeError, ValueError, TypeError):
        return redirect(url_for("dashboard"))

    def mut(d: dict) -> None:
        d["support_roles"] = clean

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-text")
@login_required
def save_text() -> Any:
    def mut(d: dict) -> None:
        d["panel_title"] = request.form.get("panel_title", "WARRIOR TICKET").strip()[:256]
        d["panel_description"] = request.form.get("panel_description", "").strip()[:4096]
        d["panel_footer"] = request.form.get("panel_footer", "").strip()[:2048]
        d["welcome_title"] = request.form.get("welcome_title", "").strip()[:256]
        d["welcome_body"] = request.form.get("welcome_body", "").strip()[:4096]
        raw = request.form.get("panel_color", "12699610").strip()
        try:
            d["panel_color"] = int(raw)
        except ValueError:
            d["panel_color"] = 0xC41E3A

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-panel-embed")
@login_required
def save_panel_embed() -> Any:
    def mut(d: dict) -> None:
        pe = d.get("panel_embed") if isinstance(d.get("panel_embed"), dict) else {}
        pe["thumbnail_url"] = request.form.get("thumbnail_url", "").strip()[:500]
        pe["image_url"] = request.form.get("image_url", "").strip()[:500]
        pe["author_name"] = request.form.get("author_name", "").strip()[:256]
        pe["author_icon_url"] = request.form.get("author_icon_url", "").strip()[:500]
        d["panel_embed"] = pe

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-dropdown-json")
@login_required
def save_dropdown_json() -> Any:
    raw = request.form.get("panel_dropdown_json", "").strip()
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("object")
    except (json.JSONDecodeError, ValueError):
        return redirect(url_for("dashboard"))

    def mut(d: dict) -> None:
        d["panel_dropdown"] = parsed

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-buttons-json")
@login_required
def save_buttons_json() -> Any:
    raw = request.form.get("panel_buttons_json", "").strip()
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("object")
    except (json.JSONDecodeError, ValueError):
        return redirect(url_for("dashboard"))

    def mut(d: dict) -> None:
        d["panel_buttons"] = parsed

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-close-dm-json")
@login_required
def save_close_dm_json() -> Any:
    raw = request.form.get("close_dm_json", "").strip()
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("object")
    except (json.JSONDecodeError, ValueError):
        return redirect(url_for("dashboard"))

    def mut(d: dict) -> None:
        d["close_dm_embed"] = parsed

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/save-blacklist")
@login_required
def save_blacklist() -> Any:
    ids = _parse_id_list(request.form.get("blacklist_user_ids", ""))

    def mut(d: dict) -> None:
        d["blacklist_user_ids"] = ids

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/queue-panel")
@login_required
def queue_panel() -> Any:
    cid = _int_or_none(request.form.get("post_channel_id"))

    def mut(d: dict) -> None:
        d["pending_post_panel_channel_id"] = cid

    mongo_db.update_config(mut)
    return redirect(url_for("dashboard"))


@app.post("/reset-stats")
@login_required
def reset_stats() -> Any:
    mongo_db.reset_stats()
    return redirect(url_for("dashboard"))


@app.post("/reset-overview-metrics")
@login_required
def reset_overview_metrics() -> Any:
    mongo_db.reset_overview_dashboard_metrics()
    return redirect(url_for("dashboard"))


def _int_or_none(s: str | None) -> int | None:
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _parse_id_list(blob: str) -> list[int]:
    out: list[int] = []
    for part in str(blob or "").replace(",", " ").split():
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out


@app.errorhandler(404)
def _not_found(_e: Any) -> Any:
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Not found"}), 404
    return redirect(url_for("dashboard"))


@app.errorhandler(500)
def _server_error(e: Any) -> Any:
    log_exception()
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Internal server error"}), 500
    return "Internal server error. Check the logs.", 500


@app.errorhandler(413)
def _too_large(_e: Any) -> Any:
    return jsonify({"ok": False, "error": "Uploaded file is too large (max 4 MB)"}), 413


def run_web() -> None:
    host = env_util.dashboard_host()
    port = env_util.dashboard_port()

    # Waitress is a production WSGI server. The Flask development server is not
    # designed for long-running hosted workloads and was part of the instability.
    try:
        from waitress import serve

        logging.getLogger("warrior.web").info("Dashboard listening on http://%s:%s (waitress)", host, port)
        serve(app, host=host, port=port, threads=8, connection_limit=256, channel_timeout=120)
        return
    except ImportError:
        logging.getLogger("warrior.web").warning(
            "waitress is not installed; falling back to the Flask development server. "
            "Run `pip install -r requirements.txt` for production stability."
        )

    app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)
