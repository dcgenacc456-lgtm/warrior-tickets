"""Discord client bootstrap, MongoDB config sync, stats snapshot, presence & 24/7 voice AFK."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Optional

import discord
from discord.ext import commands

from bot import env_util
from bot import presence_patch
from shared.defaults import default_config
from shared import mongo_db
from shared.mongo_logging import MongoLogHandler

log = logging.getLogger("warrior.bot")

INTENTS = discord.Intents.default()
INTENTS.guilds = True
INTENTS.members = True
INTENTS.messages = True
INTENTS.message_content = True
INTENTS.voice_states = True

# ---------------------------------------------------------------------------
# Presence status presets
# ---------------------------------------------------------------------------
# The dashboard lets the admin pick a platform preset ("Mobile" / "VR"). These are
# not Discord status values — the bot is simply *online* — the platform icon comes
# from the gateway IDENTIFY properties (see bot/presence_patch.py).
VALID_PRESENCE_STATUSES = {"online", "idle", "dnd", "invisible", "mobile", "vr"}


def parse_discord_status(status_str: str | None) -> discord.Status:
    s = str(status_str or "online").strip().lower()
    if s in ("dnd", "do_not_disturb"):
        return discord.Status.dnd
    if s in ("idle", "afk"):
        return discord.Status.idle
    if s in ("invisible", "offline"):
        return discord.Status.invisible
    # Platform presets must stay online: idle/dnd override the platform icon.
    return discord.Status.online


def presence_platform(status_str: str | None) -> Optional[str]:
    """Return the platform preset for a status value, or None for standard statuses."""
    s = str(status_str or "").strip().lower()
    return s if s in presence_patch.PLATFORM_PROPERTIES else None


def parse_discord_activity(act_type: str | None, name: str | None, url: str | None = None) -> discord.BaseActivity:
    t = str(act_type or "watching").strip().lower()
    act_name = str(name or "Warrior Tickets ⚔️").strip() or "Warrior Tickets ⚔️"
    stream_url = str(url or "").strip() or "https://twitch.tv/discord"

    if t == "playing":
        return discord.Game(name=act_name)
    if t == "watching":
        return discord.Activity(type=discord.ActivityType.watching, name=act_name)
    if t == "listening":
        return discord.Activity(type=discord.ActivityType.listening, name=act_name)
    if t == "streaming":
        return discord.Streaming(name=act_name, url=stream_url)
    if t == "competing":
        return discord.Activity(type=discord.ActivityType.competing, name=act_name)
    if t == "custom":
        return discord.CustomActivity(name=act_name)
    return discord.Activity(type=discord.ActivityType.watching, name=act_name)


class WarriorBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(
            command_prefix=commands.when_mentioned_or("!w "),
            intents=INTENTS,
            help_command=None,
        )
        self._config_cache: dict[str, Any] = default_config()
        self._config_lock = asyncio.Lock()
        self._last_presence_state: dict[str, Any] = {}
        self._last_voice_channel_id: Optional[int] = None
        # Voice reconnect backoff: repeatedly failing to join a voice channel is one of
        # the most common causes of a hosting crash loop.
        self._voice_fail_count = 0
        self._voice_retry_after = 0.0
        # on_ready fires again on every gateway resume/reconnect; registering views
        # more than once per process only churns the view store.
        self._views_registered = False
        # Set when a platform change requires a reconnect so a new IDENTIFY is sent.
        self._reconnect_reason: Optional[str] = None

    async def get_cfg(self) -> dict[str, Any]:
        async with self._config_lock:
            return dict(self._config_cache)

    async def _refresh_config(self) -> None:
        raw = await asyncio.to_thread(mongo_db.load_config)
        raw["guild_id"] = env_util.guild_id()
        async with self._config_lock:
            self._config_cache = raw

    async def setup_hook(self) -> None:
        # A transient MongoDB outage must not abort bot startup (it used to raise here
        # and silently kill the bot thread while the dashboard kept serving 200s).
        for attempt in range(5):
            try:
                await self._refresh_config()
                break
            except Exception:
                log.exception("Initial config load failed (attempt %s/5)", attempt + 1)
                await asyncio.sleep(3 * (attempt + 1))
        else:
            log.error("Starting with default config; MongoDB is unreachable.")

        try:
            await self.load_extension("bot.cogs.tickets")
        except Exception:
            log.exception("Failed to load the tickets cog")
            raise

        gid = env_util.guild_id()
        if gid:
            guild = discord.Object(id=gid)
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            except Exception:
                log.exception("Slash command sync failed")

    async def on_ready(self) -> None:
        user = self.user
        log.info("Logged in as %s (%s)", user, user.id if user else "?")

        # Initial Presence & Voice sync. Clear the cached presence state so the
        # presence is re-sent on this session.
        self._last_presence_state = {}
        cfg = await self.get_cfg()
        await self.apply_presence_from_config(cfg)
        await self.apply_voice_afk_from_config(cfg)

        # The platform icon is fixed by the IDENTIFY that opened this session, so if
        # the admin picked a different platform while we were running, reconnect.
        wanted = presence_platform((cfg.get("bot_presence") or {}).get("status"))
        if wanted != presence_patch.active_platform():
            self.request_reconnect(
                f"switching client platform to {wanted or 'default'}"
            )
            return

        cog = self.get_cog("TicketsCog")
        if cog is not None and hasattr(cog, "register_persistent_views"):
            try:
                await cog.register_persistent_views()  # type: ignore[union-attr]
                self._views_registered = True
            except Exception:
                log.exception("register_persistent_views on_ready")

    def request_reconnect(self, reason: str) -> None:
        """Close the gateway so the supervisor restarts the bot with a new IDENTIFY."""
        if self._reconnect_reason is not None:
            return
        if not presence_patch.allow_reconnect_request():
            log.error(
                "Platform switching requested too many times (%s); keeping the current "
                "client platform for this process.",
                reason,
            )
            return
        self._reconnect_reason = reason
        log.info("Reconnecting: %s", reason)
        asyncio.create_task(self._close_for_reconnect())

    async def _close_for_reconnect(self) -> None:
        try:
            await self.close()
        except Exception:
            log.exception("Error while closing for reconnect")

    async def on_disconnect(self) -> None:
        log.warning("Gateway disconnected; discord.py will attempt to resume.")

    async def on_resumed(self) -> None:
        log.info("Gateway session resumed.")
        # Presence is reset by the gateway on resume, so re-apply it.
        self._last_presence_state = {}
        try:
            cfg = await self.get_cfg()
            await self.apply_presence_from_config(cfg)
        except Exception:
            log.exception("presence re-apply on_resumed")
        # Re-register views after a resume so ticket buttons keep working.
        cog = self.get_cog("TicketsCog")
        if cog is not None and hasattr(cog, "register_persistent_views"):
            try:
                await cog.register_persistent_views()  # type: ignore[union-attr]
            except Exception:
                log.exception("register_persistent_views on_resumed")

    async def on_error(self, event_method: str, *args: Any, **kwargs: Any) -> None:
        # Never let a listener exception escape and kill the process.
        log.exception("Unhandled exception in event %s", event_method)

    async def apply_presence_from_config(self, cfg: dict[str, Any]) -> None:
        try:
            p = cfg.get("bot_presence") or {}
            st = p.get("status", "online")
            act_type = p.get("activity_type", "watching")
            act_name = p.get("activity_name", "Warrior Tickets ⚔️")
            stream_url = p.get("streaming_url", "")

            curr_state = {"status": st, "type": act_type, "name": act_name, "url": stream_url}
            if curr_state == self._last_presence_state:
                return

            status = parse_discord_status(st)
            activity = parse_discord_activity(act_type, act_name, stream_url)
            await self.change_presence(status=status, activity=activity)
            self._last_presence_state = curr_state
            log.info("Updated bot presence: status=%s, activity=%s (%s)", st, act_name, act_type)
        except Exception:
            log.exception("Failed to update bot presence")

    # -----------------------------------------------------------------------
    # Client platform (Mobile / VR)
    # -----------------------------------------------------------------------

    def sync_platform(self, status_value: str | None) -> None:
        """Apply the platform preset selected in the dashboard.

        The platform icon comes from the gateway IDENTIFY packet, so changing it
        needs a reconnect. A status of idle/dnd must not be combined with a
        platform preset because Discord drops the icon in that case.
        """
        wanted = presence_platform(status_value)
        presence_patch.set_desired_platform(wanted)

        active = presence_patch.active_platform()
        if wanted != active:
            self.request_reconnect(
                f"client platform changed from {active or 'default'} to {wanted or 'default'}"
            )

    async def apply_voice_afk_from_config(self, cfg: dict[str, Any]) -> None:
        """24/7 Voice Channel AFK join / maintain / disconnect."""
        try:
            v_cfg = cfg.get("voice_afk") or {}
            enabled = bool(v_cfg.get("enabled", False))
            target_cid = v_cfg.get("channel_id")
            gid = env_util.guild_id()
            if not gid:
                return

            guild = self.get_guild(gid)
            if not guild:
                return

            current_vc = guild.voice_client

            # If disabled or no channel set: disconnect if connected
            if not enabled or not target_cid:
                if current_vc and current_vc.is_connected():
                    await current_vc.disconnect(force=True)
                    log.info("Disconnected from voice channel (AFK disabled)")
                self._last_voice_channel_id = None
                self._voice_fail_count = 0
                self._voice_retry_after = 0.0
                return

            try:
                target_cid_int = int(target_cid)
            except (ValueError, TypeError):
                return

            ch = guild.get_channel(target_cid_int)
            if not isinstance(ch, discord.VoiceChannel):
                return

            # Already connected to the right channel: nothing to do.
            if current_vc and current_vc.is_connected() and current_vc.channel.id == ch.id:
                self._last_voice_channel_id = ch.id
                self._voice_fail_count = 0
                self._voice_retry_after = 0.0
                return

            # Back off instead of hammering a voice server that keeps refusing us.
            now = asyncio.get_running_loop().time()
            if now < self._voice_retry_after:
                return

            self_deaf = bool(v_cfg.get("self_deaf", True))
            self_mute = bool(v_cfg.get("self_mute", False))

            try:
                if current_vc and current_vc.is_connected():
                    await asyncio.wait_for(current_vc.move_to(ch), timeout=20)
                    log.info("Moved 24/7 Voice to channel %s (#%s)", ch.id, ch.name)
                else:
                    await asyncio.wait_for(
                        ch.connect(self_deaf=self_deaf, self_mute=self_mute, reconnect=True),
                        timeout=30,
                    )
                    log.info("Connected to 24/7 Voice Channel %s (#%s)", ch.id, ch.name)
                self._last_voice_channel_id = ch.id
                self._voice_fail_count = 0
                self._voice_retry_after = 0.0
            except Exception as exc:
                self._voice_fail_count += 1
                # 15s, 30s, 60s ... capped at 5 minutes, with jitter.
                delay = min(300, 15 * (2 ** (self._voice_fail_count - 1)))
                self._voice_retry_after = now + delay + random.uniform(0, 5)
                log.warning(
                    "Voice AFK connect failed (%s). Backing off for %.0fs (attempt %s).",
                    exc,
                    delay,
                    self._voice_fail_count,
                )
        except Exception:
            log.exception("Error in apply_voice_afk_from_config")

    async def config_watcher(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self._refresh_config()
                cfg = await self.get_cfg()
                await self.apply_presence_from_config(cfg)
                # Picks up Mobile/VR selections made from the dashboard. This may
                # trigger a reconnect, which ends this loop via bot.close().
                self.sync_platform((cfg.get("bot_presence") or {}).get("status"))
                if self._reconnect_reason:
                    return
                await self.apply_voice_afk_from_config(cfg)
            except Exception:
                log.exception("config refresh/sync failed")
            await asyncio.sleep(5)

    async def stats_snapshot_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                gid = env_util.guild_id()
                g = self.get_guild(gid) if gid else None
                lat = round(self.latency * 1000, 2) if self.latency is not None else None
                open_cnt = len(await asyncio.to_thread(mongo_db.list_open_tickets))

                # Extract bot profile
                bot_u = None
                if self.user:
                    st_val = "online"
                    if hasattr(self, "status") and hasattr(self.status, "value"):
                        st_val = str(self.status.value)
                    elif hasattr(self, "status"):
                        st_val = str(self.status)

                    bot_u = {
                        "name": self.user.name,
                        "discriminator": self.user.discriminator,
                        "id": self.user.id,
                        "avatar_url": self.user.display_avatar.url,
                        "status": st_val,
                        "activity": self.activity.name if self.activity else None,
                        "activity_type": self.activity.type.name if (self.activity and hasattr(self.activity, "type") and hasattr(self.activity.type, "name")) else None,
                        "platform": presence_patch.active_platform(),
                    }

                # Extract voice connection status
                voice_data = {"connected": False}
                if g and g.voice_client and g.voice_client.is_connected():
                    vc = g.voice_client
                    voice_data = {
                        "connected": True,
                        "channel_id": vc.channel.id,
                        "channel_name": vc.channel.name,
                    }

                snap = {
                    "latency_ms": lat,
                    "guild_member_count": g.member_count if g else None,
                    "open_ticket_count": open_cnt,
                    "bot_user": bot_u,
                    "voice_afk": voice_data,
                }
                await asyncio.to_thread(mongo_db.set_bot_snapshot, snap)
            except Exception:
                log.exception("stats_snapshot_loop")
            await asyncio.sleep(15)


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    root_w = logging.getLogger("warrior")
    root_w.setLevel(logging.INFO)
    if not any(isinstance(h, MongoLogHandler) for h in root_w.handlers):
        mh = MongoLogHandler()
        mh.setLevel(logging.INFO)
        root_w.addHandler(mh)


async def _run_bot_once() -> Optional[str]:
    """Run one bot session. Returns the reconnect reason when it closed on purpose."""
    # The IDENTIFY patch must be installed before the gateway connects, and the
    # platform has to be resolved before the first IDENTIFY is sent — otherwise the
    # bot would connect as a desktop client and need a second reconnect.
    presence_patch.install()
    try:
        cfg = await asyncio.to_thread(mongo_db.load_config)
        presence_patch.set_desired_platform(
            presence_platform((cfg.get("bot_presence") or {}).get("status"))
        )
    except Exception:
        log.exception("Could not read the presence platform before connecting")

    bot = WarriorBot()
    asyncio.create_task(bot.config_watcher())
    asyncio.create_task(bot.stats_snapshot_loop())
    await bot.start(env_util.discord_token())
    return bot._reconnect_reason


async def main() -> None:
    """Run the bot with a supervisor.

    Previously a single exception in ``bot.start()`` killed the bot thread while the
    Flask process kept answering health checks, which looked exactly like the bot
    randomly going on/off. The bot is now restarted with backoff; a bad token stops
    the loop instead of hammering Discord.
    """
    _configure_logging()

    attempt = 0
    while True:
        attempt += 1
        try:
            reason = await _run_bot_once()
            if reason:
                # Deliberate reconnect (platform change): come back quickly.
                log.info("Bot closed on purpose (%s). Reconnecting in 2s.", reason)
                await asyncio.sleep(2)
            else:
                log.warning("Bot exited normally. Restarting in 5s.")
                await asyncio.sleep(5)
            attempt = 0
        except discord.LoginFailure as exc:
            log.error("Discord rejected the token: %s. Not retrying.", exc)
            raise
        except discord.PrivilegedIntentsRequired as exc:
            log.error(
                "Privileged gateway intents are not enabled for this bot in the Discord "
                "developer portal (Server Members / Message Content): %s. Not retrying.",
                exc,
            )
            raise
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise
        except Exception:
            delay = min(120, 5 * (2 ** min(attempt - 1, 5))) + random.uniform(0, 3)
            log.exception("Bot crashed (attempt %s). Restarting in %.0fs.", attempt, delay)
            await asyncio.sleep(delay)
