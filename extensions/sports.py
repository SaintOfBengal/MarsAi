"""Live Sports — accurate live match data.

/sports — hot live + upcoming matches, then pick a sport.
/live   — alias for the same menu.

Sources (all free, NO keys, NO signup — fully apiless):
- Football + Basketball: ESPN site API.
  Verified live: EPL, La Liga, NBA scoreboards return real data.
- Cricket: SportScore widget API (sportscore.com).
  No key, no signup — just call it. Free tier ~10,000
  requests/day per IP. Live + upcoming + finished matches.
  (CricketLiveAPI was REMOVED 2026-12-09: its free plan 403s
  on every endpoint, so it was useless. SportScore replaces it.)

What you get: live scores, match status (live / HT / FT /
scheduled), kick-off times, and a Refresh button.
"""
import asyncio
import html
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

ESPN = "https://site.api.espn.com/apis/site/v2/sports"
SPORTSCORE = "https://sportscore.com/api/widget/matches/"

# Football leagues (ESPN slugs).
LEAGUES = [
    ("eng.1", "🏴󐁧󐁢󐁥󐁮󐁧󐁿 Premier League"),
    ("esp.1", "🇪🇸 La Liga"),
    ("ita.1", "🇮🇹 Serie A"),
    ("ger.1", "🇩🇪 Bundesliga"),
    ("fra.1", "🇫🇷 Ligue 1"),
    ("uefa.champions", "⭐ Champions League"),
    ("uefa.europa", "🏆 Europa League"),
]
LEAGUE_NAMES = dict(LEAGUES)
NBA_LEAGUE = ("nba", "🏀 NBA")


def _get_json(url, headers=None, timeout=20):
    r = requests.get(url, headers=headers or {}, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"API returned {r.status_code}")
    return r.json()


# ---- ESPN (football + basketball) ----

def _espn_scoreboard(sport, league):
    """Return the raw ESPN scoreboard JSON for a league."""
    return _get_json(f"{ESPN}/{sport}/{league}/scoreboard")


def _espn_recent(sport, league, days=7, limit=10):
    """Finished matches from the last `days` days (most recent
    first). Fetches each day's scoreboard in parallel — some days
    have no matches, so a few days back is needed to get results."""
    today = datetime.utcnow().date()

    def _one(day_offset):
        d = (today - timedelta(days=day_offset)).strftime("%Y%m%d")
        try:
            data = _get_json(
                f"{ESPN}/{sport}/{league}/scoreboard?dates={d}")
        except Exception:
            return []
        out = []
        for e in data.get("events", []):
            state = ((e.get("status") or {}).get("type") or {}).get(
                "state", "")
            if state == "post":
                out.append(e)
        return out

    with ThreadPoolExecutor(max_workers=7) as ex:
        results = list(ex.map(_one, range(1, days + 1)))
    events = [e for day in results for e in day]
    # Most recent first (ESPN returns them oldest-first per day,
    # and days are oldest-last, so reverse the whole list).
    events.sort(key=lambda e: e.get("date", ""), reverse=True)
    return events[:limit]


def _fmt_espn_event(e):
    """One match as a clean line. Returns (line, is_live)."""
    comps = (e.get("competitions") or [{}])[0]
    teams = comps.get("competitors") or []
    home = next((t for t in teams if t.get("homeAway") == "home"),
                teams[0] if teams else {})
    away = next((t for t in teams if t.get("homeAway") == "away"),
                teams[1] if len(teams) > 1 else {})
    hn = (home.get("team") or {}).get("shortDisplayName", "?")
    an = (away.get("team") or {}).get("shortDisplayName", "?")
    hs = home.get("score")
    as_ = away.get("score")
    status = e.get("status") or {}
    stype = status.get("type") or {}
    state = stype.get("state", "")  # pre / in / post
    desc = stype.get("description", "")
    clock = status.get("displayClock") or ""
    detail = stype.get("shortDetail") or desc
    # Kick-off time for scheduled matches (ESPN gives UTC —
    # convert to Dhaka, Mars's timezone).
    when = ""
    if state == "pre":
        try:
            from zoneinfo import ZoneInfo
            dt = datetime.fromisoformat(
                e.get("date", "").replace("Z", "+00:00"))
            when = dt.astimezone(ZoneInfo("Asia/Dhaka")).strftime(
                "%d %b %H:%M")
        except Exception:
            when = ""
    if state == "in":
        mark = "🔴 LIVE"
        score = f"{hs if hs is not None else 0} - {as_ if as_ is not None else 0}"
        extra = f" · {clock}" if clock else ""
        return f"{mark}  <b>{html.escape(hn)} {score} {html.escape(an)}</b>{extra}", True
    if state == "post":
        score = f"{hs if hs is not None else 0} - {as_ if as_ is not None else 0}"
        return f"✅  <b>{html.escape(hn)} {score} {html.escape(an)}</b> · FT", False
    # Scheduled.
    t = f" · {when}" if when else ""
    return f"🕒  {html.escape(hn)} vs {html.escape(an)}{t}", False


