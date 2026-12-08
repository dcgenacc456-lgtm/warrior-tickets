"""Transcript generation (HTML + TXT) and DM/channel delivery."""

from __future__ import annotations

import html
import io
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import discord
from bot.panel_ui import is_valid_http_url

log = logging.getLogger("warrior.transcripts")


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Transcript — #{channel_name}</title>
  <style>
    :root {{
      --bg: #0e1017;
      --card-bg: rgba(22, 25, 38, 0.85);
      --border: rgba(255, 255, 255, 0.08);
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #C41E3A;
      --accent-glow: rgba(196, 30, 58, 0.25);
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      line-height: 1.5;
      padding: 24px;
    }}
    .header {{
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 24px;
      margin-bottom: 24px;
      box-shadow: 0 4px 20px rgba(0, 0, 0, 0.4);
    }}
    .header h1 {{
      font-size: 22px;
      color: #fff;
      display: flex;
      align-items: center;
      gap: 10px;
    }}
    .header h1 span.badge {{
      background: var(--accent);
      color: #fff;
      font-size: 11px;
      padding: 3px 8px;
      border-radius: 6px;
      text-transform: uppercase;
      font-weight: 700;
    }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 16px;
      margin-top: 16px;
      font-size: 13px;
    }}
    .meta-item {{
      background: rgba(0, 0, 0, 0.2);
      padding: 10px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
    }}
    .meta-item span.label {{
      display: block;
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      margin-bottom: 4px;
    }}
    .messages {{
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .msg {{
      display: flex;
      gap: 14px;
      padding: 12px 16px;
      border-radius: 8px;
      background: rgba(25, 28, 42, 0.4);
      border: 1px solid rgba(255, 255, 255, 0.04);
    }}
    .msg:hover {{
      background: rgba(30, 34, 52, 0.6);
    }}
    .avatar {{
      width: 40px;
      height: 40px;
      border-radius: 50%;
      background: #1e293b;
      flex-shrink: 0;
      object-fit: cover;
    }}
    .msg-content {{
      flex: 1;
      min-width: 0;
    }}
    .msg-head {{
      display: flex;
      align-items: baseline;
      gap: 8px;
      margin-bottom: 4px;
    }}
    .author {{
      font-weight: 600;
      color: #fff;
      font-size: 14px;
    }}
    .bot-tag {{
      background: #5865F2;
      color: #fff;
      font-size: 10px;
      padding: 1px 4px;
      border-radius: 3px;
      font-weight: 700;
      text-transform: uppercase;
    }}
    .time {{
      color: var(--muted);
      font-size: 11px;
    }}
    .text {{
      word-break: break-word;
      font-size: 14px;
      white-space: pre-wrap;
    }}
    .attachments {{
      margin-top: 8px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
    .attachment-pill {{
      display: inline-block;
      font-size: 12px;
      color: #38bdf8;
      text-decoration: none;
      background: rgba(56, 189, 248, 0.1);
      padding: 4px 10px;
      border-radius: 6px;
      border: 1px solid rgba(56, 189, 248, 0.2);
    }}
    .embed-card {{
      margin-top: 8px;
      border-left: 4px solid var(--accent);
      background: rgba(0, 0, 0, 0.25);
      padding: 10px 14px;
      border-radius: 4px;
      font-size: 13px;
    }}
    .embed-title {{
      font-weight: 600;
      color: #fff;
      margin-bottom: 4px;
    }}
    .footer {{
      margin-top: 32px;
      text-align: center;
      font-size: 12px;
      color: var(--muted);
    }}
  </style>
</head>
<body>
  <div class="header">
    <h1>
      <span>#{channel_name}</span>
      <span class="badge">Warrior Ticket</span>
    </h1>
    <div class="meta-grid">
      <div class="meta-item">
        <span class="label">Channel ID</span>
        <span>{channel_id}</span>
      </div>
      <div class="meta-item">
        <span class="label">Category / Type</span>
        <span>{category_type}</span>
      </div>
      <div class="meta-item">
        <span class="label">Opened At</span>
        <span>{opened_at}</span>
      </div>
      <div class="meta-item">
        <span class="label">Closed At</span>
        <span>{closed_at}</span>
      </div>
      <div class="meta-item">
        <span class="label">Total Messages</span>
        <span>{message_count}</span>
      </div>
    </div>
  </div>

  <div class="messages">
    {messages_html}
  </div>

  <div class="footer">
    Exported by Warrior Ticket Bot • {export_time} UTC
  </div>
</body>
</html>
"""


async def fetch_ticket_history(channel: discord.TextChannel, limit: int = 1500) -> list[discord.Message]:
    """Fetch messages in chronological order."""
    msgs: list[discord.Message] = []
    try:
        async for m in channel.history(limit=limit, oldest_first=True):
            msgs.append(m)
    except Exception as e:
        log.warning("Could not fetch full history for %s: %s", channel.id, e)
    return msgs


def generate_txt_transcript(channel: discord.TextChannel, messages: list[discord.Message], meta: dict[str, Any]) -> str:
    lines: list[str] = [
        f"============================================================",
        f"WARRIOR TICKET TRANSCRIPT — #{channel.name} ({channel.id})",
        f"============================================================",
        f"Category/Type : {meta.get('category_type', 'General')}",
        f"Opened At     : {meta.get('opened_at', 'Unknown')}",
        f"Closed At     : {meta.get('closed_at', 'Active')}",
        f"Messages      : {len(messages)}",
        f"============================================================",
        "",
    ]
    for msg in messages:
        ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        author = f"{msg.author} ({msg.author.id})"
        content = msg.content or ""
        if msg.attachments:
            att_urls = ", ".join(a.url for a in msg.attachments)
            content += f" [Attachments: {att_urls}]"
        if msg.embeds:
            content += f" [Embeds: {len(msg.embeds)}]"
        lines.append(f"[{ts}] {author}:")
        if content:
            lines.append(f"  {content}")
        lines.append("")
    return "\n".join(lines)


def generate_html_transcript(channel: discord.TextChannel, messages: list[discord.Message], meta: dict[str, Any]) -> str:
    msg_blocks: list[str] = []
    for m in messages:
        author_name = html.escape(str(m.author))
        author_avatar = m.author.display_avatar.url if m.author.display_avatar else "https://cdn.discordapp.com/embed/avatars/0.png"
        ts_str = m.created_at.strftime("%b %d, %Y %I:%M %p UTC")
        bot_badge = '<span class="bot-tag">BOT</span>' if m.author.bot else ""
        content_text = html.escape(m.content or "")

        att_html = ""
        if m.attachments:
            items = []
            for a in m.attachments:
                safe_name = html.escape(a.filename)
                safe_url = html.escape(a.url)
                items.append(f'<a class="attachment-pill" href="{safe_url}" target="_blank" rel="noopener">📎 {safe_name}</a>')
            att_html = f'<div class="attachments">{"".join(items)}</div>'

        embeds_html = ""
        if m.embeds:
            for emb in m.embeds:
                et = html.escape(emb.title or "")
                ed = html.escape(emb.description or "")
                if et or ed:
                    embeds_html += f'<div class="embed-card">'
                    if et:
                        embeds_html += f'<div class="embed-title">{et}</div>'
                    if ed:
                        embeds_html += f'<div class="text">{ed}</div>'
                    embeds_html += '</div>'

        msg_blocks.append(f"""
        <div class="msg">
          <img class="avatar" src="{author_avatar}" alt="{author_name}" loading="lazy">
          <div class="msg-content">
            <div class="msg-head">
              <span class="author">{author_name}</span>
              {bot_badge}
              <span class="time">{ts_str}</span>
            </div>
            {f'<div class="text">{content_text}</div>' if content_text else ''}
            {att_html}
            {embeds_html}
          </div>
        </div>
        """)

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return HTML_TEMPLATE.format(
        channel_name=html.escape(channel.name),
        channel_id=channel.id,
        category_type=html.escape(str(meta.get("category_type", "General"))),
        opened_at=html.escape(str(meta.get("opened_at", "—"))),
        closed_at=html.escape(str(meta.get("closed_at", "—"))),
        message_count=len(messages),
        messages_html="\n".join(msg_blocks) if msg_blocks else '<div class="msg"><div class="text" style="color:var(--muted)">No messages recorded.</div></div>',
        export_time=now_utc,
    )


class TranscriptDownloadView(discord.ui.View):
    """Interactive button in DM that allows user to re-download or confirm transcript."""

    def __init__(self, channel_id: int) -> None:
        super().__init__(timeout=None)
        self.channel_id = channel_id

    @discord.ui.button(
        label="Download Transcript",
        style=discord.ButtonStyle.primary,
        emoji="📥",
        custom_id="warrior_dm_tr_btn",
    )
    async def download_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_message(
            "Your ticket transcript file is attached to the message above. Click the file attachment to view or save it.",
            ephemeral=True,
        )


async def deliver_ticket_closed_dm(
    bot: discord.Client,
    opener_id: int,
    channel: discord.TextChannel,
    meta: dict[str, Any],
    cfg: dict[str, Any],
    html_text: str | None = None,
    txt_text: str | None = None,
) -> bool:
    """
    Deliver customizable Ticket Closed message to opener's DM.
    Uses cfg['close_dm_embed'] with placeholders.
    """
    if not opener_id:
        return False
    try:
        user = bot.get_user(opener_id) or await bot.fetch_user(opener_id)
    except Exception as e:
        log.warning("Could not fetch user %s for ticket closed DM: %s", opener_id, e)
        return False

    c_cfg = cfg.get("close_dm_embed") if isinstance(cfg.get("close_dm_embed"), dict) else {}
    if not c_cfg.get("enabled", True):
        return True  # Disabled by admin

    channel_name = channel.name
    category = str(meta.get("category_type") or "General")
    opened_at = str(meta.get("opened_at") or "—")
    closed_at = str(meta.get("closed_at") or "—")
    reason = str(meta.get("reason") or "Ticket closed")
    closed_by = str(meta.get("closed_by") or "Staff")
    duration = str(meta.get("duration") or "N/A")

    def _sub(text: str) -> str:
        if not text:
            return ""
        t = str(text)
        t = t.replace("{ticket_name}", channel_name)
        t = t.replace("{channel_name}", channel_name)
        t = t.replace("{closed_by}", closed_by)
        t = t.replace("{reason}", reason)
        t = t.replace("{duration}", duration)
        t = t.replace("{category}", category)
        t = t.replace("{user_mention}", user.mention)
        t = t.replace("{user_name}", getattr(user, "name", str(user)))
        t = t.replace("{user_id}", str(user.id))
        return t

    raw_title = str(c_cfg.get("title") or "🔒 Your Ticket Has Been Closed").strip()
    raw_desc = str(
        c_cfg.get("description")
        or (
            f"Hello {user.mention}, your ticket **#{channel_name}** has been closed.\n\n"
            f"**Category:** {category}\n**Closed By:** {closed_by}\n**Reason:** {reason}\n**Duration:** {duration}\n\n"
            f"Thank you for contacting Warrior Support!"
        )
    ).strip()

    title = _sub(raw_title)[:256] or "🔒 Your Ticket Has Been Closed"
    desc = _sub(raw_desc)[:4096] or None

    color_raw = c_cfg.get("color", 0xC41E3A)
    try:
        color = int(color_raw)
    except (ValueError, TypeError):
        color = 0xC41E3A

    emb = discord.Embed(
        title=title,
        description=desc,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )

    an = _sub(str(c_cfg.get("author_name") or "").strip())[:256]
    ai = str(c_cfg.get("author_icon_url") or "").strip()
    if an:
        if is_valid_http_url(ai):
            emb.set_author(name=an, icon_url=ai)
        else:
            emb.set_author(name=an)

    th = str(c_cfg.get("thumbnail_url") or "").strip()
    im = str(c_cfg.get("image_url") or "").strip()
    if is_valid_http_url(th):
        emb.set_thumbnail(url=th)
    if is_valid_http_url(im):
        emb.set_image(url=im)

    wf = _sub(str(c_cfg.get("footer_text") or c_cfg.get("footer") or "Warrior Support • Ticket Closed").strip())[:2048]
    wfi = str(c_cfg.get("footer_icon_url") or "").strip()
    if wf:
        if is_valid_http_url(wfi):
            emb.set_footer(text=wf, icon_url=wfi)
        else:
            emb.set_footer(text=wf)

    files = []
    if html_text:
        files.append(discord.File(io.BytesIO(html_text.encode("utf-8")), filename=f"{channel_name}-transcript.html"))
    if txt_text:
        files.append(discord.File(io.BytesIO(txt_text.encode("utf-8")), filename=f"{channel_name}-transcript.txt"))

    view = TranscriptDownloadView(channel.id) if files else None

    try:
        await user.send(embed=emb, files=files, view=view)
        log.info("Ticket closed DM delivered to user %s (%s)", user, opener_id)
        return True
    except discord.Forbidden:
        log.warning("Cannot send closed DM to user %s: DMs are disabled/blocked", opener_id)
        return False
    except discord.HTTPException as e:
        log.warning("HTTP error sending closed DM to %s: %s", opener_id, e)
        return False


async def deliver_transcript_dm(
    bot: discord.Client,
    recipient_id: int,
    channel: discord.TextChannel,
    meta: dict[str, Any],
    html_text: str,
    txt_text: str,
    cfg: dict[str, Any] | None = None,
    is_live_request: bool = False,
) -> bool:
    """
    Deliver dedicated Transcript DM message to recipient.
    Completely separate from ticket closure DM message.
    """
    if not recipient_id:
        return False
    try:
        user = bot.get_user(recipient_id) or await bot.fetch_user(recipient_id)
    except Exception as e:
        log.warning("Could not fetch user %s for transcript DM: %s", recipient_id, e)
        return False

    t_cfg = (cfg.get("transcript_dm_embed") if cfg and isinstance(cfg.get("transcript_dm_embed"), dict) else {}) or {}
    if not t_cfg.get("enabled", True):
        return True

    channel_name = channel.name
    category = str(meta.get("category_type") or "General")
    requested_by = str(meta.get("requested_by") or getattr(user, "name", str(user)))
    status = "Active / In Progress" if is_live_request else "Closed / Archived"
    total_messages = meta.get("total_messages", 0)

    def _sub(text: str) -> str:
        if not text:
            return ""
        t = str(text)
        t = t.replace("{ticket_name}", channel_name)
        t = t.replace("{channel_name}", channel_name)
        t = t.replace("{category}", category)
        t = t.replace("{requested_by}", requested_by)
        t = t.replace("{status}", status)
        t = t.replace("{total_messages}", str(total_messages))
        t = t.replace("{user_mention}", user.mention)
        t = t.replace("{user_name}", getattr(user, "name", str(user)))
        t = t.replace("{user_id}", str(user.id))
        return t

    if is_live_request:
        raw_title = str(t_cfg.get("live_title") or t_cfg.get("title") or "📄 Live Ticket Transcript").strip()
        raw_desc = str(
            t_cfg.get("live_description")
            or (
                f"Here is your requested conversation transcript for active ticket **#{channel_name}**.\n\n"
                f"**Category:** {category}\n**Status:** {status}\n\n"
                f"The complete conversation files are attached below for your records."
            )
        ).strip()
    else:
        raw_title = str(t_cfg.get("title") or "📄 Ticket Conversation Transcript").strip()
        raw_desc = str(
            t_cfg.get("description")
            or (
                f"Here is the official conversation transcript record for **#{channel_name}**.\n\n"
                f"**Category:** {category}\n**Status:** {status}\n\n"
                f"The complete transcript files (.html & .txt) are attached below."
            )
        ).strip()

    title = _sub(raw_title)[:256] or "📄 Ticket Transcript"
    desc = _sub(raw_desc)[:4096] or None

    color_raw = t_cfg.get("color", 0x3B82F6)
    try:
        color = int(color_raw)
    except (ValueError, TypeError):
        color = 0x3B82F6

    emb = discord.Embed(
        title=title,
        description=desc,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )

    an = _sub(str(t_cfg.get("author_name") or "Warrior Transcript Service").strip())[:256]
    ai = str(t_cfg.get("author_icon_url") or "").strip()
    if an:
        if is_valid_http_url(ai):
            emb.set_author(name=an, icon_url=ai)
        else:
            emb.set_author(name=an)

    th = str(t_cfg.get("thumbnail_url") or "").strip()
    im = str(t_cfg.get("image_url") or "").strip()
    if is_valid_http_url(th):
        emb.set_thumbnail(url=th)
    if is_valid_http_url(im):
        emb.set_image(url=im)

    wf = _sub(str(t_cfg.get("footer_text") or "Warrior Ticket Archives").strip())[:2048]
    wfi = str(t_cfg.get("footer_icon_url") or "").strip()
    if wf:
        if is_valid_http_url(wfi):
            emb.set_footer(text=wf, icon_url=wfi)
        else:
            emb.set_footer(text=wf)

    files = [
        discord.File(io.BytesIO(html_text.encode("utf-8")), filename=f"{channel_name}-transcript.html"),
        discord.File(io.BytesIO(txt_text.encode("utf-8")), filename=f"{channel_name}-transcript.txt"),
    ]
    view = TranscriptDownloadView(channel.id)

    try:
        await user.send(embed=emb, files=files, view=view)
        log.info("Transcript DM delivered to user %s (%s)", user, recipient_id)
        return True
    except discord.Forbidden:
        log.warning("Cannot send transcript DM to user %s: DMs are disabled/blocked", recipient_id)
        return False
    except discord.HTTPException as e:
        log.warning("HTTP error sending transcript DM to %s: %s", recipient_id, e)
        return False


async def deliver_dm_transcript(
    bot: discord.Client,
    opener_id: int,
    channel: discord.TextChannel,
    meta: dict[str, Any],
    html_text: str,
    txt_text: str,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Backward compatible wrapper for transcript DM delivery."""
    return await deliver_transcript_dm(
        bot,
        opener_id,
        channel,
        meta,
        html_text,
        txt_text,
        cfg=cfg,
        is_live_request=False,
    )
