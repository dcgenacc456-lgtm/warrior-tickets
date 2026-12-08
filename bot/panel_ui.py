"""Build ticket panel embed + dynamic persistent view (dropdown + buttons)."""

from __future__ import annotations

import logging
import re
from typing import Any, Awaitable, Callable, Optional

import discord

log = logging.getLogger("warrior.panel")

PANEL_SELECT_CUSTOM_ID = "warrior_panel_sel_v3"
BTN_PREFIX = "warrior_pb:"

# Discord limits: 5 action rows, 5 components per row -> 25 components total.
MAX_COMPONENTS = 25
MAX_BUTTONS_PER_ROW = 5

PanelOpenHandler = Callable[..., Awaitable[None]]

_CUSTOM_EMOJI_RE = re.compile(r"^<(a?):([a-zA-Z0-9_]{2,32}):([0-9]{15,20})>$")


def _style(name: str | None) -> discord.ButtonStyle:
    n = (name or "secondary").lower()
    if n == "link":
        # Link buttons require a URL, which this panel never provides.
        n = "secondary"
    return {
        "primary": discord.ButtonStyle.primary,
        "secondary": discord.ButtonStyle.secondary,
        "success": discord.ButtonStyle.success,
        "danger": discord.ButtonStyle.danger,
        "link": discord.ButtonStyle.link,
    }.get(n, discord.ButtonStyle.secondary)


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_\-]", "_", s.strip())[:32]
    return s or "opt"


def is_valid_http_url(url: Any) -> bool:
    """Return True only if url is a valid http:// or https:// string."""
    if not url or not isinstance(url, str):
        return False
    u = url.strip().lower()
    return u.startswith("http://") or u.startswith("https://")


def safe_emoji(value: Any) -> Optional[str]:
    """Validate a dashboard-supplied emoji.

    Accepts unicode emoji and Discord custom-emoji markup (``<:name:id>`` /
    ``<a:name:id>``). Anything else is dropped instead of being handed to Discord,
    which would reject the whole component payload and take the panel down.
    """
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if _CUSTOM_EMOJI_RE.match(raw):
        return raw
    # Plain unicode emoji (or a short symbol). Reject multi-word text and raw ids.
    if len(raw) <= 8 and " " not in raw and not raw.isdigit():
        return raw
    log.warning("Ignoring invalid panel emoji value: %r", raw[:40])
    return None


def build_panel_embed(cfg: dict[str, Any]) -> discord.Embed:
    raw_title = str(cfg.get("panel_title") or "").strip()
    raw_desc = str(cfg.get("panel_description") or "").strip()

    # Discord requires at least title or description or author or field.
    # If both are empty, provide a clean default so Discord NEVER crashes!
    if not raw_title and not raw_desc:
        raw_title = "Support Tickets"
        raw_desc = "Select an option or click a button below to open a ticket."

    color_val = cfg.get("panel_color", 0xC41E3A)
    try:
        color = int(color_val)
    except (ValueError, TypeError):
        color = 0xC41E3A

    e = discord.Embed(
        title=raw_title[:256] if raw_title else None,
        description=raw_desc[:4096] if raw_desc else None,
        color=color,
    )

    foot = str(cfg.get("panel_footer") or "").strip()
    if foot:
        e.set_footer(text=foot[:2048])

    pe = cfg.get("panel_embed") if isinstance(cfg.get("panel_embed"), dict) else {}
    th = str(pe.get("thumbnail_url") or "").strip()
    im = str(pe.get("image_url") or "").strip()
    an = str(pe.get("author_name") or "").strip()
    ai = str(pe.get("author_icon_url") or "").strip()

    if is_valid_http_url(th):
        e.set_thumbnail(url=th)
    if is_valid_http_url(im):
        e.set_image(url=im)

    if an:
        if is_valid_http_url(ai):
            e.set_author(name=an[:256], icon_url=ai)
        else:
            e.set_author(name=an[:256])
    return e


