"""Science & Space — ISS, people in space, NASA picture, facts.

/space — opens the Science & Space menu.

Sources (all free, NO keys, NO signup):
- ISS position + people in space: Open Notify (api.open-notify.org),
  free, no key.
- Astronomy Picture of the Day: NASA APOD with the public DEMO_KEY
  (no signup; rate-limited ~30/hour). If it 429s or returns a
  video, the bot says so cleanly instead of crashing.
- Space facts: built-in list, no API.

Buttons (callback prefix "sp:"):
- ISS Now, People in Space, Astronomy Picture, Space Fact.
"""
import asyncio
import html
import random
from datetime import datetime, timezone

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

ISS_NOW_URL = "http://api.open-notify.org/iss-now.json"
ASTROS_URL = "http://api.open-notify.org/astros.json"
APOD_URL = "https://api.nasa.gov/planetary/apod?api_key=DEMO_KEY"

SPACE_FACTS = [
    "🪐 A day on Venus is longer than a year on Venus — it takes "
    "243 Earth days to rotate once, but only 225 Earth days to orbit "
    "the Sun.",
    "🌌 There are more stars in the universe than grains of sand on "
    "all of Earth's beaches combined.",
    "👣 The footprints left by Apollo astronauts on the Moon will "
    "probably last 100 million years — there is no wind or water to "
    "erase them.",
    "🛰️ The International Space Station travels at about 28,000 "
    "km/h — it orbits Earth once every 90 minutes, so astronauts see "
    "16 sunrises and sunsets every day.",
    "🌑 The Moon is drifting away from Earth by about 3.8 cm every "
    "year.",
    "☀️ The Sun holds 99.86% of all the mass in our solar system. "
    "About 1.3 million Earths could fit inside it.",
    "🪐 Saturn would float in water — it is the only planet in our "
    "solar system less dense than water.",
    "💎 It rains diamonds on Neptune and Uranus — the extreme "
    "pressure turns carbon into solid diamonds deep inside.",
    "🌠 A neutron star is so dense that one teaspoon of it would "
    "weigh about a billion tonnes.",
    "🚀 Space is completely silent — there is no air to carry sound, "
    "so explosions and collisions make no noise at all.",
    "🌡️ The hottest planet is not Mercury but Venus — its thick "
    "atmosphere traps heat, reaching about 465°C.",
    "🛸 The first living creatures in space were fruit flies, sent up "
    "by the USA in 1947 — before any human or dog.",
    "🌍 Earth is the only known planet with life — and the only one "
    "not named after a god.",
    "🔭 Light from the Sun takes about 8 minutes and 20 seconds to "
    "reach Earth. When you look at the Sun, you see it as it was "
    "8 minutes ago.",
    "🌌 The largest known star, UY Scuti, is so big that about "
    "5 billion Suns could fit inside it.",
]


def _get_json(url, timeout=15):
    r = requests.get(url, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"API returned {r.status_code}")
    return r.json()


