"""Games — game deals, free games and Epic freebies.

Sources (all free, no key, no signup):
- CheapShark (cheapshark.com) — deals across all stores + free games.
  CheapShark REJECTS the default python-requests User-Agent with HTTP 400,
  so every call sends a custom UA header.
- Epic Games Store free games — the public freeGamesPromotions endpoint.
- FreeToGame (freetogame.com) — free-to-play games.

Commands: /games (hub), /deals (alias), /deal <game> (search).
Callbacks: game:*

Robustness: callback queries are answered first (never fatal if the
answer fails), API views show a loading state immediately so a slow
network can't make the button look dead, and every edit falls back to
sending a fresh message if editing the old one fails.
"""

import asyncio
import html
from datetime import datetime, timezone

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

UA = {"User-Agent": "MarsAiAssistant/1.0 (Telegram bot)"}

# CheapShark storeID -> name (from /api/1.0/stores, active stores)
STORES = {
    1: "Steam", 2: "GamersGate", 3: "GreenManGaming", 7: "GOG",
    13: "Uplay", 15: "Fanatical", 21: "WinGameStore", 23: "GameBillet",
    25: "Epic Games", 27: "Gamesplanet", 30: "IndieGala",
    32: "AllYouPlay", 35: "DreamGame",
}

EPIC_FREE_URL = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    "?locale=en-US&country=US&allowCountries=US"
)
EPIC_FREE_PAGE = "https://store.epicgames.com/en-US/free-games"
CS_DEALS = "https://www.cheapshark.com/api/1.0/deals"
CS_GAMES = "https://www.cheapshark.com/api/1.0/games"
F2P_URL = "https://www.freetogame.com/api/games"


# ---------- helpers ----------

def _get(url, params=None):
    return requests.get(url, params=params, headers=UA, timeout=15)


def _parse_iso(s):
    """Parse an ISO date like 2026-12-10T16:00:00.000Z into an aware datetime."""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _time_left(end_dt):
    """Human time left until end_dt, e.g. '2d 5h left'."""
    if not end_dt:
        return ""
    secs = int((end_dt - datetime.now(timezone.utc)).total_seconds())
    if secs <= 0:
        return "ended"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h left"
    if hours > 0:
        return f"{hours}h {mins}m left"
    return f"{mins}m left"


def _time_until(start_dt):
    """Human time until start_dt, e.g. 'starts in 1d 3h'."""
    if not start_dt:
        return ""
    secs = int((start_dt - datetime.now(timezone.utc)).total_seconds())
    if secs <= 0:
        return "starts soon"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"starts in {days}d {hours}h"
    if hours > 0:
        return f"starts in {hours}h {mins}m"
    return f"starts in {mins}m"


def _hub_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔥 Top Deals", callback_data="game:top"),
         InlineKeyboardButton("🆓 Free Games", callback_data="game:free")],
        [InlineKeyboardButton("🎮 Epic Free Games", callback_data="game:epic"),
         InlineKeyboardButton("💰 Steam Free", callback_data="game:steamfree")],
        [InlineKeyboardButton("🔍 Search a Game", callback_data="game:search")],
    ])


def _back_kb(refresh=None):
    row = []
    if refresh:
        row.append(InlineKeyboardButton("🔄 Refresh", callback_data=refresh))
    row.append(InlineKeyboardButton("« Back", callback_data="game:menu"))
    return InlineKeyboardMarkup([row])


def _hub_text():
    return (
        "<b>🎮 Games</b>\n\n"
        "Deals and free games from every major store — no key needed.\n\n"
        "🔥 <b>Top Deals</b> — best discounts right now, all stores.\n"
        "🆓 <b>Free Games</b> — every free game across Epic, Steam and more.\n"
        "🎮 <b>Epic Free Games</b> — this week's free Epic games + what's next.\n"
        "💰 <b>Steam Free</b> — Steam games free to keep for a limited time.\n\n"
        "<i>Tip: /deal &lt;game&gt; searches deals for any game.</i>"
    )


async def _safe_edit(query, text, reply_markup=None):
    """Edit the message; if editing fails, send a fresh message instead.

    This guarantees the user always sees something, even if the original
    message can't be edited (deleted, too old, or a transient API error).
    """
    try:
        # CallbackQuery has edit_message_text (NOT edit_text — Message only).
        await query.edit_message_text(text, reply_markup=reply_markup,
                                      parse_mode="HTML",
                                      disable_web_page_preview=True)
        return True
    except Exception:
        pass
    try:
        chat_id = query.message.chat_id if query.message else None
        if chat_id is None:
            return False
        await query.bot.send_message(chat_id, text, reply_markup=reply_markup,
                                     parse_mode="HTML",
                                     disable_web_page_preview=True)
        return True
    except Exception:
        return False


# ---------- data fetchers (run in a thread) ----------

def _top_deals():
    r = _get(CS_DEALS, params={"sortBy": "DealRating", "pageSize": 8})
    r.raise_for_status()
    return r.json()