def _espn_card(title, events):
    """Build the text card for a league. Live first, then
    scheduled, then finished."""
    live, sched, done = [], [], []
    for e in events:
        line, is_live = _fmt_espn_event(e)
        state = ((e.get("status") or {}).get("type") or {}).get("state", "")
        if is_live:
            live.append(line)
        elif state == "post":
            done.append(line)
        else:
            sched.append(line)
    parts = [f"<b>{html.escape(title)}</b>", ""]
    if live:
        parts.append("🔴 <b>Live now</b>")
        parts.extend(live)
        parts.append("")
    if sched:
        parts.append("🕒 <b>Upcoming</b>")
        parts.extend(sched[:12])
        parts.append("")
    if done:
        parts.append("✅ <b>Results</b>")
        parts.extend(done[:8])
        parts.append("")
    if not (live or sched or done):
        parts.append("<i>No matches today.</i>")
    parts.append("<i>Tap 🔄 Refresh for the latest score. "
                 "Times are in your local time.</i>")
    return "\n".join(parts).strip()


# ---- Hot view: live + upcoming across all sports ----

def _fetch_hot_data():
    """Fetch today's scoreboards for every football league + NBA
    in parallel, plus the (cached) cricket list. Returns
    (live_lines, upcoming_lines) — each a list of card lines."""
    def _one(args):
        sport, league = args
        try:
            return _espn_scoreboard(sport, league).get("events", [])
        except Exception:
            return []

    jobs = [("soccer", code) for code, _ in LEAGUES]
    jobs.append(("basketball", "nba"))
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(_one, jobs))
    live, upcoming = [], []
    for events in results:
        for e in events:
            state = ((e.get("status") or {}).get("type") or {}).get(
                "state", "")
            line, is_live = _fmt_espn_event(e)
            if is_live:
                live.append(line)
            elif state == "pre":
                upcoming.append(line)
    # Cricket (SportScore, cached 60s).
    try:
        clive, cupcoming, _ = _split_cricket(_sportscore_cricket())
        for m in clive:
            line, _ = _fmt_cricket(m)
            live.append(line)
        for m in cupcoming:
            line, _ = _fmt_cricket(m)
            upcoming.append(line)
    except Exception:
        pass
    return live, upcoming


def _hot_card(live, upcoming):
    """The /sports landing card: hot ongoing + upcoming matches."""
    parts = ["<b>🏟️ Live Sports</b>", ""]
    if live:
        parts.append("🔥 <b>Hot — ongoing now</b>")
        parts.extend(live[:10])
        parts.append("")
    else:
        parts.append("<i>No match live right now.</i>")
        parts.append("")
    if upcoming:
        parts.append("🕒 <b>Upcoming</b>")
        parts.extend(upcoming[:10])
        parts.append("")
    parts.append("<i>Pick a sport below for full fixtures, results "
                 "and recent matches.</i>")
    return "\n".join(parts).strip()


# ---- Cricket (SportScore — keyless, no signup) ----
# SportScore widget API: GET /api/widget/matches/?sport=cricket
# returns {"sport": "cricket", "count": N, "matches": [...]}.
# Each match: home/away (names), home_score/away_score (e.g. "68/10"
# or "-" when not available), status ("live"/"finished"/"upcoming"),
# status_text, time (ISO UTC), competition, country, url.
# Free tier ~10,000 requests/day per IP. A 60-second in-memory
# cache keeps us well under it and avoids 429s on rapid taps.

_CRICKET_CACHE = {"at": 0.0, "matches": []}
_CRICKET_CACHE_TTL = 60.0


def _sportscore_cricket():
    """Fetch the cricket match list from SportScore (keyless).
    Returns a list of match dicts. Cached 60s."""
    now = time.monotonic()
    if now - _CRICKET_CACHE["at"] < _CRICKET_CACHE_TTL \
            and _CRICKET_CACHE["matches"]:
        return _CRICKET_CACHE["matches"]
    d = _get_json(f"{SPORTSCORE}?sport=cricket&limit=100")
    matches = d.get("matches", []) if isinstance(d, dict) else []
    if matches:
        _CRICKET_CACHE["at"] = now
        _CRICKET_CACHE["matches"] = matches
    return matches


