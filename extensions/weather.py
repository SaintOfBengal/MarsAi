"""Weather category: /weather — current weather + forecast.

Source: Open-Meteo (https://open-meteo.com) — free, no API key,
no signup, worldwide, accurate. Two calls:
- Geocoding (city name -> lat/lon/timezone)
- Forecast (current + daily, up to 16 days)

Usage:
- /weather              -> Dhaka, Bangladesh (default)
- /weather <city>       -> that city, anywhere in the world
- /weather <city> <country> -> city + country filter
  (e.g. /weather london uk, /weather chittagong)

Shows: temperature, feels like, condition, humidity, wind
(speed + compass direction + gusts), pressure, cloud cover,
precipitation, UV index, sunrise / sunset, and a daily
forecast. Forecast length is selectable: 7 or 15 days
(buttons re-render the card from the same data).

Honest limits:
- Open-Meteo's free forecast goes 16 days out, so a 30-day
  daily forecast is not available from any free source — the
  buttons offer 7 and 15 days. (A paid weather key would be
  needed for 30 days.)
- A photo card is rendered with Pillow (like /prayer, /price).
  Without Pillow you still get the full text card.
"""
import asyncio
import html
import io
import secrets
from datetime import datetime, timezone

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

try:
    from PIL import Image, ImageDraw, ImageFont
    _PIL = True
except Exception:
    _PIL = False

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT = 25

DEFAULT_CITY = "Dhaka"
DEFAULT_COUNTRY = "Bangladesh"

MAX_SEARCHES = 30
FORECAST_DAYS = 15  # fetched once; 7/15 buttons slice it

# sid -> {"place": {...}, "data": {...}, "days": int}
_WEATHER: dict = {}

# WMO weather codes -> (description, Pillow-safe symbol, Telegram emoji)
WMO = {
    0: ("Clear sky", "☀", "☀️"),
    1: ("Mainly clear", "☀", "🌤️"),
    2: ("Partly cloudy", "☁", "⛅"),
    3: ("Overcast", "☁", "☁️"),
    45: ("Fog", "≡", "🌫️"),
    48: ("Rime fog", "≡", "🌫️"),
    51: ("Light drizzle", "☂", "🌦️"),
    53: ("Drizzle", "☂", "🌦️"),
    55: ("Dense drizzle", "☂", "🌦️"),
    56: ("Freezing drizzle", "☂", "🌧️"),
    57: ("Freezing drizzle", "☂", "🌧️"),
    61: ("Light rain", "☂", "🌧️"),
    63: ("Rain", "☂", "🌧️"),
    65: ("Heavy rain", "☂", "🌧️"),
    66: ("Freezing rain", "☂", "🌧️"),
    67: ("Freezing rain", "☂", "🌧️"),
    71: ("Light snow", "❄", "🌨️"),
    73: ("Snow", "❄", "🌨️"),
    75: ("Heavy snow", "❄", "❄️"),
    77: ("Snow grains", "❄", "🌨️"),
    80: ("Light rain showers", "☂", "🌦️"),
    81: ("Rain showers", "☂", "🌧️"),
    82: ("Violent rain showers", "☂", "🌧️"),
    85: ("Snow showers", "❄", "🌨️"),
    86: ("Snow showers", "❄", "🌨️"),
    95: ("Thunderstorm", "⚡", "⛈️"),
    96: ("Thunderstorm + hail", "⚡", "⛈️"),
    99: ("Thunderstorm + hail", "⚡", "⛈️"),
}


def _wmo(code):
    return WMO.get(code, ("—", "•", "🌡️"))