def _free_steam():
    r = _get(CS_DEALS, params={"storeID": 1, "upperPrice": 0, "pageSize": 8})
    r.raise_for_status()
    return r.json()


def _search_games(title):
    r = _get(CS_GAMES, params={"title": title, "limit": 8})
    r.raise_for_status()
    return r.json()


def _epic_free():
    """Return (current_free, upcoming_free) lists of dicts."""
    r = _get(EPIC_FREE_URL)
    r.raise_for_status()
    els = r.json()["data"]["Catalog"]["searchStore"]["elements"]
    current, upcoming = [], []
    for e in els:
        title = e.get("title") or "Unknown"
        slug = None
        mappings = (e.get("catalogNs") or {}).get("mappings") or []
        if mappings:
            slug = mappings[0].get("pageSlug")
        prom = e.get("promotions") or {}
        for bucket, out in (("promotionalOffers", current),
                            ("upcomingPromotionalOffers", upcoming)):
            offers = prom.get(bucket) or []
            if not offers:
                continue
            inner = offers[0].get("promotionalOffers") or []
            if not inner:
                continue
            o = inner[0]
            disc = (o.get("discountSetting") or {}).get("discountPercentage")
            # Free = 100% off, i.e. discountPercentage == 0
            if disc != 0:
                continue
            out.append({
                "title": title,
                "slug": slug,
                "start": _parse_iso(o.get("startDate") or ""),
                "end": _parse_iso(o.get("endDate") or ""),
            })
    return current, upcoming


def _f2p_top():
    r = _get(F2P_URL, params={"sort-by": "popularity"})
    r.raise_for_status()
    return r.json()[:5]


# ---------- formatters ----------

def _fmt_deal(x):
    title = html.escape(x.get("title") or "?")
    sale = x.get("salePrice", "?")
    normal = x.get("normalPrice", "?")
    store = STORES.get(int(x.get("storeID") or 0), "Store")
    deal_id = x.get("dealID", "")
    link = f"https://www.cheapshark.com/redirect?dealID={deal_id}" if deal_id else ""
    try:
        s, n = float(sale), float(normal)
        pct = round((1 - s / n) * 100) if n > 0 else 0
    except Exception:
        pct = 0
    line = f"🎮 <a href=\"{link}\">{title}</a> — <b>${sale}</b>"
    if normal and str(normal) != str(sale):
        line += f" (was ${normal}, -{pct}%)"
    line += f" · {store}"
    return line


def _fmt_epic(g, when):
    title = html.escape(g["title"])
    if g["slug"]:
        link = f"https://store.epicgames.com/en-US/p/{g['slug']}"
    else:
        link = EPIC_FREE_PAGE
    line = f"🎮 <a href=\"{link}\">{title}</a>"
    if when == "current":
        line += f" — <b>FREE</b> · ⏳ {_time_left(g['end'])}"
    else:
        line += f" — <b>FREE</b> · {_time_until(g['start'])}"
    return line


# ---------- views ----------

async def _show_hub(target, edit=False):
    if edit:
        await _safe_edit(target, _hub_text(), reply_markup=_hub_kb())
    else:
        await target.reply_text(_hub_text(), reply_markup=_hub_kb(),
                                parse_mode="HTML")


async def _show_top(query):
    # Instant feedback first so a slow API can't make the button look dead.
    await _safe_edit(query, "⏳ Loading top deals...", reply_markup=_back_kb("game:top"))
    try:
        deals = await asyncio.to_thread(_top_deals)
    except Exception:
        await _safe_edit(
            query, "❌ Couldn't load deals right now. Try again in a moment.",
            reply_markup=_back_kb("game:top"))
        return
    if not deals:
        await _safe_edit(query, "❌ No deals found right now.",
                         reply_markup=_back_kb("game:top"))
        return
    lines = ["<b>🔥 Top Gaming Deals — All Stores</b>\n"]
    lines += [_fmt_deal(x) for x in deals]
    lines.append("\n<i>Prices in USD. Tap a title to open the deal.</i>")
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:top"))


async def _show_epic(query):
    await _safe_edit(query, "⏳ Loading Epic free games...",
                     reply_markup=_back_kb("game:epic"))
    try:
        current, upcoming = await asyncio.to_thread(_epic_free)
    except Exception:
        await _safe_edit(
            query, "❌ Couldn't load Epic free games right now. Try again in a moment.",
            reply_markup=_back_kb("game:epic"))
        return
    lines = ["<b>🎮 Epic Games — Free Games</b>\n"]
    if current:
        lines.append("<b>🆓 Free right now:</b>")
        lines += [_fmt_epic(g, "current") for g in current]
    else:
        lines.append("No free game live on Epic right now.")
    if upcoming:
        lines.append("\n<b>🔜 Coming next:</b>")
        lines += [_fmt_epic(g, "upcoming") for g in upcoming]
    lines.append(f"\n<a href=\"{EPIC_FREE_PAGE}\">Browse all free games on Epic</a>")
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:epic"))