def _split_cricket(matches):
    """Split SportScore cricket matches into live / upcoming /
    finished lists."""
    live, upcoming, finished = [], [], []
    for m in matches:
        st = (m.get("status") or "").lower()
        if st == "live":
            live.append(m)
        elif st in ("finished", "complete", "completed"):
            finished.append(m)
        else:
            upcoming.append(m)
    return live, upcoming, finished


def _fmt_cricket(m):
    """One cricket match as a clean line. Returns (line, is_live)."""
    t1 = m.get("home") or "?"
    t2 = m.get("away") or "?"
    s1 = (m.get("home_score") or "").strip()
    s2 = (m.get("away_score") or "").strip()
    comp = (m.get("competition") or "").strip()
    st = (m.get("status") or "").lower()
    is_live = st == "live"
    head = f"<b>{html.escape(str(t1))} vs {html.escape(str(t2))}</b>"
    if is_live:
        if s1 and s1 != "-" or s2 and s2 != "-":
            score = f"{s1} - {s2}".strip(" -")
            line = f"🔴 LIVE  {head}\n    {html.escape(score)}"
        else:
            line = f"🔴 LIVE  {head}"
    elif st in ("finished", "complete", "completed"):
        if s1 and s1 != "-" or s2 and s2 != "-":
            score = f"{s1} - {s2}".strip(" -")
            line = f"✅  {head} · {html.escape(score)}"
        else:
            line = f"✅  {head} · FT"
    else:
        when = ""
        try:
            from zoneinfo import ZoneInfo
            dt = datetime.fromisoformat(
                (m.get("time") or "").replace("Z", "+00:00"))
            when = dt.astimezone(ZoneInfo("Asia/Dhaka")).strftime(
                "%d %b %H:%M")
        except Exception:
            when = ""
        line = f"🕒  {head}" + (f" · {when}" if when else "")
    if comp:
        line += f"\n    <i>{html.escape(comp)}</i>"
    return line, is_live


def _cricket_card(live, upcoming):
    parts = ["<b>🏏 Cricket — Live</b>", ""]
    if live:
        parts.append("🔴 <b>Live now</b>")
        for m in live:
            line, _ = _fmt_cricket(m)
            parts.append(line)
        parts.append("")
    else:
        parts.append("<i>No live match right now.</i>")
        parts.append("")
    if upcoming:
        parts.append("🕒 <b>Upcoming</b>")
        for m in upcoming[:10]:
            line, _ = _fmt_cricket(m)
            parts.append(line)
        parts.append("")
    parts.append("<i>Tap 🔄 Refresh for the latest score, or "
                 "📅 Recent for finished matches.</i>")
    return "\n".join(parts).strip()


def _recent_card(title, events):
    """Card for finished matches (ESPN events, most recent first)."""
    parts = [f"<b>{html.escape(title)} — 📅 Recent</b>", ""]
    if not events:
        parts.append("<i>No finished matches in the last 7 days.</i>")
    else:
        for e in events:
            line, _ = _fmt_espn_event(e)
            # Prefix with the date so a multi-day list reads clearly.
            try:
                from zoneinfo import ZoneInfo
                dt = datetime.fromisoformat(
                    e.get("date", "").replace("Z", "+00:00"))
                day = dt.astimezone(ZoneInfo("Asia/Dhaka")).strftime(
                    "%d %b")
            except Exception:
                day = ""
            parts.append(f"{line}  <i>· {day}</i>" if day else line)
        parts.append("")
    parts.append("<i>Tap 🔄 Refresh for the latest score.</i>")
    return "\n".join(parts).strip()


def _cricket_recent_card(recent):
    parts = ["<b>🏏 Cricket — 📅 Recent</b>", ""]
    if not recent:
        parts.append("<i>No recently finished matches.</i>")
    else:
        for m in recent[:10]:
            line, _ = _fmt_cricket(m)
            parts.append(line)
        parts.append("")
    parts.append("<i>Tap 🔄 Refresh for the latest score.</i>")
    return "\n".join(parts).strip()


# ---- Keyboards ----

def _menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚽ Football", callback_data="spt:fb"),
         InlineKeyboardButton("🏏 Cricket", callback_data="spt:cr")],
        [InlineKeyboardButton("🏀 Basketball", callback_data="spt:bb")],
        [InlineKeyboardButton("🔄 Refresh", callback_data="spt:hot")],
    ])


def _fb_kb():
    rows = []
    for i in range(0, len(LEAGUES), 2):
        row = [InlineKeyboardButton(
            LEAGUE_NAMES[code], callback_data=f"spt:fb:{code}")
            for code, _ in LEAGUES[i:i + 2]]
        rows.append(row)
    rows.append([InlineKeyboardButton("« Back", callback_data="spt:menu")])
    return InlineKeyboardMarkup(rows)