def get_dropdown_option(cfg: dict[str, Any], type_id: str) -> dict[str, Any] | None:
    dd = cfg.get("panel_dropdown") if isinstance(cfg.get("panel_dropdown"), dict) else {}
    for row in dd.get("options") or []:
        if isinstance(row, dict) and str(row.get("id", "")) == str(type_id):
            return row
    return None


def category_id_for_dropdown_type(cfg: dict[str, Any], type_id: str) -> int | None:
    """Resolve Discord category ID for a dropdown option by its ``id`` (select value)."""
    row = get_dropdown_option(cfg, type_id)
    if not row:
        return None
    cat = row.get("category_id")
    if cat is None or not str(cat).strip():
        return None
    try:
        return int(cat)
    except (TypeError, ValueError):
        return None


def _dropdown_options(cfg: dict[str, Any], include_paused: bool = False) -> list[discord.SelectOption]:
    dd = cfg.get("panel_dropdown") if isinstance(cfg.get("panel_dropdown"), dict) else {}
    opts: list[discord.SelectOption] = []
    seen_values: set[str] = set()
    for i, row in enumerate(dd.get("options") or []):
        if not isinstance(row, dict):
            continue
        if row.get("paused") and not include_paused:
            continue
        lbl = str(row.get("label", "Option")).strip()[:100] or "Option"
        desc = (str(row.get("description", "")) or None)
        if desc:
            desc = desc[:100]
        value = str(row.get("id", f"opt_{i}"))[:100] or f"opt_{i}"
        if value in seen_values:
            # Discord rejects duplicate select values; skip rather than 400 the panel.
            log.warning("Skipping duplicate dropdown option value: %r", value)
            continue
        seen_values.add(value)
        try:
            opts.append(
                discord.SelectOption(
                    label=lbl,
                    value=value,
                    description=desc,
                    emoji=safe_emoji(row.get("emoji")),
                )
            )
        except Exception:
            log.exception("Skipping malformed dropdown option %r", value)
    return opts[:25]


def _flatten_buttons(cfg: dict[str, Any], include_paused: bool = False) -> list[dict[str, Any]]:
    pb = cfg.get("panel_buttons") if isinstance(cfg.get("panel_buttons"), dict) else {}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in pb.get("rows") or []:
        if not isinstance(row, list):
            continue
        for b in row:
            if not isinstance(b, dict):
                continue
            bid = str(b.get("id") or "").strip()
            if not bid:
                continue
            if b.get("paused") and not include_paused:
                continue
            slug = _slug(bid)
            if slug in seen:
                log.warning("Skipping duplicate panel button id: %r", bid)
                continue
            seen.add(slug)
            out.append(b)
    return out[:MAX_COMPONENTS]


class PanelSelect(discord.ui.Select):
    def __init__(
        self,
        placeholder: str,
        options: list[discord.SelectOption],
        opener: PanelOpenHandler,
    ):
        super().__init__(
            custom_id=PANEL_SELECT_CUSTOM_ID,
            placeholder=placeholder[:150] or "Select…",
            min_values=1,
            max_values=1,
            options=options,
        )
        self._open = opener

    async def callback(self, interaction: discord.Interaction) -> None:
        # Values come from the interaction payload, so this stays correct even if the
        # bot restarted and a stale view instance handled the dispatch.
        cfg = await interaction.client.get_cfg()
        tid = self.values[0]
        opt = get_dropdown_option(cfg, tid)
        if opt and opt.get("paused"):
            return await interaction.response.send_message(
                "This ticket option is currently paused by administrators.",
                ephemeral=True,
            )
        cat_i = category_id_for_dropdown_type(cfg, tid)
        await self._open(
            interaction,
            tid,
            source="dropdown",
            category_id_override=cat_i,
        )


def _resolve_button_by_custom_id(cfg: dict[str, Any], custom_id: str) -> dict[str, Any] | None:
    """Map an incoming button custom_id back to its configured button definition."""
    if not custom_id or not custom_id.startswith(BTN_PREFIX):
        return None
    slug = custom_id[len(BTN_PREFIX):]
    for b in _flatten_buttons(cfg, include_paused=True):
        if _slug(str(b.get("id", "btn"))) == slug:
            return b
    return None


