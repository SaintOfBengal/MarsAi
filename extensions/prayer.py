"""Prayer times — attractive UI, as every extension must have.

/prayer [city] [country] — daily prayer times for any city.
Defaults to Dhaka, Bangladesh. Examples:
  /prayer            -> Dhaka
  /prayer chittagong -> Chittagong, Bangladesh
  /prayer london uk  -> London, United Kingdom

Source: Aladhan API (api.aladhan.com) — free, no key. Method 1
(University of Islamic Sciences, Karachi), the standard for
South Asia. Returns Fajr, Sunrise, Dhuhr, Asr, Maghrib, Isha,
Imsak, plus the Hijri date and the city's timezone.

UI (attractive by rule): the bot renders a Pillow image card —
deep-green + gold, city + both dates on top, the six prayer times
in clean rows, and the NEXT prayer highlighted in a gold pill with
a live countdown. A clean text card follows with the same times
and the next-prayer countdown, so the info is copyable too.

No API key, no storage. Pillow is required for the image card
(Termux route); if Pillow is missing the bot sends the text card
only, with the shared Termux Pillow message.
"""

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

API_URL = "https://api.aladhan.com/v1/timingsByCity"
METHOD = 1  # University of Islamic Sciences, Karachi (South Asia standard)

# Prayer rows shown on the card, in order. (key, label, emoji for the
# Telegram text card). The IMAGE card uses IMAGE_GLYPHS instead —
# DejaVu (the Pillow font) has no colour-emoji glyphs, so emoji
# render as tofu boxes in the image; these symbols all exist in
# DejaVu and render cleanly.
PRAYERS = [
    ("Fajr", "Fajr", "🌅"),
    ("Sunrise", "Sunrise", "☀️"),
    ("Dhuhr", "Dhuhr", "🌤️"),
    ("Asr", "Asr", "⛅"),
    ("Maghrib", "Maghrib", "🌇"),
    ("Isha", "Isha", "🌙"),
]
IMAGE_GLYPHS = {
    "Fajr": "◐",      # dawn, half circle
    "Sunrise": "☀",   # sun
    "Dhuhr": "★",     # midday, bright star
    "Asr": "☁",       # afternoon cloud
    "Maghrib": "◑",   # sunset, half circle
    "Isha": "☾",      # night moon
}
HEADER_GLYPH = "☪"  # star and crescent (DejaVu-safe)

# --- Fonts (same pattern as the Time clock card) ----------------------
BOT_FONTS = Path(__file__).resolve().parent.parent / "fonts"
_FONT_DIRS = [
    BOT_FONTS,
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts"),
    Path("/system/fonts"),
    Path("/data/data/com.termux/files/usr/share/fonts"),
]
_FONT_FILES = {
    True: ["DejaVuSans-Bold.ttf", "Roboto-Bold.ttf", "DroidSans-Bold.ttf",
           "DejaVuSans.ttf", "Roboto-Regular.ttf", "DroidSans.ttf"],
    False: ["DejaVuSans.ttf", "Roboto-Regular.ttf", "DroidSans.ttf",
            "DejaVuSans-Bold.ttf", "Roboto-Bold.ttf", "DroidSans-Bold.ttf"],
}


def _font(size, bold=True):
    from PIL import ImageFont

    for d in _FONT_DIRS:
        for name in _FONT_FILES[bold]:
            p = d / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _text_size(draw, text, font):
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


# --- Colours (deep green + gold, Islamic-inspired) --------------------
BG = (10, 38, 28)        # deep green
PANEL = (16, 56, 40)     # slightly lighter green panel
BORDER = (201, 162, 39)  # gold border
GOLD = (201, 162, 39)    # gold accent
WHITE = (255, 255, 255)
CREAM = (240, 230, 200)
MUTED = (150, 180, 165)
NEXT_BG = (201, 162, 39)  # gold pill for the next prayer
NEXT_TEXT = (10, 38, 28)


def _to_12h(hhmm: str) -> str:
    """'17:12' -> '5:12 PM'."""
    try:
        dt = datetime.strptime(hhmm.strip()[:5], "%H:%M")
    except ValueError:
        return hhmm
    return dt.strftime("%I:%M %p").lstrip("0")


def _parse_hhmm(hhmm: str):
    try:
        return datetime.strptime(hhmm.strip()[:5], "%H:%M").time()
    except ValueError:
        return None


def _next_prayer(timings: dict, tz_name: str):
    """(prayer_key, countdown_str) for the next prayer from now in
    the city's timezone. If all of today's prayers passed, next is
    Fajr tomorrow."""
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        return None, ""
    now = datetime.now(tz)
    today = now.date()
    order = ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]
    for key in order:
        t = _parse_hhmm(timings.get(key, ""))
        if t is None:
            continue
        dt = datetime.combine(today, t, tzinfo=tz)
        if dt > now:
            delta = dt - now
            return key, _countdown(delta)
    # All passed — Fajr tomorrow.
    t = _parse_hhmm(timings.get("Fajr", ""))
    if t is None:
        return None, ""
    dt = datetime.combine(today + timedelta(days=1), t, tzinfo=tz)
    return "Fajr", _countdown(dt - now)


