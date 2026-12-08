"""Ticket system: MongoDB-backed, panel (dropdown + buttons), roles, DM on close, automation & logging.

Reliability notes (why this file looks the way it does):

* Every interaction handler responds to Discord **first** and only then does database
  work. Discord gives a component interaction a 3 second window; the old code ran a
  full open-ticket collection scan before responding, so on a long-running server the
  handler regularly overran the window and Discord showed "This interaction failed".
* Ticket records are cached in memory and refreshed in the background, and lookups fall
  back to an indexed primary-key query instead of scanning the whole collection.
* Persistent views resolve the ticket channel from the *interaction* rather than from the
  view instance. After a bot restart a button whose view was not re-registered can be
  dispatched to another ticket's view instance; resolving from the interaction makes
  that harmless.
* Closing is idempotent per channel so a double click cannot produce two transcripts.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from bot import env_util
from bot.panel_ui import build_panel_embed, build_panel_view, get_dropdown_option, is_valid_http_url
from bot.transcripts import (
    TranscriptDownloadView,
    deliver_dm_transcript,
    deliver_ticket_closed_dm,
    deliver_transcript_dm,
    fetch_ticket_history,
    generate_html_transcript,
    generate_txt_transcript,
)
from shared import mongo_db
from shared.defaults import DEFAULT_STATS, default_config

log = logging.getLogger("warrior.tickets")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_iso(s: str | None) -> datetime:
    if not s:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(str(s))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return datetime.now(timezone.utc)


async def _db_list_open() -> list[dict[str, Any]]:
    return await asyncio.to_thread(mongo_db.list_open_tickets)


async def _db_upsert_ticket(doc: dict[str, Any]) -> None:
    await asyncio.to_thread(mongo_db.upsert_open_ticket, doc)
    _ticket_cache[int(doc["channel_id"])] = dict(doc)


async def _db_delete_ticket(channel_id: int) -> None:
    await asyncio.to_thread(mongo_db.delete_open_ticket, channel_id)
    _ticket_cache.pop(int(channel_id), None)


async def _db_update_ticket(channel_id: int, fields: dict[str, Any]) -> None:
    await asyncio.to_thread(mongo_db.update_open_ticket, channel_id, fields)
    cached = _ticket_cache.get(int(channel_id))
    if cached is not None:
        cached = dict(cached)
        cached.update(fields)
        _ticket_cache[int(channel_id)] = cached


async def _db_bump_stat(key: str, inc: int = 1) -> None:
    def m(d: dict[str, Any]) -> None:
        d[key] = _safe_int(d.get(key), 0) + inc
        d["last_activity"] = _utcnow_iso()

    try:
        await asyncio.to_thread(mongo_db.update_stats, m)
    except Exception:
        log.exception("Failed to update stats key %s", key)


async def _db_cfg_update(mutator: Any) -> dict[str, Any]:
    return await asyncio.to_thread(mongo_db.update_config, mutator)


# ---------------------------------------------------------------------------
# In-memory ticket cache
# ---------------------------------------------------------------------------

_ticket_cache: dict[int, dict[str, Any]] = {}
_cache_ready = False
_closing_channels: set[int] = set()
_tr_cooldowns: dict[int, float] = {}


async def _find_ticket(channel_id: Any) -> Optional[dict[str, Any]]:
    """Return the open ticket record for a channel (cache first, indexed DB fallback)."""
    cid = _safe_int(channel_id, 0)
    if not cid:
        return None
    cached = _ticket_cache.get(cid)
    if cached is not None:
        return dict(cached)
    try:
        doc = await asyncio.to_thread(mongo_db.find_open_ticket, cid)
    except Exception:
        log.exception("Ticket lookup failed for channel %s", cid)
        return None
    if doc:
        _ticket_cache[cid] = dict(doc)
    return doc


async def _refresh_ticket_cache() -> None:
    global _cache_ready
    try:
        rows = await _db_list_open()
        fresh: dict[int, dict[str, Any]] = {}
        for row in rows:
            cid = _safe_int(row.get("channel_id"), 0)
            if cid:
                row["channel_id"] = cid
                fresh[cid] = row
        _ticket_cache.clear()
        _ticket_cache.update(fresh)
        _cache_ready = True
    except Exception:
        log.exception("Ticket cache refresh failed")


async def _get_cfg(client: Any) -> dict[str, Any]:
    """Fetch config from the bot's hot cache, falling back to MongoDB."""
    getter = getattr(client, "get_cfg", None)
    if callable(getter):
        try:
            cfg = await getter()
            if isinstance(cfg, dict):
                return cfg
        except Exception:
            log.exception("get_cfg failed; falling back to MongoDB")
    try:
        return await asyncio.to_thread(mongo_db.load_config)
    except Exception:
        log.exception("load_config fallback failed")
        return default_config()


async def _safe_respond(interaction: discord.Interaction, *args: Any, **kwargs: Any) -> bool:
    """Send the initial interaction response, swallowing expired-token errors."""
    kwargs.setdefault("ephemeral", True)
    try:
        await interaction.response.send_message(*args, **kwargs)
        return True
    except discord.NotFound:
        # 10062 Unknown interaction — the token already expired. Nothing to recover.
        log.warning("Interaction %s expired before a response could be sent.", interaction.id)
        return False
    except discord.HTTPException as exc:
        log.warning("Could not respond to interaction %s: %s", interaction.id, exc)
        return False


async def _safe_followup(interaction: discord.Interaction, *args: Any, **kwargs: Any) -> bool:
    kwargs.setdefault("ephemeral", True)
    try:
        await interaction.followup.send(*args, **kwargs)
        return True
    except (discord.NotFound, discord.HTTPException) as exc:
        log.warning("Follow-up for interaction %s failed: %s", interaction.id, exc)
        return False


async def _safe_defer(interaction: discord.Interaction, *, ephemeral: bool = True) -> bool:
    """Defer immediately so Discord never shows 'This interaction failed'."""
    if interaction.response.is_done():
        return True
    try:
        await interaction.response.defer(ephemeral=ephemeral)
        return True
    except discord.NotFound:
        log.warning("Interaction %s expired before it could be deferred.", interaction.id)
        return False
    except discord.HTTPException as exc:
        log.warning("Could not defer interaction %s: %s", interaction.id, exc)
        return False


def _interaction_channel_id(interaction: discord.Interaction) -> int:
    """Channel the interaction came from (ticket channel for in-ticket buttons)."""
    cid = getattr(interaction, "channel_id", None)
    if cid:
        return _safe_int(cid, 0)
    ch = getattr(interaction, "channel", None)
    return _safe_int(getattr(ch, "id", 0), 0)


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


def _admin_role_ids(cfg: dict[str, Any]) -> list[int]:
    out: list[int] = []
    for x in cfg.get("admin_role_ids") or []:
        rid = _safe_int(x, -1)
        if rid > 0:
            out.append(rid)
    return out