def _compass(deg):
    try:
        d = float(deg)
    except (TypeError, ValueError):
        return ""
    dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return dirs[int((d + 11.25) % 360 // 22.5)]


def _fmt_num(x, nd=0):
    if x is None:
        return "—"
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_time(iso):
    """'2026-12-09T06:29' -> '06:29'."""
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(str(iso)).strftime("%H:%M")
    except ValueError:
        return str(iso)[11:16] if len(str(iso)) >= 16 else str(iso)


def _fmt_day(iso):
    """'2026-12-09' -> 'Wed 09 Dec'."""
    try:
        return datetime.fromisoformat(str(iso)).strftime("%a %d %b")
    except ValueError:
        return str(iso)


# ---- Open-Meteo (free, no key) ----

def _geocode(city: str, country: str | None):
    r = requests.get(GEOCODE_URL, params={
        "name": city, "count": 5, "language": "en", "format": "json"},
        timeout=_TIMEOUT)
    r.raise_for_status()
    results = (r.json() or {}).get("results") or []
    if not results:
        return None
    if country:
        c = country.strip().lower()
        for x in results:
            if (c in (x.get("country") or "").lower()
                    or c == (x.get("country_code") or "").lower()):
                return x
    return results[0]


def _fetch_weather(lat, lon, tz, days=FORECAST_DAYS):
    r = requests.get(FORECAST_URL, params={
        "latitude": lat, "longitude": lon, "timezone": tz,
        "forecast_days": days,
        "current": ("temperature_2m,relative_humidity_2m,"
                    "apparent_temperature,is_day,precipitation,"
                    "weather_code,cloud_cover,pressure_msl,"
                    "wind_speed_10m,wind_direction_10m,wind_gusts_10m"),
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_sum,precipitation_probability_max,"
                  "wind_speed_10m_max,wind_gusts_10m_max,"
                  "sunrise,sunset,uv_index_max"),
    }, timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def _new_sid() -> str:
    while True:
        sid = secrets.token_hex(3)
        if sid not in _WEATHER:
            return sid


def _store_weather(place, data, days=7) -> str:
    if len(_WEATHER) >= MAX_SEARCHES:
        _WEATHER.pop(next(iter(_WEATHER)))
    sid = _new_sid()
    _WEATHER[sid] = {"place": place, "data": data, "days": days}
    return sid


# ---- Pillow photo card ----

def _font(size, bold=False):
    """DejaVu (same pattern as prayer.py / crypto.py)."""
    from pathlib import Path
    names = (["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold
             else ["DejaVuSans.ttf", "DejaVuSans-Bold.ttf"])
    for name in names:
        for base in ("/usr/share/fonts", "/system/fonts"):
            p = Path(base) / "truetype" / "dejavu" / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    pass
    return ImageFont.load_default(size)


def _render_card(place, data, days):
    """Pillow weather card (900px wide, height fits the forecast).
    Returns PNG bytes, or None when Pillow is missing."""
    if not _PIL:
        return None
    cur = data.get("current") or {}
    daily = data.get("daily") or {}
    n_days = len(daily.get("time", []))
    show = min(max(days, 1), n_days)

    W = 900
    # Header 92, current 170, stats 96, sun 44, forecast head 44,
    # rows 46 each, footer 44, padding.
    H = 92 + 170 + 96 + 44 + 44 + 46 * show + 44 + 28

    # Deep sky blue theme.
    BG = (13, 42, 84)
    PANEL = (19, 58, 110)
    GOLD = (255, 200, 60)
    CYAN = (120, 210, 255)
    WHITE = (255, 255, 255)
    MUTED = (190, 205, 225)
    LINE = (255, 255, 255, 40)

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img, "RGBA")
    # Subtle top band.
    d.rectangle([0, 0, W, 92], fill=PANEL)
    d.line([(0, 92), (W, 92)], fill=LINE, width=2)

    name = place.get("name", "?")
    country = place.get("country", "")
    tz = data.get("timezone") or place.get("timezone") or ""
    now = cur.get("time") or ""
    try:
        when = datetime.fromisoformat(str(now)).strftime("%a %d %b, %H:%M")
    except ValueError:
        when = str(now)
    f_big = _font(40, bold=True)
    f_med = _font(26, bold=True)
    f_small = _font(22)
    f_tiny = _font(20)

    d.text((28, 16), f"{name}, {country}", font=f_big, fill=WHITE)
    d.text((28, 58), f"{when}  •  {tz}", font=f_small, fill=MUTED)

    # Current block.
    code = cur.get("weather_code")
    desc, sym, _emoji = _wmo(code)
    temp = _fmt_num(cur.get("temperature_2m"), 0)
    feels = _fmt_num(cur.get("apparent_temperature"), 0)
    d.text((28, 118), sym, font=_font(96, bold=True), fill=GOLD)
    d.text((150, 118), f"{temp}°C", font=_font(96, bold=True), fill=WHITE)
    d.text((150, 216), f"{desc}  •  Feels like {feels}°C",
           font=f_med, fill=CYAN)

    # Day / night pill (top right).
    is_day = cur.get("is_day")
    pill = "DAYTIME" if is_day == 1 else "NIGHTTIME" if is_day == 0 else ""
    if pill:
        pw = 170
        d.rounded_rectangle([W - pw - 28, 120, W - 28, 162],
                            radius=21, fill=GOLD)
        d.text((W - pw - 28 + 22, 128), pill, font=_font(22, bold=True),
               fill=(20, 30, 50))

    # Stats grid: humidity / wind / gusts / pressure.
    y = 92 + 170 + 12
    stats = [
        ("Humidity", f"{_fmt_num(cur.get('relative_humidity_2m'), 0)}%"),
        ("Wind", f"{_fmt_num(cur.get('wind_speed_10m'), 0)} km/h "
                 f"{_compass(cur.get('wind_direction_10m'))}"),
        ("Gusts", f"{_fmt_num(cur.get('wind_gusts_10m'), 0)} km/h"),
        ("Pressure", f"{_fmt_num(cur.get('pressure_msl'), 0)} hPa"),
    ]
    x = 28
    col_w = (W - 56) // 4
    for label, val in stats:
        d.text((x, y), label, font=f_tiny, fill=MUTED)
        d.text((x, y + 26), val, font=_font(26, bold=True), fill=WHITE)
        x += col_w

    # Sunrise / sunset + UV + precip.
    y2 = y + 96 - 12
    d.line([(28, y2), (W - 28, y2)], fill=LINE, width=2)
    sun = daily.get("sunrise") or [None]
    set_ = daily.get("sunset") or [None]
    uv = daily.get("uv_index_max") or [None]
    precip = cur.get("precipitation")
    sun_txt = (f"Sunrise { _fmt_time(sun[0]) }   •   Sunset "
               f"{_fmt_time(set_[0])}   •   UV max "
               f"{_fmt_num(uv[0], 1)}   •   Precip "
               f"{_fmt_num(precip, 1)} mm")
    d.text((28, y2 + 12), sun_txt, font=f_small, fill=MUTED)

    # Forecast header.
    y3 = y2 + 44 + 8
    d.text((28, y3), f"{show}-day forecast", font=f_med, fill=WHITE)
    d.text((590, y3), "Rain · Wind", font=f_small, fill=MUTED)
    hl_head = "High / Low"
    hl_hw = d.textlength(hl_head, font=f_small)
    d.text((W - 28 - hl_hw, y3), hl_head, font=f_small, fill=MUTED)

    # Forecast rows.
    times = daily.get("time", [])
    codes = daily.get("weather_code", [])
    tmax = daily.get("temperature_2m_max", [])
    tmin = daily.get("temperature_2m_min", [])
    pp = daily.get("precipitation_probability_max", [])
    wmax = daily.get("wind_speed_10m_max", [])
    y4 = y3 + 44
    f_row = _font(24, bold=True)
    for i in range(show):
        if i >= len(times):
            break
        _d, s, _e = _wmo(codes[i] if i < len(codes) else None)
        row_y = y4 + 46 * i
        if i % 2 == 0:
            d.rectangle([0, row_y, W, row_y + 46], fill=(255, 255, 255, 8))
        d.text((28, row_y + 8), _fmt_day(times[i]), font=f_small, fill=WHITE)
        d.text((250, row_y + 8), s, font=_font(26, bold=True), fill=GOLD)
        d.text((300, row_y + 8), _d, font=f_small, fill=MUTED)
        # Rain % + wind, middle column (labelled in the header).
        p = pp[i] if i < len(pp) else None
        w = wmax[i] if i < len(wmax) else None
        mid = []
        if p is not None:
            mid.append(f"{_fmt_num(p, 0)}%")
        if w is not None:
            mid.append(f"{_fmt_num(w, 0)} km/h")
        if mid:
            d.text((590, row_y + 8), " · ".join(mid),
                   font=_font(20), fill=MUTED)
        # High / Low, right-aligned.
        hi = _fmt_num(tmax[i] if i < len(tmax) else None, 0)
        lo = _fmt_num(tmin[i] if i < len(tmin) else None, 0)
        hl = f"{hi}° / {lo}°"
        hl_w = d.textlength(hl, font=f_row)
        d.text((W - 28 - hl_w, row_y + 8), hl, font=f_row, fill=WHITE)

    # Footer.
    fy = H - 44
    d.line([(28, fy), (W - 28, fy)], fill=LINE, width=2)
    d.text((28, fy + 10), "Source: Open-Meteo  •  Free, no key",
           font=f_tiny, fill=MUTED)
    foot = "Mars Ai Assistant"
    fw = d.textlength(foot, font=f_tiny)
    d.text((W - 28 - fw, fy + 10), foot, font=f_tiny, fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ---- Text card ----

def _text_card(place, data, days):
    cur = data.get("current") or {}
    daily = data.get("daily") or {}
    n_days = len(daily.get("time", []))
    show = min(max(days, 1), n_days)
    name = place.get("name", "?")
    country = place.get("country", "")
    code = cur.get("weather_code")
    desc, _sym, emoji = _wmo(code)
    temp = _fmt_num(cur.get("temperature_2m"), 0)
    feels = _fmt_num(cur.get("apparent_temperature"), 0)
    now = cur.get("time") or ""
    try:
        when = datetime.fromisoformat(str(now)).strftime("%a %d %b, %H:%M")
    except ValueError:
        when = str(now)

    lines = [
        f"{emoji} <b>{html.escape(name)}, {html.escape(country)}</b>",
        f"<i>{when}</i>",
        "",
        f"<b>{temp}°C</b> — {html.escape(desc)}",
        f"Feels like {feels}°C",
        "",
        f"💧 Humidity: {_fmt_num(cur.get('relative_humidity_2m'), 0)}%",
        (f"💨 Wind: {_fmt_num(cur.get('wind_speed_10m'), 0)} km/h "
         f"{_compass(cur.get('wind_direction_10m'))} "
         f"(gusts {_fmt_num(cur.get('wind_gusts_10m'), 0)} km/h)"),
        f"🧭 Pressure: {_fmt_num(cur.get('pressure_msl'), 0)} hPa",
        f"☁️ Cloud cover: {_fmt_num(cur.get('cloud_cover'), 0)}%",
        f"🌧️ Precipitation: {_fmt_num(cur.get('precipitation'), 1)} mm",
    ]
    sun = daily.get("sunrise") or [None]
    set_ = daily.get("sunset") or [None]
    uv = daily.get("uv_index_max") or [None]
    lines.append(
        f"🌅 Sunrise {_fmt_time(sun[0])}  •  🌇 Sunset {_fmt_time(set_[0])}")
    lines.append(f"🔆 UV index (max): {_fmt_num(uv[0], 1)}")
    lines.append("")
    lines.append(f"📅 <b>{show}-day forecast</b>")
    times = daily.get("time", [])
    codes = daily.get("weather_code", [])
    tmax = daily.get("temperature_2m_max", [])
    tmin = daily.get("temperature_2m_min", [])
    pp = daily.get("precipitation_probability_max", [])
    wmax = daily.get("wind_speed_10m_max", [])
    for i in range(show):
        if i >= len(times):
            break
        _d, _s, e = _wmo(codes[i] if i < len(codes) else None)
        hi = _fmt_num(tmax[i] if i < len(tmax) else None, 0)
        lo = _fmt_num(tmin[i] if i < len(tmin) else None, 0)
        p = pp[i] if i < len(pp) else None
        w = wmax[i] if i < len(wmax) else None
        extra = f" · {_fmt_num(p, 0)}% rain" if p is not None else ""
        if w is not None:
            extra += f" · wind {_fmt_num(w, 0)} km/h"
        lines.append(
            f"{e} {_fmt_day(times[i])}: {hi}° / {lo}° — {_d}{extra}")
    lines.append("")
    lines.append("<i>Source: Open-Meteo.  "
        
                 "</i>")
    return "\n".join(lines)


def _days_keyboard(sid: str, days: int):
    rows = [[
        InlineKeyboardButton(
            ("✅ " if days == 7 else "") + "📅 7 days",
            callback_data=f"weather:days:{sid}:7"),
        InlineKeyboardButton(
            ("✅ " if days == 15 else "") + "📅 15 days",
            callback_data=f"weather:days:{sid}:15"),
    ]]
    return InlineKeyboardMarkup(rows)


def _parse_place(args: list):
    """Return (city, country or None). Last word is the country
    when two or more words are given (same as /prayer)."""
    if not args:
        return DEFAULT_CITY, DEFAULT_COUNTRY
    if len(args) == 1:
        return args[0], None
    return " ".join(args[:-1]), args[-1]


async def _reply_weather(update, place, data, sid, days):
    """Send the photo card + text caption, with the 7/15 buttons."""
    png = None
    try:
        png = await asyncio.to_thread(_render_card, place, data, days)
    except Exception:
        png = None
    caption = _text_card(place, data, days)
    kb = _days_keyboard(sid, days)
    if png:
        try:
            await update.message.reply_photo(
                photo=io.BytesIO(png), caption=caption,
                parse_mode="HTML", reply_markup=kb)
            return
        except BadRequest:
            pass
    # No Pillow (or photo failed): text card only.
    if not _PIL:
        caption += ("\n\n<i>No image card — Pillow is missing. "
                    "In Termux: pkg install python-pillow, then restart.</i>")
    try:
        await update.message.reply_text(
            caption, parse_mode="HTML", reply_markup=kb)
    except BadRequest:
        await update.message.reply_text(caption, reply_markup=kb)


async def weather_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    city, country = _parse_place(context.args or [])
    status = await update.message.reply_text(
        f"🌤️ Checking weather for {city}...")
    try:
        place = await asyncio.to_thread(_geocode, city, country)
        if not place:
            await status.edit_text(
                f"❌ City not found: {city}\n\n"
                "Try /weather dhaka or /weather london uk")
            return
        data = await asyncio.to_thread(
            _fetch_weather, place["latitude"], place["longitude"],
            place.get("timezone") or "auto")
    except Exception as e:
        await status.edit_text(f"❌ Weather lookup failed: {e}")
        return
    sid = _store_weather(place, data, days=7)
    try:
        await status.delete()
    except Exception:
        pass
    await _reply_weather(update, place, data, sid, days=7)


async def weather_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    if len(parts) != 4:
        return
    sid = parts[2]
    try:
        days = int(parts[3])
    except ValueError:
        return
    if days not in (7, 15):
        days = 7
    entry = _WEATHER.get(sid)
    if not entry:
        try:
            await q.answer("This weather card expired — run /weather again.")
        except Exception:
            pass
        return
    try:
        await q.answer(f"Showing {days}-day forecast...")
    except Exception:
        pass
    entry["days"] = days
    place, wdata = entry["place"], entry["data"]
    png = None
    try:
        png = await asyncio.to_thread(_render_card, place, wdata, days)
    except Exception:
        png = None
    caption = _text_card(place, wdata, days)
    kb = _days_keyboard(sid, days)
    try:
        if png:
            await q.edit_message_media(
                media=__import__("telegram").InputMediaPhoto(
                    media=io.BytesIO(png), caption=caption,
                    parse_mode="HTML"),
                reply_markup=kb)
        else:
            await q.edit_message_caption(
                caption=caption, parse_mode="HTML", reply_markup=kb)
    except BadRequest:
        # Media edit failed (e.g. message was text-only): send fresh.
        try:
            await q.message.reply_photo(
                photo=io.BytesIO(png), caption=caption,
                parse_mode="HTML", reply_markup=kb)
        except Exception:
            pass
    except Exception:
        pass


def register(app):
    app.add_handler(CommandHandler("weather", weather_cmd))
    app.add_handler(CallbackQueryHandler(
        weather_callback, pattern="^weather:days:"))