def build_panel_view(cfg: dict[str, Any], opener: PanelOpenHandler) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    dd = cfg.get("panel_dropdown") if isinstance(cfg.get("panel_dropdown"), dict) else {}
    opts = _dropdown_options(cfg)
    has_select = False
    if dd.get("enabled", True) and opts and not dd.get("paused"):
        ph = str(dd.get("placeholder") or "Select ticket type…")
        view.add_item(PanelSelect(ph, opts, opener))
        has_select = True

    pb = cfg.get("panel_buttons") if isinstance(cfg.get("panel_buttons"), dict) else {}
    if pb.get("enabled", False) and not pb.get("paused"):
        flat = _flatten_buttons(cfg)
        # A select menu occupies an entire action row (weight 5), so it costs five
        # component slots, not one. Exceeding 5 rows x 5 slots makes discord.py raise
        # "could not find open space for item" and takes the panel down entirely.
        budget = MAX_COMPONENTS - (MAX_BUTTONS_PER_ROW if has_select else 0)
        if len(flat) > budget:
            log.warning("Panel has %s buttons; only the first %s are rendered.", len(flat), budget)
            flat = flat[:budget]

        for b in flat:
            bbd = dict(b)
            bid = _slug(str(bbd.get("id", "btn")))
            emoji = safe_emoji(bbd.get("emoji"))
            label = str(bbd.get("label", "Open")).strip()[:80]
            if not label and not emoji:
                # Discord requires a label or an emoji on every button.
                label = "Open"
            style = _style(str(bbd.get("style", "primary")))

            async def _cb(interaction: discord.Interaction) -> None:
                cur_cfg = await interaction.client.get_cfg()
                custom_id = ""
                try:
                    custom_id = str((interaction.data or {}).get("custom_id") or "")
                except Exception:
                    custom_id = ""
                # Resolve from the interaction payload first so a mis-dispatched view
                # instance (e.g. after a restart) can never open the wrong ticket type.
                d = _resolve_button_by_custom_id(cur_cfg, custom_id) or bbd
                if d.get("paused"):
                    return await interaction.response.send_message(
                        "This button is currently paused by administrators.",
                        ephemeral=True,
                    )
                tid = str(d.get("type_id") or d.get("id") or "support")[:100]
                cat = d.get("category_id")
                cat_i: Optional[int] = None
                try:
                    if cat is not None and str(cat).strip():
                        cat_i = int(cat)
                except (TypeError, ValueError):
                    cat_i = None
                await opener(
                    interaction,
                    tid,
                    source="button",
                    category_id_override=cat_i,
                )

            btn = discord.ui.Button(
                style=style,
                label=label or None,
                emoji=emoji,
                custom_id=f"{BTN_PREFIX}{bid}",
            )
            btn.callback = _cb  # type: ignore[method-assign]
            view.add_item(btn)
    return view


def generate_panel_preview_data(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return dictionary representation for dashboard previews."""
    dd = cfg.get("panel_dropdown") or {}
    pb = cfg.get("panel_buttons") or {}
    pe = cfg.get("panel_embed") or {}
    return {
        "title": cfg.get("panel_title", "WARRIOR TICKET"),
        "description": cfg.get("panel_description", ""),
        "color": cfg.get("panel_color", 0xC41E3A),
        "footer": cfg.get("panel_footer", "Warrior Ticket System"),
        "thumbnail_url": pe.get("thumbnail_url", ""),
        "image_url": pe.get("image_url", ""),
        "author_name": pe.get("author_name", ""),
        "author_icon_url": pe.get("author_icon_url", ""),
        "dropdown": {
            "enabled": dd.get("enabled", True),
            "placeholder": dd.get("placeholder", "Select ticket type…"),
            "options": dd.get("options", []),
        },
        "buttons": {
            "enabled": pb.get("enabled", False),
            "rows": pb.get("rows", []),
        },
    }