def _support_entries(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in cfg.get("support_roles") or []:
        if not isinstance(row, dict):
            continue
        rid = _safe_int(row.get("role_id"), -1)
        if rid <= 0:
            continue
        cats: list[int] = []
        for c in row.get("category_ids") or []:
            cid = _safe_int(c, -1)
            if cid > 0:
                cats.append(cid)
        out.append({"role_id": rid, "category_ids": cats})
    return out


def _is_discord_admin(member: discord.Member) -> bool:
    try:
        return bool(member.guild_permissions.administrator)
    except Exception:
        return False


def _has_admin_role(member: discord.Member, cfg: dict[str, Any]) -> bool:
    ids = set(_admin_role_ids(cfg))
    if not ids:
        return False
    try:
        return any(r.id in ids for r in member.roles)
    except Exception:
        return False


def _support_matches_ticket(member: discord.Member, ticket: dict[str, Any], cfg: dict[str, Any]) -> bool:
    try:
        member_roles = [r.id for r in member.roles]
    except Exception:
        return False
    pcid = _safe_int(ticket.get("parent_category_id"), 0)
    for entry in _support_entries(cfg):
        if entry["role_id"] not in member_roles:
            continue
        cats = entry.get("category_ids") or []
        # If no specific categories are bound, this role is a global support role!
        if not cats:
            return True
        if pcid and pcid in cats:
            return True
    return False


def can_moderate_ticket(member: discord.Member, ticket: dict[str, Any], cfg: dict[str, Any]) -> bool:
    if member.id == env_util.owner_id():
        return True
    if _is_discord_admin(member):
        return True
    if _has_admin_role(member, cfg):
        return True
    return _support_matches_ticket(member, ticket, cfg)


def _roles_to_ping(cfg: dict[str, Any], parent_category_id: int) -> list[int]:
    ping: set[int] = set(_admin_role_ids(cfg))
    for entry in _support_entries(cfg):
        cats = entry.get("category_ids") or []
        if parent_category_id and parent_category_id in cats:
            ping.add(int(entry["role_id"]))
    return list(ping)


def _apply_support_admin_overwrites(
    guild: discord.Guild,
    overwrites: dict[Any, discord.PermissionOverwrite],
    cfg: dict[str, Any],
    parent_category_id: int,
) -> None:
    for rid in _admin_role_ids(cfg):
        role = guild.get_role(int(rid))
        if role:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
    for entry in _support_entries(cfg):
        cats = entry.get("category_ids") or []
        if parent_category_id and cats and parent_category_id in cats:
            role = guild.get_role(int(entry["role_id"]))
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True
                )


async def send_ticket_log(
    bot: commands.Bot,
    event_type: str,
    title: str,
    description: str,
    color: int = 0xC41E3A,
    fields: list[tuple[str, str, bool]] | None = None,
) -> None:
    """Send rich, professional log embed to configured log channel and write to DB."""
    try:
        cfg = await _get_cfg(bot)
    except Exception:
        cfg = {}
    log_ch_id = _safe_int(cfg.get("log_channel_id"), 0)
    gid = env_util.guild_id()
    guild = bot.get_guild(gid) if gid else None

    # Format Discord Embed
    embed = discord.Embed(
        title=f"<:828044shield:1560824523547344996> {title}",
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    if fields:
        for name, val, inl in fields:
            if val:
                embed.add_field(name=name, value=str(val)[:1024], inline=inl)
    embed.set_footer(text="Warrior Ticket System • Audit Logs")

    # Log to MongoDB off the event loop (this used to block the bot).
    try:
        await asyncio.to_thread(
            mongo_db.insert_log, "INFO", f"[{event_type}] {title} — {description}", "warrior.audit"
        )
    except Exception:
        log.debug("Audit log write failed", exc_info=True)

    if log_ch_id and guild:
        ch = guild.get_channel(log_ch_id)
        if isinstance(ch, discord.TextChannel):
            try:
                await ch.send(embed=embed)
            except Exception as e:
                log.warning("Could not send embed to log channel %s: %s", log_ch_id, e)


# ---------------------------------------------------------------------------
# Modals & Ticket Control Views
# ---------------------------------------------------------------------------


class AddUserModal(discord.ui.Modal, title="Add user to ticket"):
    user_id = discord.ui.TextInput(label="Member user ID", required=True, max_length=22)

    def __init__(self, channel_id: int) -> None:
        super().__init__()
        self.channel_id = _safe_int(channel_id, 0)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member):
            return await _safe_respond(interaction, "Member only.")
        ch = interaction.guild.get_channel(self.channel_id) if interaction.guild else None
        if not isinstance(ch, discord.TextChannel):
            return await _safe_respond(interaction, "Channel missing.")
        t = await _find_ticket(self.channel_id)
        if not t:
            return await _safe_respond(interaction, "Not a ticket.")
        cfg = await _get_cfg(interaction.client)
        if not can_moderate_ticket(interaction.user, t, cfg):
            return await _safe_respond(interaction, "Not allowed.")
        raw = str(self.user_id.value).strip()
        uid = _safe_int(raw, 0)
        if not uid:
            return await _safe_respond(interaction, "Invalid user ID.")
        member = interaction.guild.get_member(uid) if interaction.guild else None
        if member is None:
            return await _safe_respond(interaction, "Member not in this server.")
        try:
            await ch.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
        except discord.HTTPException as exc:
            return await _safe_respond(interaction, f"Could not add member: {exc}")
        await _safe_respond(interaction, f"Added {member.mention}.")
        try:
            await ch.send(f"{member.mention} was added to this ticket by {interaction.user.mention}.")
        except discord.HTTPException:
            log.warning("Could not announce added member in %s", ch.id)


class CloseTicketModal(discord.ui.Modal, title="Close ticket"):
    reason = discord.ui.TextInput(
        label="Reason (optional)",
        required=False,
        max_length=500,
        style=discord.TextStyle.paragraph,
    )

    def __init__(self, channel_id: int) -> None:
        super().__init__()
        self.channel_id = _safe_int(channel_id, 0)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cid = self.channel_id or _interaction_channel_id(interaction)
        ch = interaction.guild.get_channel(cid) if interaction.guild else None
        if not isinstance(ch, discord.TextChannel):
            return await _safe_respond(interaction, "Channel missing.")
        reason = str(self.reason.value).strip() or "No reason provided."
        cog = interaction.client.get_cog("TicketsCog")
        if isinstance(cog, TicketsCog):
            await cog._finalize_close(interaction, ch, reason, send_dm=True)
        else:
            await _safe_respond(interaction, "Bot error: cog missing.")