def _dhaka_time(ts):
    """Unix timestamp -> 'DD Mon YYYY, HH:MM' in Asia/Dhaka."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(
            ts, tz=timezone.utc).astimezone(
                ZoneInfo("Asia/Dhaka")).strftime("%d %b %Y, %H:%M")
    except Exception:
        return datetime.fromtimestamp(
            ts, tz=timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def _menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛰️ ISS Now", callback_data="sp:iss"),
         InlineKeyboardButton("👨‍🚀 People in Space",
                              callback_data="sp:people")],
        [InlineKeyboardButton("🌌 Astronomy Picture",
                              callback_data="sp:apod")],
        [InlineKeyboardButton("💡 Space Fact", callback_data="sp:fact")],
    ])


def _back_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data="sp:refresh")],
        [InlineKeyboardButton("« Back", callback_data="sp:menu")],
    ])


async def space_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🚀 <b>Science &amp; Space</b>\n\n"
        "Track the ISS, see who is in space right now, and explore "
        "the universe — no keys needed.",
        parse_mode="HTML", reply_markup=_menu_kb())


async def _show_iss(q):
    try:
        d = await asyncio.to_thread(_get_json, ISS_NOW_URL)
        pos = d.get("iss_position") or {}
        lat = pos.get("latitude", "?")
        lon = pos.get("longitude", "?")
        ts = d.get("timestamp")
        when = _dhaka_time(ts) if ts else "unknown"
        text = (
            "🛰️ <b>ISS — live position</b>\n\n"
            f"📍 Latitude: <code>{html.escape(str(lat))}</code>\n"
            f"📍 Longitude: <code>{html.escape(str(lon))}</code>\n"
            f"🕒 Updated: {html.escape(when)} (Dhaka)\n\n"
            f"🗺️ <a href=\"https://maps.google.com/?q={lat},{lon}\">"
            "See it on the map</a>\n\n"
            "<i>The ISS orbits Earth every ~90 minutes at 28,000 km/h.</i>"
        )
    except Exception as e:
        text = (f"❌ Couldn't load the ISS position right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Refresh",
                                  callback_data="sp:iss")],
            [InlineKeyboardButton("« Back", callback_data="sp:menu")],
        ]))


async def _show_people(q):
    try:
        d = await asyncio.to_thread(_get_json, ASTROS_URL)
        people = d.get("people") or []
        n = d.get("number", len(people))
        parts = [f"👨‍🚀 <b>People in Space — {n} right now</b>", ""]
        for p in people:
            name = html.escape(str(p.get("name", "?")))
            craft = html.escape(str(p.get("craft", "?")))
            parts.append(f"• <b>{name}</b> — {craft}")
        if not people:
            parts.append("<i>No data right now.</i>")
        text = "\n".join(parts)
    except Exception as e:
        text = (f"❌ Couldn't load who's in space right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Refresh",
                                  callback_data="sp:people")],
            [InlineKeyboardButton("« Back", callback_data="sp:menu")],
        ]))


async def _show_apod(q):
    try:
        d = await asyncio.to_thread(_get_json, APOD_URL)
    except Exception as e:
        await q.edit_message_text(
            "🌌 <b>Astronomy Picture of the Day</b>\n\n"
            f"❌ Couldn't load it right now: {e}\n"
            "The NASA demo key is rate-limited (~30/hour) — "
            "try again in a bit.",
            parse_mode="HTML", reply_markup=_back_kb())
        return
    title = html.escape(str(d.get("title", "Astronomy Picture")))
    expl = str(d.get("explanation", "") or "")
    if len(expl) > 900:
        expl = expl[:900].rsplit(" ", 1)[0] + "…"
    expl = html.escape(expl)
    media_type = (d.get("media_type") or "image").lower()
    url = d.get("url") or d.get("hdurl") or ""
    if media_type == "video" or not url:
        # A video (or no image) — show the title + link instead.
        await q.edit_message_text(
            f"🌌 <b>{title}</b>\n\n"
            f"{expl}\n\n"
            f"▶️ <a href=\"{html.escape(url)}\">Watch today's video</a>"
            if url else
            f"🌌 <b>{title}</b>\n\n{expl}",
            parse_mode="HTML", reply_markup=_back_kb())
        return
    caption = f"🌌 <b>{title}</b>\n\n{expl}"
    try:
        await q.message.reply_photo(
            photo=url, caption=caption, parse_mode="HTML",
            reply_markup=_menu_kb())
        await q.edit_message_text(
            "🌌 <b>Astronomy Picture of the Day</b>\n\n"
            "<i>Sent above 👆 — tap a button for more.</i>",
            parse_mode="HTML", reply_markup=_menu_kb())
    except Exception:
        # Photo send failed (bad URL etc.) — fall back to a link.
        await q.edit_message_text(
            f"🌌 <b>{title}</b>\n\n"
            f"{expl}\n\n"
            f"🖼️ <a href=\"{html.escape(url)}\">View today's picture</a>",
            parse_mode="HTML", reply_markup=_back_kb())


async def _show_fact(q):
    fact = random.choice(SPACE_FACTS)
    await q.edit_message_text(
        f"💡 <b>Space Fact</b>\n\n{html.escape(fact)}\n\n"
        "<i>Tap 💡 Space Fact again for another one.</i>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💡 Another Fact",
                                  callback_data="sp:fact")],
            [InlineKeyboardButton("« Back", callback_data="sp:menu")],
        ]))


async def space_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    try:
        await q.answer()
    except Exception:
        pass
    if data in ("sp:menu", "sp:refresh"):
        try:
            await q.edit_message_text(
                "🚀 <b>Science &amp; Space</b>\n\n"
                "Track the ISS, see who is in space right now, and "
                "explore the universe — no keys needed.",
                parse_mode="HTML", reply_markup=_menu_kb())
        except Exception:
            pass
        return
    if data == "sp:iss":
        await _show_iss(q)
        return
    if data == "sp:people":
        await _show_people(q)
        return
    if data == "sp:apod":
        await _show_apod(q)
        return
    if data == "sp:fact":
        await _show_fact(q)
        return


def register(app):
    app.add_handler(CommandHandler("space", space_cmd))
    app.add_handler(CallbackQueryHandler(
        space_callback, pattern="^sp:"))
