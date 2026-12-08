"""Default configuration and normalization (MongoDB document shape)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

DEFAULT_PANEL_DROPDOWN: dict[str, Any] = {
    "enabled": True,
    "placeholder": "Select ticket type…",
    "options": [
        {
            "id": "support",
            "label": "General Support",
            "description": "Help with general questions",
            "emoji": "⚔️",
            "category_id": None,
            "paused": False,
        },
        {
            "id": "purchase",
            "label": "Purchase / Payment",
            "description": "Billing or orders",
            "emoji": "🛒",
            "category_id": None,
            "paused": False,
        },
        {
            "id": "report",
            "label": "Report",
            "description": "Report a user or issue",
            "emoji": "🛡️",
            "category_id": None,
            "paused": False,
        },
    ],
}

DEFAULT_PANEL_BUTTONS: dict[str, Any] = {
    "enabled": False,
    "rows": [
        [
            {
                "id": "quick",
                "label": "Quick ticket",
                "emoji": None,
                "style": "primary",
                "category_id": None,
                "type_id": "support",
                "paused": False,
            }
        ]
    ],
}

DEFAULT_PANEL_EMBED: dict[str, Any] = {
    "thumbnail_url": "",
    "image_url": "",
    "author_name": "",
    "author_icon_url": "",
}

DEFAULT_CLOSE_DM: dict[str, Any] = {
    "enabled": True,
    "title": "🔒 Your Ticket Has Been Closed",
    "description": "Hello {user_mention}, your ticket **#{ticket_name}** has been closed.\n\n**Category:** {category}\n**Closed By:** {closed_by}\n**Reason:** {reason}\n**Duration:** {duration}\n\nThank you for reaching out to Warrior Support!",
    "color": 0xC41E3A,
    "author_name": "Warrior Ticket System",
    "author_icon_url": "",
    "thumbnail_url": "",
    "image_url": "",
    "footer_text": "Warrior Support • Ticket Closed",
    "footer_icon_url": "",
}

DEFAULT_TRANSCRIPT_DM: dict[str, Any] = {
    "enabled": True,
    "title": "📄 Ticket Conversation Transcript",
    "description": "Here is the conversation transcript for **#{ticket_name}**.\n\n**Category:** {category}\n**Status:** {status}\n**Total Messages:** {total_messages}\n\nThe complete conversation log files (.html & .txt) are attached below for your records.",
    "color": 0x3B82F6,
    "author_name": "Warrior Transcript Service",
    "author_icon_url": "",
    "thumbnail_url": "",
    "image_url": "",
    "footer_text": "Warrior Ticket Archives",
    "footer_icon_url": "",
}

DEFAULT_AUTOMATION: dict[str, Any] = {
    "auto_close_enabled": False,
    "inactivity_hours": 5.0,
    "warning_enabled": True,
    "warning_hours": 4.0,
    "warning_cooldown_hours": 2.0,
    "custom_warning_message": "Hello {user_name}, your ticket {ticket_channel} has been inactive for a while. Please choose whether you would like to close it now or keep it open.",
    "custom_close_reason": "Inactivity timeout ({hours} hours without activity)",
    "send_transcript_on_auto_close": True,
    "ignore_bot_messages": True,
    "category_overrides": {},
}

DEFAULT_TRANSCRIPT_CONFIG: dict[str, Any] = {
    "dm_on_close": True,
    "include_html": True,
    "show_welcome_button": True,
}

DEFAULT_BOT_PRESENCE: dict[str, Any] = {
    "status": "online",
    "activity_type": "watching",
    "activity_name": "Warrior Tickets ⚔️",
    "streaming_url": "",
}

DEFAULT_VOICE_AFK: dict[str, Any] = {
    "enabled": False,
    "channel_id": None,
    "self_deaf": True,
    "self_mute": False,
}

DEFAULT_DASHBOARD_THEME: dict[str, Any] = {
    "accent_color": "#C41E3A",
    "custom_logo_url": "/assets/logo.png",
}

DEFAULT_CLOSED_EMBED: dict[str, Any] = {
    "title": "🔒 Ticket Closed",
    "description": "This ticket #{ticket_name} has been closed by {closed_by}.\n\n**Reason:** {reason}\n**Duration:** {duration}",
    "color": 0xC41E3A,
    "author_name": "Warrior Ticket System",
    "author_icon_url": "",
    "thumbnail_url": "",
    "image_url": "",
    "footer_text": "Ticket closed & archived",
    "footer_icon_url": "",
    "delete_delay_seconds": 5,
}

DEFAULT_CONFIG: dict[str, Any] = {
    "guild_id": None,
    "ticket_category_id": None,
    "log_channel_id": None,
    "transcript_channel_id": None,
    "panel_channel_id": None,
    "panel_message_id": None,
    "max_open_per_user": 3,
    "ticket_counter": 0,
    "blacklist_user_ids": [],
    "panel_title": "WARRIOR TICKET",
    "panel_description": "Choose a category below to open a private support ticket.",
    "panel_color": 0xC41E3A,
    "panel_footer": "Warrior Ticket System",
    "panel_embed": dict(DEFAULT_PANEL_EMBED),
    "panel_dropdown": dict(DEFAULT_PANEL_DROPDOWN),
    "panel_buttons": dict(DEFAULT_PANEL_BUTTONS),
    "welcome_title": "Ticket opened",
    "welcome_body": "Describe your issue; staff will assist shortly.",
    "category_welcomes": {},
    "closed_embed": dict(DEFAULT_CLOSED_EMBED),
    "automation": dict(DEFAULT_AUTOMATION),
    "user_limit_resets": {},
    "transcript_config": dict(DEFAULT_TRANSCRIPT_CONFIG),
    "bot_presence": dict(DEFAULT_BOT_PRESENCE),
    "voice_afk": dict(DEFAULT_VOICE_AFK),
    "dashboard_theme": dict(DEFAULT_DASHBOARD_THEME),
    "dashboard_password_override": None,
    # Legacy (kept for migration / dashboard fallbacks)
    "ticket_types": [],
    "admin_role_ids": [],
    "support_roles": [],
    "support_role_ids": [],
    "staff_role_ids": [],
    "bot_paused": False,
    "pending_post_panel_channel_id": None,
    "close_dm_embed": dict(DEFAULT_CLOSE_DM),
    "transcript_dm_embed": dict(DEFAULT_TRANSCRIPT_DM),
}

DEFAULT_TICKETS: dict[str, Any] = {"open": []}

DEFAULT_STATS: dict[str, Any] = {
    "tickets_created_total": 0,
    "tickets_closed_total": 0,
    "last_activity": None,
}

DEFAULT_BOT_SNAPSHOT: dict[str, Any] = {
    "latency_ms": None,
    "guild_member_count": None,
    "open_ticket_count": None,
    "bot_user": None,
    "voice_afk": None,
    "updated_at": None,
}


def default_config() -> dict[str, Any]:
    return deepcopy(DEFAULT_CONFIG)


def _deep_merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        out = dict(base)
        for k, v in override.items():
            if k in out:
                out[k] = _deep_merge(out[k], v)
            else:
                out[k] = deepcopy(v) if isinstance(v, (dict, list)) else v
        return out
    if isinstance(base, list) and isinstance(override, list):
        return deepcopy(override)
    return deepcopy(override) if override is not None else deepcopy(base)


def normalize_config(data: dict[str, Any] | None) -> dict[str, Any]:
    merged = _deep_merge(default_config(), data if isinstance(data, dict) else {})
    if not merged.get("admin_role_ids") and merged.get("staff_role_ids"):
        merged["admin_role_ids"] = [int(x) for x in merged.get("staff_role_ids", [])]

    dd = merged.get("panel_dropdown")
    if isinstance(dd, dict) and (not dd.get("options")) and merged.get("ticket_types"):
        dd["options"] = deepcopy(merged["ticket_types"])
    if isinstance(dd, dict) and not dd.get("options"):
        dd["options"] = deepcopy(DEFAULT_PANEL_DROPDOWN["options"])

    # Ensure dropdown options have paused flag defaulted
    if isinstance(dd, dict) and isinstance(dd.get("options"), list):
        for opt in dd["options"]:
            if isinstance(opt, dict) and "paused" not in opt:
                opt["paused"] = False

    # Ensure buttons have paused flag defaulted
    pb = merged.get("panel_buttons")
    if not isinstance(pb, dict):
        merged["panel_buttons"] = deepcopy(DEFAULT_PANEL_BUTTONS)
    else:
        for row in pb.get("rows") or []:
            if isinstance(row, list):
                for b in row:
                    if isinstance(b, dict) and "paused" not in b:
                        b["paused"] = False

    if not isinstance(merged.get("panel_embed"), dict):
        merged["panel_embed"] = deepcopy(DEFAULT_PANEL_EMBED)
    if not isinstance(merged.get("close_dm_embed"), dict):
        merged["close_dm_embed"] = deepcopy(DEFAULT_CLOSE_DM)
    else:
        for k, v in DEFAULT_CLOSE_DM.items():
            if k not in merged["close_dm_embed"]:
                merged["close_dm_embed"][k] = deepcopy(v)

    if not isinstance(merged.get("transcript_dm_embed"), dict):
        merged["transcript_dm_embed"] = deepcopy(DEFAULT_TRANSCRIPT_DM)
    else:
        for k, v in DEFAULT_TRANSCRIPT_DM.items():
            if k not in merged["transcript_dm_embed"]:
                merged["transcript_dm_embed"][k] = deepcopy(v)

    if not isinstance(merged.get("closed_embed"), dict):
        merged["closed_embed"] = deepcopy(DEFAULT_CLOSED_EMBED)
    else:
        for k, v in DEFAULT_CLOSED_EMBED.items():
            if k not in merged["closed_embed"]:
                merged["closed_embed"][k] = deepcopy(v)

    if not isinstance(merged.get("automation"), dict):
        merged["automation"] = deepcopy(DEFAULT_AUTOMATION)
    else:
        for k, v in DEFAULT_AUTOMATION.items():
            if k not in merged["automation"]:
                merged["automation"][k] = deepcopy(v)

    if not isinstance(merged.get("category_welcomes"), dict):
        merged["category_welcomes"] = {}
    if not isinstance(merged.get("user_limit_resets"), dict):
        merged["user_limit_resets"] = {}
    if not isinstance(merged.get("transcript_config"), dict):
        merged["transcript_config"] = deepcopy(DEFAULT_TRANSCRIPT_CONFIG)

    if not isinstance(merged.get("bot_presence"), dict):
        merged["bot_presence"] = deepcopy(DEFAULT_BOT_PRESENCE)
    else:
        for k, v in DEFAULT_BOT_PRESENCE.items():
            if k not in merged["bot_presence"]:
                merged["bot_presence"][k] = deepcopy(v)

    if not isinstance(merged.get("voice_afk"), dict):
        merged["voice_afk"] = deepcopy(DEFAULT_VOICE_AFK)
    else:
        for k, v in DEFAULT_VOICE_AFK.items():
            if k not in merged["voice_afk"]:
                merged["voice_afk"][k] = deepcopy(v)

    if not isinstance(merged.get("dashboard_theme"), dict):
        merged["dashboard_theme"] = deepcopy(DEFAULT_DASHBOARD_THEME)
    else:
        for k, v in DEFAULT_DASHBOARD_THEME.items():
            if k not in merged["dashboard_theme"]:
                merged["dashboard_theme"][k] = deepcopy(v)

    if not isinstance(merged.get("support_roles"), list):
        merged["support_roles"] = []
    if merged.get("support_roles") == [] and merged.get("support_role_ids"):
        for rid in merged.get("support_role_ids", []):
            cats = merged.get("ticket_category_id")
            cat_list = [int(cats)] if cats else []
            merged["support_roles"].append({"role_id": int(rid), "category_ids": cat_list})
    return merged