def _back_refresh_kb(back_cb, refresh_cb, recent_cb=None):
    rows = [[InlineKeyboardButton("🔄 Refresh",
                                  callback_data=refresh_cb)]]
    if recent_cb:
        rows[0].append(InlineKeyboardButton(
            "📅 Recent", callback_data=recent_cb))
    rows.append([InlineKeyboardButton("« Back", callback_data=back_cb)])
    return InlineKeyboardMarkup(rows)


# ---- Handlers ----

async def _show_hot(q):
    try:
        live, upcoming = await asyncio.to_thread(_fetch_hot_data)
        text = _hot_card(live, upcoming)
    except Exception as e:
        text = (f"❌ Couldn't load live sports right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML", reply_markup=_menu_kb())


async def sports_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        live, upcoming = await asyncio.to_thread(_fetch_hot_data)
        text = _hot_card(live, upcoming)
    except Exception as e:
        text = (f"❌ Couldn't load live sports right now: {e}\n"
                "Try again in a moment.")
    await update.message.reply_text(
        text, parse_mode="HTML", reply_markup=_menu_kb())


async def _show_football_league(q, league):
    title = LEAGUE_NAMES.get(league, league)
    try:
        data = await asyncio.to_thread(
            _espn_scoreboard, "soccer", league)
        text = _espn_card(f"⚽ {title}", data.get("events", []))
    except Exception as e:
        text = (f"❌ Couldn't load {html.escape(title)} right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=_back_refresh_kb(
            "spt:fb", f"spt:fb:{league}", f"spt:fb:recent:{league}"))


async def _show_football_recent(q, league):
    title = LEAGUE_NAMES.get(league, league)
    try:
        events = await asyncio.to_thread(
            _espn_recent, "soccer", league)
        text = _recent_card(f"⚽ {title}", events)
    except Exception as e:
        text = (f"❌ Couldn't load recent {html.escape(title)} "
                f"matches right now: {e}\nTry again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=_back_refresh_kb(
            f"spt:fb:{league}", f"spt:fb:recent:{league}"))


async def _show_cricket(q):
    try:
        matches = await asyncio.to_thread(_sportscore_cricket)
        live, upcoming, _ = _split_cricket(matches)
        text = _cricket_card(live, upcoming)
    except Exception as e:
        text = (f"❌ Couldn't load cricket right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=_back_refresh_kb(
            "spt:menu", "spt:cr", "spt:cr:recent"))


async def _show_cricket_recent(q):
    try:
        matches = await asyncio.to_thread(_sportscore_cricket)
        _, _, finished = _split_cricket(matches)
        text = _cricket_recent_card(finished)
    except Exception as e:
        text = (f"❌ Couldn't load recent cricket matches right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=_back_refresh_kb(
            "spt:cr", "spt:cr:recent"))


async def _show_basketball(q):
    try:
        data = await asyncio.to_thread(
            _espn_scoreboard, "basketball", "nba")
        text = _espn_card("🏀 NBA", data.get("events", []))
    except Exception as e:
        text = (f"❌ Couldn't load NBA right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=_back_refresh_kb(
            "spt:menu", "spt:bb", "spt:bb:recent"))


async def _show_basketball_recent(q):
    try:
        events = await asyncio.to_thread(
            _espn_recent, "basketball", "nba")
        text = _recent_card("🏀 NBA", events)
    except Exception as e:
        text = (f"❌ Couldn't load recent NBA matches right now: {e}\n"
                "Try again in a moment.")
    await q.edit_message_text(
        text, parse_mode="HTML",
        reply_markup=_back_refresh_kb(
            "spt:bb", "spt:bb:recent"))


async def sports_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    try:
        await q.answer()
    except Exception:
        pass
    if data == "spt:menu" or data == "spt:hot":
        await _show_hot(q)
        return
    if data == "spt:fb":
        try:
            await q.edit_message_text(
                "⚽ <b>Football — pick a league</b>",
                parse_mode="HTML", reply_markup=_fb_kb())
        except Exception:
            pass
        return
    if data == "spt:cr":
        await _show_cricket(q)
        return
    if data == "spt:cr:recent":
        await _show_cricket_recent(q)
        return
    if data == "spt:bb":
        await _show_basketball(q)
        return
    if data == "spt:bb:recent":
        await _show_basketball_recent(q)
        return
    if len(parts) == 4 and parts[1] == "fb" and parts[2] == "recent":
        await _show_football_recent(q, parts[3])
        return
    if len(parts) == 3 and parts[1] == "fb":
        await _show_football_league(q, parts[2])
        return


def register(app):
    app.add_handler(CommandHandler("sports", sports_cmd))
    app.add_handler(CommandHandler("live", sports_cmd))
    app.add_handler(CallbackQueryHandler(
        sports_callback, pattern="^spt:"))