async def _show_steamfree(query):
    await _safe_edit(query, "⏳ Loading Steam free games...",
                     reply_markup=_back_kb("game:steamfree"))
    try:
        deals = await asyncio.to_thread(_free_steam)
    except Exception:
        await _safe_edit(
            query, "❌ Couldn't load Steam free games right now. Try again in a moment.",
            reply_markup=_back_kb("game:steamfree"))
        return
    lines = ["<b>💰 Steam — Free to Keep (Limited Time)</b>\n"]
    if deals:
        lines += [_fmt_deal(x) for x in deals]
        lines.append("\n<i>These are free to keep — grab them before the offer ends.</i>")
    else:
        lines.append("No Steam game is free to keep right now.\n"
                     "Check back soon — free Steam games appear for a few days at a time.")
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:steamfree"))


async def _show_free(query):
    await _safe_edit(query, "⏳ Loading free games...",
                     reply_markup=_back_kb("game:free"))
    try:
        current, upcoming = await asyncio.to_thread(_epic_free)
    except Exception:
        current, upcoming = [], []
    try:
        steam = await asyncio.to_thread(_free_steam)
    except Exception:
        steam = []
    try:
        f2p = await asyncio.to_thread(_f2p_top)
    except Exception:
        f2p = []

    lines = ["<b>🆓 Free Games — Every Platform</b>\n"]
    lines.append("<b>🎮 Epic Games (free to keep):</b>")
    if current:
        lines += [_fmt_epic(g, "current") for g in current]
    else:
        lines.append("— none live right now")
    if upcoming:
        lines.append("\n<b>🔜 Next on Epic:</b>")
        lines += [_fmt_epic(g, "upcoming") for g in upcoming]
    lines.append("\n<b>💰 Steam (free to keep, limited time):</b>")
    if steam:
        lines += [_fmt_deal(x) for x in steam]
    else:
        lines.append("— none right now")
    lines.append("\n<b>🆓 Free to play (always free):</b>")
    if f2p:
        for g in f2p:
            t = html.escape(g.get("title") or "?")
            genre = html.escape(g.get("genre") or "")
            url = g.get("game_url") or ""
            lines.append(f"🎮 <a href=\"{url}\">{t}</a> · {genre}")
    else:
        lines.append("— couldn't load right now")
    lines.append(f"\n<a href=\"{EPIC_FREE_PAGE}\">Epic free games page</a>")
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:free"))


# ---------- commands ----------

async def games_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _show_hub(update.message)


async def deal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /deal <game name>\nExample: /deal elden ring")
        return
    title = " ".join(context.args)
    try:
        games = await asyncio.to_thread(_search_games, title)
    except Exception:
        await update.message.reply_text(
            "❌ Couldn't search right now. Try again in a moment.")
        return
    if not games:
        await update.message.reply_text(
            f"❌ No deals found for <b>{html.escape(title)}</b> — check the spelling.",
            parse_mode="HTML")
        return
    lines = [f"<b>🔍 Deals for {html.escape(title)}</b>\n"]
    for g in games:
        t = html.escape(g.get("external") or "?")
        cheap = g.get("cheapest", "?")
        deal_id = g.get("cheapestDealID", "")
        link = f"https://www.cheapshark.com/redirect?dealID={deal_id}" if deal_id else ""
        lines.append(f"🎮 <a href=\"{link}\">{t}</a> — cheapest <b>${cheap}</b>")
    await update.message.reply_text(
        "\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)


# ---------- callbacks ----------

async def games_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    # Answer first, and never let a failed answer kill the handler —
    # a stale/expired query ID must not make the button look dead.
    try:
        await query.answer()
    except Exception:
        pass
    data = query.data
    try:
        if data == "game:menu":
            await _show_hub(query, edit=True)
        elif data == "game:top":
            await _show_top(query)
        elif data == "game:epic":
            await _show_epic(query)
        elif data == "game:steamfree":
            await _show_steamfree(query)
        elif data == "game:free":
            await _show_free(query)
        elif data == "game:search":
            await _safe_edit(
                query,
                "🔍 Search a game:\nSend <code>/deal &lt;game name&gt;</code>\n"
                "Example: <code>/deal elden ring</code>",
                reply_markup=_back_kb())
    except Exception:
        # Last resort: make sure the user sees something.
        try:
            await query.bot.send_message(
                query.message.chat_id,
                "❌ Something went wrong loading that. Tap /games and try again.",
                parse_mode="HTML")
        except Exception:
            pass


def register(app):
    app.add_handler(CommandHandler("games", games_cmd))
    app.add_handler(CommandHandler("deals", games_cmd))
    app.add_handler(CommandHandler("deal", deal_cmd))
    app.add_handler(CallbackQueryHandler(games_callback, pattern="^game:"))