class TicketControlView(discord.ui.View):
    def __init__(self, channel_id: int = 0) -> None:
        super().__init__(timeout=None)
        self.channel_id = _safe_int(channel_id, 0)

    # NOTE: custom_ids are intentionally unchanged so buttons on messages that were
    # posted before this fix keep working.
    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, emoji="<:Lock:1491457363759075440>", custom_id="warrior_btn_close")
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.guild:
            return await _safe_respond(interaction, "Use in server.")

        # Resolve from the interaction: after a restart a stale view instance can be
        # dispatched here, and the old code would then look up the wrong channel.
        cid = _interaction_channel_id(interaction) or self.channel_id
        t = await _find_ticket(cid)
        if not t:
            return await _safe_respond(interaction, "Not linked as an open ticket.")
        cfg = await _get_cfg(interaction.client)
        if not can_moderate_ticket(interaction.user, t, cfg):
            return await _safe_respond(
                interaction,
                "<:28120seniormoderatorroleicon:1560824239152562266> ``Only Ticket Admins and Support staff can close this ticket.``",
            )
        # send_modal must be the *first* response, so it cannot be preceded by a defer.
        # Everything above is now cache/index backed and returns in milliseconds.
        try:
            await interaction.response.send_modal(CloseTicketModal(cid))
        except discord.NotFound:
            log.warning("Close button interaction %s expired before the modal could open.", interaction.id)
        except discord.HTTPException as exc:
            log.warning("Could not open close modal: %s", exc)

    @discord.ui.button(label="Claim", style=discord.ButtonStyle.secondary, emoji="<:50269phonecontactids:1560824183024386068>", custom_id="warrior_btn_claim")
    async def claim_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.guild:
            return await _safe_respond(interaction, "Use this inside the server.")

        # Respond first, then do the work.
        await _safe_defer(interaction, ephemeral=False)

        cid = _interaction_channel_id(interaction) or self.channel_id
        ch = interaction.guild.get_channel(cid) if interaction.guild else None
        if not isinstance(ch, discord.TextChannel):
            return await _safe_followup(interaction, "Channel missing.")
        cfg = await _get_cfg(interaction.client)
        member = interaction.user
        t = await _find_ticket(cid)
        if not t:
            return await _safe_followup(interaction, "Ticket record not found.")
        if not can_moderate_ticket(member, t, cfg):
            return await _safe_followup(
                interaction,
                "<:28120seniormoderatorroleicon:1560824239152562266> ``Only Ticket Admins and Support staff can close this ticket.``",
            )
        try:
            await ch.set_permissions(member, read_messages=True, send_messages=True)
        except discord.HTTPException as exc:
            return await _safe_followup(interaction, f"Could not claim this ticket: {exc}")
        await _db_update_ticket(cid, {"claimed_by": member.id})
        emb = discord.Embed(
            title="Ticket claimed",
            description=f"Claimed by {member.mention}",
            color=0x3B82F6,
        )
        await _safe_followup(interaction, embed=emb, ephemeral=False)
        try:
            await ch.send(embed=emb)
        except discord.HTTPException:
            log.warning("Could not announce claim in %s", ch.id)
        await send_ticket_log(
            interaction.client,
            "TICKET_CLAIMED",
            "Ticket Claimed",
            f"Ticket {ch.mention} was claimed by {member.mention}",
            color=0x3B82F6,
            fields=[
                ("Ticket", ch.name, True),
                ("Staff Member", f"{member} ({member.id})", True),
            ],
        )

    @discord.ui.button(label="Add user", style=discord.ButtonStyle.secondary, emoji="<:Invite_member10:1560823875917320314>", custom_id="warrior_btn_add")
    async def add_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.guild:
            return await _safe_respond(interaction, "Use in server.")
        cid = _interaction_channel_id(interaction) or self.channel_id
        t = await _find_ticket(cid)
        if not t:
            return await _safe_respond(interaction, "Not a ticket.")
        cfg = await _get_cfg(interaction.client)
        if not can_moderate_ticket(interaction.user, t, cfg):
            return await _safe_respond(
                interaction,
                "<:28120seniormoderatorroleicon:1560824239152562266> ``Only Ticket Admins and Support staff can close this ticket.``",
            )
        try:
            await interaction.response.send_modal(AddUserModal(cid))
        except discord.NotFound:
            log.warning("Add-user interaction %s expired before the modal could open.", interaction.id)
        except discord.HTTPException as exc:
            log.warning("Could not open add-user modal: %s", exc)

    @discord.ui.button(label="Transcript", style=discord.ButtonStyle.secondary, emoji="<:name_tag6:1560823894074597529>", custom_id="warrior_btn_tr")
    async def tr_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Generate latest transcript and send it directly and privately to user DM."""
        if not isinstance(interaction.user, discord.Member) or not interaction.guild:
            return await _safe_respond(interaction, "Member only.")

        cid = _interaction_channel_id(interaction) or self.channel_id
        ch = interaction.guild.get_channel(cid) if interaction.guild else None
        if not isinstance(ch, discord.TextChannel):
            return await _safe_respond(interaction, "Channel missing.")
        member = interaction.user

        t = await _find_ticket(cid)
        if not t:
            return await _safe_respond(interaction, "Ticket record not found.")

        cfg = await _get_cfg(interaction.client)
        is_opener = _safe_int(t.get("user_id"), 0) == member.id
        is_staff = can_moderate_ticket(member, t, cfg)
        if not (is_opener or is_staff):
            return await _safe_respond(interaction, "Only the ticket opener or staff can request transcripts.")

        # Rate limiting to prevent duplicate jobs
        now = time.time()
        last_req = _tr_cooldowns.get(ch.id, 0)
        if now - last_req < 20:
            rem = int(20 - (now - last_req))
            return await _safe_respond(interaction, f"Please wait {rem}s before requesting another transcript.")
        _tr_cooldowns[ch.id] = now

        # Defer before the (potentially long) history fetch.
        if not await _safe_defer(interaction, ephemeral=True):
            return

        msgs = await fetch_ticket_history(ch)
        meta = {
            "category_type": t.get("type_id", "General"),
            "opened_at": t.get("opened_at", "—"),
            "closed_at": "In Progress (Live Request)",
            "reason": f"Live transcript requested by {member}",
            "requested_by": str(member),
            "total_messages": len(msgs),
        }
        html_content = generate_html_transcript(ch, msgs, meta)
        txt_content = generate_txt_transcript(ch, msgs, meta)

        dm_delivered = await deliver_transcript_dm(
            interaction.client,
            member.id,
            ch,
            meta,
            html_content,
            txt_content,
            cfg=cfg,
            is_live_request=True,
        )

        tid = _safe_int(cfg.get("transcript_channel_id") or cfg.get("log_channel_id"), 0)
        if tid and interaction.guild:
            dest = interaction.guild.get_channel(tid)
            if isinstance(dest, discord.TextChannel):
                f_html = discord.File(io.BytesIO(html_content.encode("utf-8")), filename=f"{ch.name}-live.html")
                f_txt = discord.File(io.BytesIO(txt_content.encode("utf-8")), filename=f"{ch.name}-live.txt")
                try:
                    await dest.send(
                        f"<:name_tag6:1560823894074597529> Live transcript requested for `#{ch.name}` by {member.mention}:",
                        files=[f_html, f_txt],
                    )
                except discord.HTTPException as exc:
                    log.warning("Could not upload live transcript to %s: %s", tid, exc)

        if dm_delivered:
            await _safe_followup(
                interaction,
                "<a:Tick:1491453476469735555> ``The latest transcript has been sent directly to your Direct Messages.``",
            )
        else:
            await _safe_followup(
                interaction,
                "<a:info:1560823873014865920> ``Could not send the transcript to your DMs (Direct Messages may be disabled or blocked).`` "
                "``Staff can view it in the server transcript log.``",
            )

        await send_ticket_log(
            interaction.client,
            "TRANSCRIPT_GENERATED",
            "Transcript Requested",
            f"Transcript generated for ticket {ch.mention} by {member.mention}",
            color=0x6366F1,
            fields=[
                ("Ticket", ch.name, True),
                ("Requested By", f"{member} ({member.id})", True),
                ("DM Delivery", "Success" if dm_delivered else "Failed (DMs Closed)", True),
            ],
        )


# ---------------------------------------------------------------------------
# Persistent Inactivity Warning DM View
# ---------------------------------------------------------------------------


class DMInactivityView(discord.ui.View):
    """Persistent view sent in DMs for inactivity alerts with Close Now & Stay Open buttons."""

    def __init__(self, channel_id: int | None = None) -> None:
        super().__init__(timeout=None)
        self.channel_id = _safe_int(channel_id, 0) or None

    @discord.ui.button(
        label="Close Now",
        style=discord.ButtonStyle.secondary,
        emoji="<:Lock:1491457363759075440>",
        custom_id="warrior_dm_act:close",
    )
    async def close_now_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._handle_dm_action(interaction, action="close")

    @discord.ui.button(
        label="Stay Open",
        style=discord.ButtonStyle.secondary,
        emoji="<:lock:1560823881797861377>",
        custom_id="warrior_dm_act:stay",
    )
    async def stay_open_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._handle_dm_action(interaction, action="stay")

    async def _handle_dm_action(self, interaction: discord.Interaction, action: str) -> None:
        user_id = interaction.user.id
        try:
            user_tickets = await asyncio.to_thread(mongo_db.list_open_tickets_for_user, user_id)
        except Exception:
            log.exception("Could not load tickets for DM action (user %s)", user_id)
            return await _safe_respond(interaction, "Could not look up your tickets right now. Please try again.")

        if not user_tickets:
            return await _safe_respond(
                interaction,
                "No open tickets found associated with your account.",
            )

        # Pick the ticket this DM refers to. The persistent view instance may have
        # been re-created after a restart (so self.channel_id can be None), therefore
        # prefer the ticket that actually has a pending warning.
        target = user_tickets[0]
        if self.channel_id:
            for t in user_tickets:
                if _safe_int(t.get("channel_id"), 0) == self.channel_id:
                    target = t
                    break
        else:
            warned = [t for t in user_tickets if t.get("warning_sent_at")]
            pool = warned or user_tickets
            target = max(pool, key=lambda t: str(t.get("warning_sent_at") or t.get("last_activity_at") or ""))

        cid = _safe_int(target.get("channel_id"), 0)
        gid = env_util.guild_id()
        guild = interaction.client.get_guild(gid)
        ch = guild.get_channel(cid) if guild else None

        if not isinstance(ch, discord.TextChannel):
            await _db_delete_ticket(cid)
            return await _safe_respond(
                interaction,
                "This ticket channel no longer exists.",
            )

        cog = interaction.client.get_cog("TicketsCog")

        if action == "close":
            await _safe_respond(interaction, "Closing your ticket now. A transcript will be delivered if available.")
            if isinstance(cog, TicketsCog):
                await cog._finalize_close(
                    None,
                    ch,
                    reason="User-requested closure via inactivity alert",
                    closer_label=f"{interaction.user} (Inactivity DM)",
                    send_dm=True,
                )
            await send_ticket_log(
                interaction.client,
                "USER_CLOSE_NOW",
                "User Requested Inactivity Closure",
                f"User {interaction.user.mention} clicked **Close Now** in their inactivity DM.",
                color=0xE11D48,
                fields=[
                    ("Ticket", ch.name, True),
                    ("User", f"{interaction.user} ({interaction.user.id})", True),
                ],
            )
        elif action == "stay":
            cfg = await _get_cfg(interaction.client)
            auto_cfg = cfg.get("automation") or {}
            cooldown_h = float(auto_cfg.get("warning_cooldown_hours", 2.0) or 2.0)
            await asyncio.to_thread(mongo_db.record_ticket_stay_open, cid, cooldown_h * 3600.0)
            await _db_update_ticket(cid, {"warning_sent_at": None})

            await _safe_respond(
                interaction,
                f"<a:Verify:1560825208833577081> Your ticket **#{ch.name}** will remain open! The inactivity timer has been reset.",
            )
            try:
                await ch.send(f"<a:info:1560823873014865920> **Inactivity Update:** {interaction.user.mention} confirmed in their DM that this ticket should remain open.")
            except discord.HTTPException:
                log.warning("Could not announce stay-open in %s", ch.id)
            await send_ticket_log(
                interaction.client,
                "USER_KEEP_OPEN",
                "Ticket Kept Open by User",
                f"User {interaction.user.mention} clicked **Stay Open** in their inactivity DM.",
                color=0x14B8A6,
                fields=[
                    ("Ticket", ch.name, True),
                    ("User", f"{interaction.user} ({interaction.user.id})", True),
                    ("Cooldown", f"{cooldown_h} hour(s)", True),
                ],
            )


# ---------------------------------------------------------------------------
# Cog Implementation
# ---------------------------------------------------------------------------


class TicketsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._automation_task: asyncio.Task | None = None
        self._cache_task: asyncio.Task | None = None
        self._heal_task: asyncio.Task | None = None
        self._opening_users: set[int] = set()

    async def cog_load(self) -> None:
        asyncio.create_task(self._dashboard_worker())
        self._automation_task = asyncio.create_task(self._inactivity_automation_loop())
        self._cache_task = asyncio.create_task(self._ticket_cache_loop())
        self._heal_task = asyncio.create_task(self._persistent_view_healer())

    async def cog_unload(self) -> None:
        for task in (self._automation_task, self._cache_task, self._heal_task):
            if task:
                task.cancel()

    # -----------------------------------------------------------------------
    # Background loops
    # -----------------------------------------------------------------------

    async def _ticket_cache_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await _refresh_ticket_cache()
            except Exception:
                log.exception("ticket cache loop")
            await asyncio.sleep(10)

    async def _persistent_view_healer(self) -> None:
        """Re-register persistent views periodically.

        Tickets opened while the bot was restarting (or whose control message was
        reposted) can end up without a registered view, which makes their buttons
        silently fail. Re-registering on a timer heals that without a restart.
        """
        await self.bot.wait_until_ready()
        # Give the guild cache a moment to populate after a reconnect.
        await asyncio.sleep(20)
        while not self.bot.is_closed():
            try:
                await self.register_persistent_views()
            except Exception:
                log.exception("persistent view healer")
            await asyncio.sleep(300)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Track ticket activity on qualifying messages."""
        if not message.guild or message.guild.id != env_util.guild_id():
            return
        cid = message.channel.id

        # Cheap rejection path: once the cache is warm, non-ticket channels never
        # touch MongoDB. This used to be a full collection scan per message.
        if _cache_ready:
            if cid not in _ticket_cache:
                return
        else:
            if not await _find_ticket(cid):
                return

        try:
            cfg = await self.bot.get_cfg()
        except Exception:
            return
        auto_cfg = cfg.get("automation") or {}
        if message.author.bot and auto_cfg.get("ignore_bot_messages", True):
            return

        # Update last activity in MongoDB
        try:
            await asyncio.to_thread(mongo_db.update_ticket_activity, cid, message.author.id)
        except Exception:
            log.debug("activity update failed for %s", cid, exc_info=True)
            return
        cached = _ticket_cache.get(cid)
        if cached is not None:
            updated = dict(cached)
            updated["last_activity_at"] = _utcnow_iso()
            updated["last_message_by"] = message.author.id
            updated["warning_sent_at"] = None
            _ticket_cache[cid] = updated

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.guild.id != env_util.guild_id():
            return
        try:
            tickets = await _db_list_open()
        except Exception:
            log.exception("on_member_remove ticket load failed")
            return
        for t in tickets:
            if _safe_int(t.get("user_id"), 0) != member.id:
                continue
            ch = member.guild.get_channel(_safe_int(t.get("channel_id"), 0))
            if isinstance(ch, discord.TextChannel):
                try:
                    await self._finalize_close(
                        None,
                        ch,
                        "Member left the server",
                        closer_label="System",
                        send_dm=False,
                    )
                except Exception:
                    log.exception("auto-close on leave failed for %s", ch.id)

    # -----------------------------------------------------------------------
    # Inactivity Automation Background Worker
    # -----------------------------------------------------------------------

    async def _inactivity_automation_loop(self) -> None:
        """Periodically evaluate tickets for inactivity warnings and auto-closure."""
        await self.bot.wait_until_ready()
        log.info("Inactivity automation loop started.")
        while not self.bot.is_closed():
            try:
                await self._evaluate_ticket_inactivity()
            except Exception:
                log.exception("Error in _evaluate_ticket_inactivity")
            await asyncio.sleep(40)

    async def _evaluate_ticket_inactivity(self) -> None:
        cfg = await self.bot.get_cfg()
        auto_cfg = cfg.get("automation") or {}
        global_close_enabled = bool(auto_cfg.get("auto_close_enabled", False))
        global_warning_enabled = bool(auto_cfg.get("warning_enabled", True))
        global_inact_hours = _safe_float(auto_cfg.get("inactivity_hours"), 5.0)
        global_warn_hours = _safe_float(auto_cfg.get("warning_hours"), 4.0)
        overrides = auto_cfg.get("category_overrides")
        if not isinstance(overrides, dict):
            overrides = {}

        tickets = await _db_list_open()
        now = datetime.now(timezone.utc)
        gid = env_util.guild_id()
        guild = self.bot.get_guild(gid)
        if not guild:
            return

        for t in tickets:
            cid = _safe_int(t.get("channel_id"), 0)
            if not cid:
                continue
            ch = guild.get_channel(cid)
            if not isinstance(ch, discord.TextChannel):
                # Channel deleted externally; clean up record
                await _db_delete_ticket(cid)
                continue

            # Check stay_open_until deadline
            stay_until_str = t.get("stay_open_until")
            if stay_until_str:
                stay_until = _parse_iso(stay_until_str)
                if now < stay_until:
                    # User requested to keep open; skip automation checks until cooldown passes
                    continue

            # Resolve category-specific settings
            type_id = str(t.get("type_id", ""))
            cat_override = overrides.get(type_id) or overrides.get(str(t.get("parent_category_id", ""))) or {}
            if not isinstance(cat_override, dict):
                cat_override = {}

            auto_close_enabled = bool(cat_override.get("auto_close_enabled", global_close_enabled))
            warning_enabled = bool(cat_override.get("warning_enabled", global_warning_enabled))
            inact_hours = _safe_float(cat_override.get("inactivity_hours"), global_inact_hours)
            warn_hours = _safe_float(cat_override.get("warning_hours"), global_warn_hours)

            last_act = _parse_iso(t.get("last_activity_at") or t.get("opened_at"))
            elapsed_seconds = (now - last_act).total_seconds()
            elapsed_hours = elapsed_seconds / 3600.0

            # 1. Evaluate Warning
            warning_sent_at = t.get("warning_sent_at")
            if warning_enabled and not warning_sent_at and elapsed_hours >= warn_hours:
                opener_id = _safe_int(t.get("user_id"), 0)
                if not opener_id:
                    continue
                try:
                    user = self.bot.get_user(opener_id) or await self.bot.fetch_user(opener_id)
                except Exception:
                    user = None

                if user:
                    custom_msg = str(
                        auto_cfg.get(
                            "custom_warning_message",
                            "Hello {user_name}, your ticket {ticket_channel} has been inactive for a while. "
                            "Please choose whether you would like to close it now or keep it open.",
                        )
                    )
                    formatted_msg = custom_msg.replace("{user_name}", user.name)
                    formatted_msg = formatted_msg.replace("{ticket_channel}", ch.mention)
                    formatted_msg = formatted_msg.replace("{ticket_name}", ch.name)
                    formatted_msg = formatted_msg.replace("{category_name}", type_id)

                    warn_emb = discord.Embed(
                        title="<a:warning_animated:1560823948730703972> Ticket Inactivity Alert",
                        description=formatted_msg,
                        color=0xF59E0B,
                    )
                    warn_emb.add_field(name="Ticket", value=ch.name, inline=True)
                    warn_emb.add_field(name="Type", value=type_id, inline=True)
                    warn_emb.add_field(name="Inactive For", value=f"{round(elapsed_hours, 1)} hour(s)", inline=True)
                    warn_emb.set_footer(text="Warrior Ticket System • Please select an action below")

                    dm_view = DMInactivityView(ch.id)
                    try:
                        await user.send(embed=warn_emb, view=dm_view)
                        await asyncio.to_thread(mongo_db.record_ticket_warning, ch.id)
                        await _db_update_ticket(ch.id, {"warning_sent_at": _utcnow_iso()})
                        await send_ticket_log(
                            self.bot,
                            "INACTIVITY_WARNING_SENT",
                            "Inactivity Warning Sent",
                            f"Inactivity warning DM sent to {user.mention} for ticket {ch.mention}.",
                            color=0xF59E0B,
                            fields=[
                                ("Ticket", ch.name, True),
                                ("User", f"{user} ({user.id})", True),
                                ("Inactive Time", f"{round(elapsed_hours, 1)} hrs", True),
                            ],
                        )
                    except discord.Forbidden:
                        log.warning("Could not deliver inactivity warning DM to %s (DMs blocked)", opener_id)
                        await asyncio.to_thread(mongo_db.record_ticket_warning, ch.id)
                        await _db_update_ticket(ch.id, {"warning_sent_at": _utcnow_iso()})
                    except Exception as e:
                        log.warning("Error delivering inactivity warning: %s", e)

            # 2. Evaluate Automatic Closure
            if auto_close_enabled and elapsed_hours >= inact_hours:
                reason_tpl = str(
                    auto_cfg.get("custom_close_reason", "Inactivity timeout ({hours} hours with no activity)")
                )
                close_reason = reason_tpl.replace("{hours}", str(round(inact_hours, 1)))

                await self._finalize_close(
                    None,
                    ch,
                    reason=close_reason,
                    closer_label="Automatic Inactivity Closure",
                    send_dm=bool(auto_cfg.get("send_transcript_on_auto_close", True)),
                    is_auto_close=True,
                )

    # -----------------------------------------------------------------------
    # Ticket Opening & Panel Posting
    # -----------------------------------------------------------------------

    async def panel_open(
        self,
        interaction: discord.Interaction,
        type_id: str,
        *,
        source: str,
        category_id_override: int | None,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await _safe_respond(interaction, "Use this in the server.")
        cfg = await _get_cfg(self.bot)
        if cfg.get("bot_paused"):
            return await _safe_respond(interaction, "Ticketing is paused from the dashboard.")
        blacklist = {_safe_int(x, -1) for x in (cfg.get("blacklist_user_ids") or [])}
        if interaction.user.id in blacklist:
            return await _safe_respond(interaction, "You cannot open tickets.")
        await self.open_ticket(interaction, type_id, category_id_override=category_id_override)

    async def _dashboard_worker(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                cfg = await asyncio.to_thread(mongo_db.load_config)
                pending = cfg.get("pending_post_panel_channel_id")
                if pending:
                    guild = self.bot.get_guild(env_util.guild_id())
                    ch = guild.get_channel(_safe_int(pending, 0)) if guild else None
                    if isinstance(ch, discord.TextChannel):
                        cfg_live = await self.bot.get_cfg()
                        msg = await self._post_panel_message(ch, cfg_live)

                        def save_panel(d: dict) -> None:
                            d["panel_channel_id"] = ch.id
                            d["panel_message_id"] = msg.id
                            d["pending_post_panel_channel_id"] = None

                        await _db_cfg_update(save_panel)
                        log.info("Posted ticket panel from dashboard to channel %s", ch.id)
                    else:

                        def clear_bad(d: dict) -> None:
                            d["pending_post_panel_channel_id"] = None

                        await _db_cfg_update(clear_bad)
            except Exception:
                log.exception("dashboard_worker")
            await asyncio.sleep(3)

    async def _post_panel_message(self, channel: discord.TextChannel, cfg: dict[str, Any]) -> discord.Message:
        embed = build_panel_embed(cfg)
        view = build_panel_view(cfg, self.panel_open)
        if len(view.children) == 0:
            return await channel.send(embed=embed)
        msg = await channel.send(embed=embed, view=view)
        self.bot.add_view(view, message_id=msg.id)
        return msg

    async def register_persistent_views(self) -> None:
        # Register global persistent views
        self.bot.add_view(DMInactivityView())
        self.bot.add_view(TranscriptDownloadView(0))

        # Register open ticket control views. Tickets without a stored control message
        # id are registered by custom_id so their buttons still resolve; the handlers
        # read the channel from the interaction, so this is safe.
        registered = 0
        for t in await _db_list_open():
            cid = _safe_int(t.get("channel_id"), 0)
            mid = _safe_int(t.get("control_message_id"), 0)
            if not cid:
                continue
            if mid:
                self.bot.add_view(TicketControlView(cid), message_id=mid)
            else:
                self.bot.add_view(TicketControlView(cid))
            registered += 1

        # Register panel view
        try:
            cfg = await asyncio.to_thread(mongo_db.load_config)
        except Exception:
            log.exception("register_persistent_views: config load failed")
            cfg = {}
        pc, pm = _safe_int(cfg.get("panel_channel_id"), 0), _safe_int(cfg.get("panel_message_id"), 0)
        guild = self.bot.get_guild(env_util.guild_id())
        if pc and pm and guild:
            ch = guild.get_channel(pc)
            if isinstance(ch, discord.TextChannel):
                try:
                    await ch.fetch_message(pm)
                except (discord.NotFound, discord.HTTPException):
                    log.warning("Panel message not found; run /sync_panel after reposting.")
                else:
                    v = build_panel_view(cfg, self.panel_open)
                    if len(v.children) > 0:
                        self.bot.add_view(v, message_id=pm)
        log.info("Persistent views registered (%s ticket view(s)).", registered)

    async def open_ticket(
        self,
        interaction: discord.Interaction,
        type_id: str,
        *,
        category_id_override: int | None = None,
    ) -> None:
        cfg = await _get_cfg(self.bot)
        gid = env_util.guild_id()
        if interaction.guild is None or interaction.guild.id != gid:
            return await _safe_respond(interaction, "Wrong server.")
        if cfg.get("bot_paused"):
            return await _safe_respond(interaction, "Ticketing is paused.")
        member = interaction.user
        if not isinstance(member, discord.Member):
            return await _safe_respond(interaction, "Member only.")

        if member.id in self._opening_users:
            return await _safe_respond(
                interaction,
                "A ticket creation is already in progress for you. Please wait a moment.",
            )
        self._opening_users.add(member.id)

        try:
            # Respond immediately: everything below hits MongoDB and Discord.
            if not await _safe_defer(interaction, ephemeral=True):
                return

            # Per-member quota evaluation (honors limit resets and active channels)
            max_limit = _safe_int(cfg.get("max_open_per_user"), 3) or 3
            try:
                usage = await asyncio.to_thread(mongo_db.get_user_ticket_usage, member.id)
            except Exception:
                log.exception("quota lookup failed for %s", member.id)
                usage = {"active_counted": 0}

            guild_count = 0
            if interaction.guild:
                for c in interaction.guild.text_channels:
                    if c.name.startswith("ticket-"):
                        try:
                            po = c.overwrites.get(member)
                        except Exception:
                            po = None
                        if po and po.view_channel is True and po.read_message_history is True:
                            guild_count += 1

            active_counted = max(_safe_int(usage.get("active_counted"), 0), guild_count)
            if active_counted >= max_limit:
                return await _safe_followup(
                    interaction,
                    f"<a:info:1560823873014865920> ``You have reached your ticket opening limit`` ({active_counted}/{max_limit} ``active ticket(s)). Please close an open ticket first.``",
                )

            cat_id = _safe_int(category_id_override, 0) if category_id_override is not None else 0
            if not cat_id:
                return await _safe_followup(
                    interaction,
                    "This ticket type has no ``category_id``. Set a Discord category ID in the dashboard dropdown/button manager.",
                )
            category = discord.utils.get(interaction.guild.categories, id=int(cat_id))
            if category is None:
                return await _safe_followup(interaction, "Ticket category missing in Discord.")

            def bump_counter(d: dict) -> None:
                d["ticket_counter"] = _safe_int(d.get("ticket_counter"), 0) + 1

            new_cfg = await _db_cfg_update(bump_counter)
            num = _safe_int(new_cfg.get("ticket_counter"), 1) or 1
            slug = "".join(c if c.isalnum() else "-" for c in member.name.lower())[:12] or "user"
            channel_name = f"ticket-{num}-{slug}"
            parent_category_id = int(category.id)

            overwrites: dict[Any, discord.PermissionOverwrite] = {
                interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                member: discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True
                ),
                interaction.guild.me: discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, manage_channels=True
                ),
            }
            _apply_support_admin_overwrites(interaction.guild, overwrites, cfg, parent_category_id)

            try:
                ch = await interaction.guild.create_text_channel(
                    name=channel_name[:100],
                    category=category,
                    overwrites=overwrites,
                    reason=f"Ticket {type_id} for {member}",
                )
            except discord.HTTPException as e:
                return await _safe_followup(interaction, f"Failed to create channel: {e}")

            # -------------------------------------------------------------------
            # Build Category / Button Specific Welcome Embed (Fault-Tolerant)
            # -------------------------------------------------------------------
            cat_welcomes = cfg.get("category_welcomes")
            if not isinstance(cat_welcomes, dict):
                cat_welcomes = {}
            cat_w = (
                cat_welcomes.get(type_id)
                or cat_welcomes.get(f"btn_{type_id}")
                or cat_welcomes.get(str(parent_category_id))
                or cat_welcomes.get("default")
                or {}
            )
            if not isinstance(cat_w, dict):
                cat_w = {}

            def _sub(text: str) -> str:
                if not text:
                    return ""
                t = str(text)
                t = t.replace("{user_mention}", member.mention)
                t = t.replace("{user_name}", member.name)
                t = t.replace("{user_id}", str(member.id))
                t = t.replace("{ticket_name}", ch.name)
                t = t.replace("{channel_name}", ch.name)
                t = t.replace("{category_name}", category.name)
                t = t.replace("{type_id}", type_id)
                t = t.replace("{ticket_id}", str(num))
                return t

            raw_title = str(cat_w.get("title") or cfg.get("welcome_title") or "").strip()
            raw_desc = str(cat_w.get("description") or cfg.get("welcome_body") or "").strip()

            # Guaranteed non-empty fallback so Discord never rejects embed
            if not raw_title and not raw_desc:
                raw_title = f"Ticket #{num}"
                raw_desc = "Welcome! Staff will assist you shortly. Please describe your issue in detail."

            w_title = _sub(raw_title)[:256] if raw_title else None
            w_desc = _sub(raw_desc)[:4096] if raw_desc else None

            color_raw = cat_w.get("color") or cfg.get("panel_color") or 0xC41E3A
            w_color = _safe_int(color_raw, 0xC41E3A)

            welcome = discord.Embed(title=w_title, description=w_desc, color=w_color)

            # Author (only if author_name is provided)
            an = _sub(str(cat_w.get("author_name") or "").strip())[:256]
            ai = str(cat_w.get("author_icon_url") or "").strip()
            if an:
                if is_valid_http_url(ai):
                    welcome.set_author(name=an, icon_url=ai)
                else:
                    welcome.set_author(name=an)

            # Thumbnail & Image (only if valid http/https URL)
            th = str(cat_w.get("thumbnail_url") or "").strip()
            im = str(cat_w.get("image_url") or "").strip()
            if is_valid_http_url(th):
                welcome.set_thumbnail(url=th)
            if is_valid_http_url(im):
                welcome.set_image(url=im)

            # Footer
            wf = _sub(str(cat_w.get("footer_text") or cfg.get("panel_footer") or "").strip())[:2048]
            wfi = str(cat_w.get("footer_icon_url") or "").strip()
            if wf:
                if is_valid_http_url(wfi):
                    welcome.set_footer(text=wf, icon_url=wfi)
                else:
                    welcome.set_footer(text=wf)

            # Custom Fields (strict validation: both name and value must be non-empty)
            for fld in cat_w.get("fields") or []:
                if isinstance(fld, dict):
                    fn = _sub(str(fld.get("name") or "").strip())[:256]
                    fv = _sub(str(fld.get("value") or "").strip())[:1024]
                    if fn and fv:
                        welcome.add_field(
                            name=fn,
                            value=fv,
                            inline=bool(fld.get("inline", True)),
                        )

            # Standard Info Fields
            welcome.add_field(name="Ticket Type", value=type_id, inline=True)
            welcome.add_field(name="Opened by", value=member.mention, inline=True)

            view = TicketControlView(ch.id)
            try:
                ctrl = await ch.send(content=member.mention, embed=welcome, view=view)
            except Exception as embed_err:
                log.warning("Custom welcome embed rejected (%s). Sending safe fallback embed.", embed_err)
                fallback = discord.Embed(
                    title=f"Ticket #{num} — {type_id}",
                    description="Welcome to your ticket! Please describe your issue; staff will assist shortly.",
                    color=0xC41E3A,
                )
                fallback.add_field(name="Opened by", value=member.mention, inline=True)
                try:
                    ctrl = await ch.send(content=member.mention, embed=fallback, view=view)
                except Exception:
                    log.exception("Could not post any welcome message in %s", ch.id)
                    await _db_delete_ticket(ch.id)
                    try:
                        await ch.delete(reason="Ticket setup failed")
                    except discord.HTTPException:
                        pass
                    return await _safe_followup(interaction, "Could not set up the ticket channel. Please try again.")

            self.bot.add_view(view, message_id=ctrl.id)

            # Mention roles (from category welcome or global role pings)
            ping_ids = set(_roles_to_ping(cfg, parent_category_id))
            for r in cat_w.get("mention_roles") or []:
                rid = _safe_int(r, 0)
                if rid:
                    ping_ids.add(rid)

            if ping_ids:
                try:
                    await ch.send(" ".join(f"<@&{rid}>" for rid in ping_ids))
                except discord.HTTPException:
                    log.warning("Could not send role pings in %s", ch.id)

            now_iso = _utcnow_iso()
            await _db_upsert_ticket(
                {
                    "channel_id": ch.id,
                    "user_id": member.id,
                    "guild_id": interaction.guild.id,
                    "control_message_id": ctrl.id,
                    "opened_at": now_iso,
                    "last_activity_at": now_iso,
                    "type_id": type_id,
                    "claimed_by": None,
                    "parent_category_id": parent_category_id,
                    "warning_sent_at": None,
                    "stay_open_until": None,
                }
            )
            await _db_bump_stat("tickets_created_total", 1)
            await _safe_followup(interaction, f"Opened: {ch.mention}")

            await send_ticket_log(
                self.bot,
                "TICKET_CREATED",
                "Ticket Created",
                f"Ticket {ch.mention} was created by {member.mention}",
                color=0x10B981,
                fields=[
                    ("Ticket", ch.name, True),
                    ("Opened By", f"{member} ({member.id})", True),
                    ("Type", type_id, True),
                    ("Parent Category", category.name, True),
                    ("Created At", f"<t:{int(datetime.now(timezone.utc).timestamp())}:F>", True),
                ],
            )
        finally:
            self._opening_users.discard(member.id)

    # -----------------------------------------------------------------------
    # Ticket Closure & Transcript Handling
    # -----------------------------------------------------------------------

    async def _finalize_close(
        self,
        interaction: discord.Interaction | None,
        ch: discord.TextChannel,
        reason: str,
        *,
        closer_label: str | None = None,
        send_dm: bool = True,
        is_auto_close: bool = False,
    ) -> None:
        cid = ch.id
        if cid in _closing_channels:
            # A second close request for the same channel (double click / auto-close
            # racing a manual close). Acknowledge quietly instead of duplicating work.
            if interaction is not None:
                await _safe_respond(interaction, "This ticket is already being closed.")
            return
        _closing_channels.add(cid)

        try:
            await self._finalize_close_inner(
                interaction,
                ch,
                reason,
                closer_label=closer_label,
                send_dm=send_dm,
                is_auto_close=is_auto_close,
            )
        finally:
            _closing_channels.discard(cid)

    async def _finalize_close_inner(
        self,
        interaction: discord.Interaction | None,
        ch: discord.TextChannel,
        reason: str,
        *,
        closer_label: str | None = None,
        send_dm: bool = True,
        is_auto_close: bool = False,
    ) -> None:
        # Respond to Discord FIRST. Closing a long-running ticket can take a while
        # (history fetch + transcript upload + DM), and without this the interaction
        # token expired and Discord reported "This interaction failed".
        if interaction is not None:
            if not await _safe_defer(interaction, ephemeral=True):
                interaction = None

        try:
            cfg = await _get_cfg(self.bot)
        except Exception:
            log.exception("close: config load failed")
            cfg = default_config()

        ticket = await _find_ticket(ch.id)
        opener_id = _safe_int(ticket.get("user_id"), 0) if ticket else 0
        type_id = ticket.get("type_id", "General") if ticket else "General"
        opened_at_str = ticket.get("opened_at", "—") if ticket else "—"
        closed_at_str = _utcnow_iso()

        who = closer_label or (str(interaction.user) if interaction and interaction.user else "System")

        # 1. Fetch conversation history & generate transcripts
        messages = await fetch_ticket_history(ch)
        meta = {
            "category_type": type_id,
            "opened_at": opened_at_str,
            "closed_at": closed_at_str,
            "reason": reason,
        }
        try:
            html_text = generate_html_transcript(ch, messages, meta)
            txt_text = generate_txt_transcript(ch, messages, meta)
        except Exception:
            log.exception("Transcript generation failed for %s", ch.id)
            html_text = ""
            txt_text = f"Transcript unavailable for #{ch.name} (generation error)."

        # Calculate duration
        duration_str = "N/A"
        if ticket and ticket.get("opened_at"):
            try:
                op_dt = datetime.fromisoformat(str(ticket["opened_at"]))
                if op_dt.tzinfo is None:
                    op_dt = op_dt.replace(tzinfo=timezone.utc)
                delta = datetime.now(timezone.utc) - op_dt
                hrs, rem = divmod(int(delta.total_seconds()), 3600)
                mins, secs = divmod(rem, 60)
                if hrs > 0:
                    duration_str = f"{hrs}h {mins}m"
                elif mins > 0:
                    duration_str = f"{mins}m {secs}s"
                else:
                    duration_str = f"{secs}s"
            except Exception:
                pass

        # -------------------------------------------------------------------
        # Build Customizable Closed Embed
        # -------------------------------------------------------------------
        closed_cfg = cfg.get("closed_embed") if isinstance(cfg.get("closed_embed"), dict) else {}

        def _csub(text: str) -> str:
            if not text:
                return ""
            t = str(text)
            t = t.replace("{ticket_name}", ch.name)
            t = t.replace("{channel_name}", ch.name)
            t = t.replace("{closed_by}", who)
            t = t.replace("{reason}", reason)
            t = t.replace("{duration}", duration_str)
            t = t.replace("{user_mention}", f"<@{opener_id}>" if opener_id else "Member")
            t = t.replace("{user_id}", str(opener_id))
            return t

        c_title_raw = str(closed_cfg.get("title") or "<:3409locked:1560824224044556288> Ticket Closed").strip()
        c_desc_raw = str(
            closed_cfg.get("description") or f"Ticket #{ch.name} closed by {who}.\nReason: {reason}"
        ).strip()
        c_title = _csub(c_title_raw)[:256] or "<:3409locked:1560824224044556288> Ticket Closed"
        c_desc = _csub(c_desc_raw)[:4096] or None
        c_color = _safe_int(closed_cfg.get("color"), 0xC41E3A)

        try:
            closed_emb = discord.Embed(
                title=c_title,
                description=c_desc,
                color=c_color,
                timestamp=datetime.now(timezone.utc),
            )

            c_an = _csub(str(closed_cfg.get("author_name") or "").strip())[:256]
            c_ai = str(closed_cfg.get("author_icon_url") or "").strip()
            if c_an:
                if is_valid_http_url(c_ai):
                    closed_emb.set_author(name=c_an, icon_url=c_ai)
                else:
                    closed_emb.set_author(name=c_an)

            c_th = str(closed_cfg.get("thumbnail_url") or "").strip()
            c_im = str(closed_cfg.get("image_url") or "").strip()
            if is_valid_http_url(c_th):
                closed_emb.set_thumbnail(url=c_th)
            if is_valid_http_url(c_im):
                closed_emb.set_image(url=c_im)

            c_wf = _csub(str(closed_cfg.get("footer_text") or "Ticket closed").strip())[:2048]
            c_wfi = str(closed_cfg.get("footer_icon_url") or "").strip()
            if c_wf:
                if is_valid_http_url(c_wfi):
                    closed_emb.set_footer(text=c_wf, icon_url=c_wfi)
                else:
                    closed_emb.set_footer(text=c_wf)
        except Exception:
            log.exception("Closed embed build failed for %s; using fallback", ch.id)
            closed_emb = discord.Embed(
                title="Ticket Closed",
                description=f"Ticket #{ch.name} closed by {who}.\nReason: {reason}",
                color=0xC41E3A,
            )

        # Notify inside channel with the custom closed embed before deletion
        try:
            await ch.send(embed=closed_emb)
        except Exception:
            pass

        # 2. Upload transcript to designated log / transcript channel
        tid = _safe_int(cfg.get("transcript_channel_id") or cfg.get("log_channel_id"), 0)
        if tid and ch.guild:
            dest = ch.guild.get_channel(tid)
            if isinstance(dest, discord.TextChannel):
                try:
                    files = []
                    if html_text:
                        files.append(
                            discord.File(
                                io.BytesIO(html_text.encode("utf-8")), filename=f"{ch.name}-closed.html"
                            )
                        )
                    files.append(
                        discord.File(io.BytesIO(txt_text.encode("utf-8")), filename=f"{ch.name}-closed.txt")
                    )
                    dest_emb = discord.Embed(
                        title=c_title,
                        description=c_desc,
                        color=c_color,
                        timestamp=datetime.now(timezone.utc),
                    )
                    dest_emb.add_field(name="Channel", value=f"#{ch.name}", inline=True)
                    dest_emb.add_field(name="Closed By", value=who, inline=True)
                    dest_emb.add_field(name="Duration", value=duration_str, inline=True)
                    await dest.send(embed=dest_emb, files=files)
                except Exception as exc:
                    log.warning("Could not upload closed transcript to server channel: %s", exc)

        # 3. Deliver custom Ticket Closed message to opener's DM
        dm_delivered = False
        if send_dm and opener_id:
            meta["closed_by"] = who
            meta["duration"] = duration_str
            meta["total_messages"] = len(messages)
            try:
                dm_delivered = await deliver_ticket_closed_dm(
                    self.bot,
                    opener_id,
                    ch,
                    meta,
                    cfg,
                    html_text=html_text or None,
                    txt_text=txt_text,
                )
            except Exception:
                log.exception("Closed DM delivery failed for %s", opener_id)
                dm_delivered = False

        # 4. Clean up ticket record and update stats
        await _db_delete_ticket(ch.id)
        await _db_bump_stat("tickets_closed_total", 1)
        _tr_cooldowns.pop(ch.id, None)

        # 5. Send Audit Log
        await send_ticket_log(
            self.bot,
            "TICKET_CLOSED_AUTO" if is_auto_close else "TICKET_CLOSED_MANUAL",
            "Ticket Closed Automatically" if is_auto_close else "Ticket Closed",
            f"Ticket #{ch.name} was closed by {who}.",
            color=0x8B5CF6 if is_auto_close else 0xC41E3A,
            fields=[
                ("Ticket Name", f"#{ch.name}", True),
                ("Closed By", who, True),
                ("Closure Type", "Automatic (Inactivity)" if is_auto_close else "Manual", True),
                ("Duration", duration_str, True),
                ("Reason", str(reason)[:500], False),
                ("DM Transcript", "Delivered" if dm_delivered else "Failed / Skipped", True),
                ("Opened At", str(opened_at_str), True),
                ("Closed At", f"<t:{int(datetime.now(timezone.utc).timestamp())}:F>", True),
            ],
        )

        if interaction is not None:
            await _safe_followup(interaction, "Ticket closed.")

        # Brief countdown delay to allow viewing of closure embed before deletion
        delete_delay = _safe_int(closed_cfg.get("delete_delay_seconds"), 5)
        if delete_delay > 0:
            await asyncio.sleep(min(30, max(0, delete_delay)))

        try:
            await ch.delete(reason=f"Ticket closed: {reason}")
        except discord.NotFound:
            log.info("Channel %s was already deleted.", ch.id)
        except discord.HTTPException:
            log.exception("delete channel failed")

    # -----------------------------------------------------------------------
    # Commands
    # -----------------------------------------------------------------------

    @app_commands.command(name="close", description="Close this ticket (moderators)")
    @app_commands.describe(reason="Optional closure reason")
    async def slash_close(self, interaction: discord.Interaction, reason: str = "Closed by moderator") -> None:
        if not interaction.channel or not isinstance(interaction.channel, discord.TextChannel):
            return await _safe_respond(interaction, "Text channel only.")
        t = await _find_ticket(interaction.channel.id)
        if not t:
            return await _safe_respond(interaction, "Not a ticket channel.")
        cfg = await _get_cfg(self.bot)
        member = interaction.user
        if not isinstance(member, discord.Member):
            return await _safe_respond(interaction, "Member only.")
        if not can_moderate_ticket(member, t, cfg):
            return await _safe_respond(interaction, "You cannot close this ticket.")
        await self._finalize_close(interaction, interaction.channel, reason, closer_label=str(member), send_dm=True)

    @app_commands.command(name="resetlimit", description="Reset a member's ticket opening limit without disturbing open tickets")
    @app_commands.describe(member="Member whose ticket opening limit to reset")
    async def slash_reset_limit(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await _safe_defer(interaction, ephemeral=True):
            return
        cfg = await _get_cfg(self.bot)
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await _safe_followup(interaction, "Server member only.")
        if not (user.id == env_util.owner_id() or _is_discord_admin(user) or _has_admin_role(user, cfg)):
            return await _safe_followup(interaction, "You do not have permission to reset ticket limits.")

        res = await asyncio.to_thread(mongo_db.reset_user_ticket_limit, member.id, admin_id=f"{user} ({user.id})")
        exempt_cnt = res.get("exempt_count", 0)

        emb = discord.Embed(
            title="Ticket Limit Reset",
            description=(
                f"Successfully reset ticket opening limit for {member.mention}.\n"
                f"• Existing open tickets: **{exempt_cnt}** (exempt from limit count)\n"
                f"• {member.mention} can now open new tickets up to the server maximum."
            ),
            color=0x10B981,
        )
        await _safe_followup(interaction, embed=emb)

        await send_ticket_log(
            self.bot,
            "LIMIT_RESET",
            "Member Ticket Limit Reset",
            f"Ticket limit for {member.mention} was reset by {user.mention}.",
            color=0xEAB308,
            fields=[
                ("Member", f"{member} ({member.id})", True),
                ("Reset By", f"{user} ({user.id})", True),
                ("Exempted Tickets", str(exempt_cnt), True),
            ],
        )

    @commands.command(name="resetlimit")
    async def prefix_reset_limit(self, ctx: commands.Context, member: discord.Member) -> None:
        """Text command fallback: !w resetlimit @member"""
        cfg = await _get_cfg(self.bot)
        user = ctx.author
        if not isinstance(user, discord.Member):
            return
        if not (user.id == env_util.owner_id() or _is_discord_admin(user) or _has_admin_role(user, cfg)):
            await ctx.send("You do not have permission to reset ticket limits.")
            return

        res = await asyncio.to_thread(mongo_db.reset_user_ticket_limit, member.id, admin_id=f"{user} ({user.id})")
        exempt_cnt = res.get("exempt_count", 0)
        await ctx.send(f"✅ Reset ticket limit for {member.mention}. {exempt_cnt} existing ticket(s) remain open and are exempt from their limit.")

    @app_commands.command(name="ticket_panel", description="Post the ticket panel (owner)")
    @app_commands.describe(channel="Where to post the panel")
    async def ticket_panel(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if interaction.user.id != env_util.owner_id():
            return await _safe_respond(interaction, "Owner only.")
        if not await _safe_defer(interaction, ephemeral=True):
            return
        cfg = await _get_cfg(self.bot)
        try:
            msg = await self._post_panel_message(channel, cfg)
        except Exception as exc:
            log.exception("ticket_panel failed")
            return await _safe_followup(interaction, f"Could not post the panel: {exc}")

        def save_panel(d: dict) -> None:
            d["panel_channel_id"] = channel.id
            d["panel_message_id"] = msg.id

        await _db_cfg_update(save_panel)
        await _safe_followup(interaction, f"Panel posted: {msg.jump_url}")

    @app_commands.command(name="sync_panel", description="Re-register or update panel controls (owner)")
    async def sync_panel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != env_util.owner_id():
            return await _safe_respond(interaction, "Owner only.")
        cfg = await _get_cfg(self.bot)
        pc = _safe_int(cfg.get("panel_channel_id"), 0)
        pm = _safe_int(cfg.get("panel_message_id"), 0)
        if not pc or not pm:
            return await _safe_respond(interaction, "No panel saved in config.")
        ch = interaction.guild.get_channel(pc) if interaction.guild else None
        if not isinstance(ch, discord.TextChannel):
            return await _safe_respond(interaction, "Panel channel missing.")
        try:
            msg = await ch.fetch_message(pm)
        except discord.NotFound:
            return await _safe_respond(interaction, "Panel message not found on Discord.")

        v = build_panel_view(cfg, self.panel_open)
        embed = build_panel_embed(cfg)
        try:
            await msg.edit(embed=embed, view=v)
        except Exception as e:
            log.warning("Could not edit panel in place: %s", e)

        if len(v.children) > 0:
            self.bot.add_view(v, message_id=pm)
        await _safe_respond(interaction, "Panel view synchronized and updated in Discord.")


def _safe_float(value: Any, default: float) -> float:
    try:
        out = float(value)
        if out != out or out in (float("inf"), float("-inf")):
            return default
        return out
    except (TypeError, ValueError):
        return default


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketsCog(bot))