def _countdown(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    h, rem = divmod(total, 3600)
    m = rem // 60
    if h > 0:
        return f"{h}h {m}m"
    return f"{m}m"


def _fetch_timings(city: str, country: str):
    """Aladhan timingsByCity. Returns the `data` dict, or raises
    RuntimeError with a clean message."""
    import requests

    try:
        r = requests.get(
            API_URL,
            params={"city": city, "country": country, "method": METHOD},
            timeout=20,
        )
    except Exception as e:
        raise RuntimeError(f"Could not reach the prayer-times service: {e}")
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("Prayer-times service returned an unreadable reply.")
    if r.status_code != 200 or data.get("code") != 200:
        msg = (data.get("data") or "") if isinstance(data, dict) else ""
        if isinstance(msg, str) and msg:
            raise RuntimeError(msg)
        raise RuntimeError(
            f"Could not find prayer times for {city}, {country}. "
            "Check the city name and try again.")
    return data["data"]


def _render_card(city: str, country: str, data: dict, next_key: str):
    """Beautiful prayer-times image card. Returns a Pillow Image."""
    from PIL import Image, ImageDraw

    timings = data["timings"]
    greg = data["date"]["readable"]  # e.g. '09 Dec 2026'
    hijri = data["date"]["hijri"]
    hijri_str = f"{hijri['day']} {hijri['month']['en']} {hijri['year']} AH"

    W, H = 900, 660
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, W - 1, H - 1], radius=28,
                           outline=BORDER, width=3)
    # Header: star-and-crescent glyph + city
    draw.text((40, 26), HEADER_GLYPH, font=_font(54, bold=True), fill=GOLD)
    draw.text((112, 30), city.title(), font=_font(46, bold=True), fill=WHITE)
    draw.text((112, 86), country.title(), font=_font(22), fill=MUTED)
    # Dates, right-aligned
    for i, line in enumerate([greg, hijri_str]):
        w, _ = _text_size(draw, line, _font(22, bold=(i == 0)))
        draw.text((W - 40 - w, 34 + i * 32), line,
                  font=_font(22, bold=(i == 0)),
                  fill=CREAM if i == 0 else MUTED)
    # Gold divider
    draw.line([(40, 140), (W - 40, 140)], fill=GOLD, width=2)
    # Prayer rows
    y = 168
    row_h = 72
    for key, label, glyph in PRAYERS:
        t12 = _to_12h(timings.get(key, ""))
        is_next = (key == next_key)
        if is_next:
            draw.rounded_rectangle([30, y - 8, W - 30, y + row_h - 16],
                                   radius=16, fill=NEXT_BG)
            name_fill, time_fill, glyph_fill = NEXT_TEXT, NEXT_TEXT, NEXT_TEXT
        else:
            name_fill, time_fill = CREAM, WHITE
            glyph_fill = GOLD
        draw.text((48, y), IMAGE_GLYPHS.get(key, "•"),
                  font=_font(30, bold=True), fill=glyph_fill)
        draw.text((100, y + 2), label, font=_font(30, bold=True), fill=name_fill)
        w, _ = _text_size(draw, t12, _font(30, bold=True))
        draw.text((W - 48 - w, y + 2), t12, font=_font(30, bold=True),
                  fill=time_fill)
        y += row_h
    # Footer: Imsak note
    imsak = _to_12h(timings.get("Imsak", ""))
    draw.text((40, H - 44),
              f"Imsak (Sehri ends): {imsak}  ·  Method: Karachi (South Asia)",
              font=_font(19), fill=MUTED)
    return img


def _text_card(city: str, country: str, data: dict, next_key: str,
               countdown: str) -> str:
    """Clean text card with the same times + next-prayer countdown."""
    timings = data["timings"]
    greg = data["date"]["readable"]
    hijri = data["date"]["hijri"]
    hijri_str = f"{hijri['day']} {hijri['month']['en']} {hijri['year']} AH"
    lines = [
        f"🕌 <b>Prayer Times — {city.title()}, {country.title()}</b>",
        f"📅 {greg}  ·  🌙 {hijri_str}",
        "",
    ]
    for key, label, glyph in PRAYERS:
        t12 = _to_12h(timings.get(key, ""))
        mark = "  ⏰ <b>next</b>" if key == next_key else ""
        lines.append(f"{glyph} <b>{label}:</b> {t12}{mark}")
    if next_key and countdown:
        lines.append("")
        lines.append(
            f"⏰ Next prayer: <b>{next_key} in {countdown}</b>")
    imsak = _to_12h(timings.get("Imsak", ""))
    lines.append(f"🌙 Imsak (Sehri ends): {imsak}")
    return "\n".join(lines)


async def prayer_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if args:
        # Last word is the country, the rest is the city.
        if len(args) >= 2:
            country = args[-1]
            city = " ".join(args[:-1])
        else:
            city, country = args[0], "Bangladesh"
    else:
        city, country = "Dhaka", "Bangladesh"
    status = await update.message.reply_text(
        f"🕌 Fetching prayer times for {city.title()}...")
    try:
        data = await _fetch_async(city, country)
    except RuntimeError as e:
        await status.edit_text(f"❌ {e}")
        return
    timings = data["timings"]
    tz_name = (data.get("meta") or {}).get("timezone") or "Asia/Dhaka"
    next_key, countdown = _next_prayer(timings, tz_name)
    text = _text_card(city, country, data, next_key, countdown)
    # Attractive image card first; text card follows. If Pillow is
    # missing, the text card alone is sent with the Termux hint.
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        await status.edit_text(
            text + "\n\n📷 Image card needs Pillow — install it in Termux "
            "(pkg install python-pillow) and restart the bot.",
            parse_mode="HTML",
        )
        return
    import io

    img = _render_card(city, country, data, next_key)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    buf.name = "prayer.png"
    await status.delete()
    await update.message.reply_photo(
        photo=buf, caption=text, parse_mode="HTML")


async def _fetch_async(city: str, country: str):
    """Run the blocking Aladhan fetch in a thread."""
    import asyncio

    return await asyncio.to_thread(_fetch_timings, city, country)


def register(app):
    app.add_handler(CommandHandler("prayer", prayer_cmd))
