"""Make the bot appear as an online Mobile or VR client.

Why the previous approach failed
--------------------------------
The first implementation sent a ``client_status`` object inside the presence update
(op 3). That does nothing: Discord derives the platform icon from the **IDENTIFY**
packet (op 2), not from presence updates, and it ignores ``client_status`` for
outgoing presence on bots.

What actually works
-------------------
1. The IDENTIFY ``properties`` field decides the platform. Discord only honours the
   **legacy ``$``-prefixed keys** (``$os`` / ``$browser`` / ``$device`` /
   ``$referrer`` / ``$referring_domain``). discord.py 2.x sends the modern keys
   (``os`` / ``browser`` / ``device``), which never triggers the icon.
2. The platform is resolved when the gateway session starts, so switching between
   Desktop / Mobile / VR requires a **reconnect** so a new IDENTIFY is sent.
3. The presence status must be ``online``. ``idle`` / ``dnd`` override the platform
   icon and make it disappear.

Verified against working community implementations:
* https://github.com/notiku/discord_ios — "Discord iOS" properties for mobile
* https://github.com/Arnoldujr/discord-vr-status — "Discord VR" properties for VR
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from discord.gateway import DiscordWebSocket

log = logging.getLogger("warrior.presence")

# Legacy "$"-prefixed IDENTIFY properties that Discord maps to a platform icon.
PLATFORM_PROPERTIES: dict[str, dict[str, str]] = {
    "mobile": {
        "$os": "",
        "$browser": "Discord iOS",
        "$device": "Discord iOS",
        "$referrer": "",
        "$referring_domain": "",
    },
    "vr": {
        "$os": "",
        "$browser": "Discord VR",
        "$device": "Discord VR",
        "$referrer": "",
        "$referring_domain": "",
    },
}

_desired_platform: Optional[str] = None
_active_platform: Optional[str] = None
_original_identify: Any = None
_installed = False

# Safety net: a platform change forces a reconnect, so a bug must never be able to
# spin the bot through endless reconnects.
_MAX_RECONNECT_REQUESTS = 5
_reconnect_requests = 0


def allow_reconnect_request() -> bool:
    """Return True if another platform reconnect may be requested in this process."""
    global _reconnect_requests
    if _reconnect_requests >= _MAX_RECONNECT_REQUESTS:
        return False
    _reconnect_requests += 1
    return True


def build_properties(platform: Optional[str]) -> Optional[dict[str, str]]:
    """Return a copy of the legacy IDENTIFY properties for a platform, or None."""
    if not platform:
        return None
    props = PLATFORM_PROPERTIES.get(str(platform).strip().lower())
    return dict(props) if props else None


def apply_properties(payload: Any, props: dict[str, str]) -> bool:
    """Inject legacy properties into an IDENTIFY payload. Returns True if modified."""
    try:
        if not isinstance(payload, dict):
            return False
        data = payload.get("d")
        if not isinstance(data, dict):
            return False
        data["properties"] = dict(props)
        return True
    except Exception:
        log.debug("Could not inject IDENTIFY properties", exc_info=True)
        return False


def set_desired_platform(platform: Optional[str]) -> None:
    """Set the platform to use on the next IDENTIFY."""
    global _desired_platform
    normalized = str(platform).strip().lower() if platform else None
    _desired_platform = normalized if normalized in PLATFORM_PROPERTIES else None


def desired_platform() -> Optional[str]:
    return _desired_platform


def active_platform() -> Optional[str]:
    """The platform actually used by the current gateway session."""
    return _active_platform


def install() -> None:
    """Monkey-patch ``DiscordWebSocket.identify`` (idempotent).

    The original ``identify`` is reused so shard, intents and presence handling all
    stay exactly as discord.py built them — only ``properties`` is swapped.
    """
    global _original_identify, _installed
    if _installed:
        return

    _original_identify = DiscordWebSocket.identify

    async def _identify(self: Any) -> None:
        global _active_platform
        platform = _desired_platform
        props = build_properties(platform)

        if props is None:
            _active_platform = None
            return await _original_identify(self)

        original_send = self.send_as_json

        async def _send_as_json(payload: Any) -> Any:
            apply_properties(payload, props)
            return await original_send(payload)

        # Shadow the bound method for the duration of this identify call only.
        self.send_as_json = _send_as_json
        try:
            await _original_identify(self)
            _active_platform = platform
            log.info("IDENTIFY sent with %s client properties.", platform)
        finally:
            try:
                del self.send_as_json
            except AttributeError:
                pass
            except Exception:
                self.send_as_json = original_send

    DiscordWebSocket.identify = _identify  # type: ignore[method-assign]
    _installed = True
    log.debug("Gateway IDENTIFY patch installed.")


def is_installed() -> bool:
    return _installed
