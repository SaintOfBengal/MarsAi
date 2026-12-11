"""Zakat calculator — a genuinely useful extension no general bot has.

/zakat — interactive Zakat calculator for Bangladeshi users.

Zakat is 2.5% of zakatable wealth held for one lunar year, due when
total wealth reaches the Nisab. Nisab = 85g gold OR 595g silver
(the silver Nisab is the lower threshold, so it is used as the
cutoff — more people qualify, which is the safer, standard
practice). Wealth is valued in Taka (৳); gold/silver are entered
in vori (1 vori = 11.664 g), the unit Bangladeshis actually use.

Gold/silver rates: the bot tries live spot prices first (metals.live
+ open.er-api.com USD→BDT, both free, no key). If live prices are
unreachable it falls back to built-in approximate BAJUS-style
rates, and the result card always shows the rate used so the user
can verify it. Rates change daily — the card says so plainly.

Flow: /zakat starts a guided conversation (cash → gold → silver →
other assets → debts → result). Each step accepts a number, 0, or
"skip". Reply "cancel" any time to stop. A quick form also works:
  /zakat <cash_BDT> <gold_vori> <silver_vori> [assets_BDT] [debts_BDT]
e.g. /zakat 50000 2 0  — 50,000 cash, 2 vori gold, no silver.

No API key, no network needed for the math itself — only the
optional live-rate fetch. Sessions are in-memory and expire after
10 minutes. The text collector is session-aware (like sticker /
qrcode) and sits in group 0 before the downloaders handler and
direct AI chat, so it never swallows other text.
"""

import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# --- Zakat rules (fixed by Islamic law) -------------------------------
GOLD_NISAB_GRAMS = 85.0      # Nisab in gold
SILVER_NISAB_GRAMS = 595.0   # Nisab in silver
GRAMS_PER_VORI = 11.664      # 1 vori (bhori) = 11.664 g
GRAMS_PER_TROY_OZ = 31.1035  # spot prices are per troy ounce
ZAKAT_RATE = 0.025           # 2.5%

# Fallback rates (approximate BAJUS-style, late 2026). Used ONLY when
# live prices are unreachable. The result card always shows the rate
# used and tells the user to verify today's BAJUS rate.
DEFAULT_GOLD_PER_VORI_BDT = 155_000.0
DEFAULT_SILVER_PER_VORI_BDT = 2_600.0

# Live-rate sources (free, no key). metals.live may be blocked on
# some networks — failure just means the fallback rates are used.
_METALS_GOLD_URL = "https://api.metals.live/v1/spot/gold"
_METALS_SILVER_URL = "https://api.metals.live/v1/spot/silver"
_FX_URL = "https://open.er-api.com/v6/latest/USD"

_SESSION_TTL = 600  # 10 minutes
_SESSIONS = {}  # (chat_id, user_id) -> {"step", "data", "rates", "ts"}


def _fmt_bdt(n: float) -> str:
    """৳1,23,456 — Taka with commas, no decimals for whole amounts."""
    if abs(n - round(n)) < 0.005:
        return f"৳{int(round(n)):,}"
    return f"৳{n:,.2f}"


def _parse_amount(text: str):
    """Parse a user-typed amount. Accepts commas, ৳, 'k' (thousands),
    'lakh'/'lac'. Returns a float, or None when it is not a number."""
    if text is None:
        return None
    t = text.strip().lower()
    if t in ("0", "none", "no", "skip", "-", "nai", "nei"):
        return 0.0
    t = t.replace("৳", "").replace("tk", "").replace("taka", "").replace(",", "").strip()
    mult = 1.0
    if t.endswith("lakh") or t.endswith("lac"):
        mult = 100_000.0
        t = t[:-4].strip()
    elif t.endswith("k"):
        mult = 1_000.0
        t = t[:-1].strip()
    try:
        v = float(t) * mult
    except ValueError:
        return None
    if v < 0 or v > 10_000_000_000:
        return None
    return v


def _fetch_live_rates():
    """(gold_per_vori_bdt, silver_per_vori_bdt) from live spot prices,
    or None when any fetch fails. Never raises."""
    try:
        import requests

        gold = requests.get(_METALS_GOLD_URL, timeout=10).json()
        silver = requests.get(_METALS_SILVER_URL, timeout=10).json()
        fx = requests.get(_FX_URL, timeout=10).json()
        gold_usd_oz = float(gold[0]["price"])
        silver_usd_oz = float(silver[0]["price"])
        usd_bdt = float(fx["rates"]["BDT"])
        per_vori = GRAMS_PER_VORI / GRAMS_PER_TROY_OZ
        return (
            gold_usd_oz * per_vori * usd_bdt,
            silver_usd_oz * per_vori * usd_bdt,
        )
    except Exception:
        return None


def _get_rates():
    """(gold_per_vori, silver_per_vori, source_label). Live when
    reachable, otherwise the built-in approximate rates."""
    live = _fetch_live_rates()
    if live:
        return live[0], live[1], "live market rates"
    return (DEFAULT_GOLD_PER_VORI_BDT, DEFAULT_SILVER_PER_VORI_BDT,
            "approximate rates (live prices unreachable — verify with BAJUS)")


def _calculate(data: dict, gold_rate: float, silver_rate: float) -> dict:
    """Core Zakat math. `data` holds cash, gold_vori, silver_vori,
    assets, debts (all numbers). Returns a breakdown dict."""
    cash = data.get("cash", 0.0)
    gold_vori = data.get("gold_vori", 0.0)
    silver_vori = data.get("silver_vori", 0.0)
    assets = data.get("assets", 0.0)
    debts = data.get("debts", 0.0)
    gold_value = gold_vori * gold_rate
    silver_value = silver_vori * silver_rate
    gross = cash + gold_value + silver_value + assets
    net = max(gross - debts, 0.0)
    # Nisab value in Taka (gold Nisab and silver Nisab separately).
    gold_nisab_bdt = (GOLD_NISAB_GRAMS / GRAMS_PER_VORI) * gold_rate
    silver_nisab_bdt = (SILVER_NISAB_GRAMS / GRAMS_PER_VORI) * silver_rate
    nisab_bdt = min(gold_nisab_bdt, silver_nisab_bdt)
    due = net >= nisab_bdt and net > 0
    zakat = net * ZAKAT_RATE if due else 0.0
    return {
        "cash": cash, "gold_vori": gold_vori, "silver_vori": silver_vori,
        "assets": assets, "debts": debts,
        "gold_value": gold_value, "silver_value": silver_value,
        "gross": gross, "net": net,
        "gold_nisab_bdt": gold_nisab_bdt,
        "silver_nisab_bdt": silver_nisab_bdt,
        "nisab_bdt": nisab_bdt, "due": due, "zakat": zakat,
    }


def _result_text(res: dict, gold_rate: float, silver_rate: float,
                rate_label: str) -> str:
    """The result card — breakdown, Nisab, and the Zakat amount."""
    lines = [
        "🕌 <b>Zakat Calculation</b>",
        "",
        f"💵 Cash in hand / bank: {_fmt_bdt(res['cash'])}",
    ]
    if res["gold_vori"]:
        lines.append(
            f"🥇 Gold: {res['gold_vori']:g} vori × {_fmt_bdt(gold_rate)} "
            f"= {_fmt_bdt(res['gold_value'])}")
    if res["silver_vori"]:
        lines.append(
            f"🥈 Silver: {res['silver_vori']:g} vori × {_fmt_bdt(silver_rate)} "
            f"= {_fmt_bdt(res['silver_value'])}")
    if res["assets"]:
        lines.append(f"🏪 Business / other assets: {_fmt_bdt(res['assets'])}")
    if res["debts"]:
        lines.append(f"💳 Debts you owe: −{_fmt_bdt(res['debts'])}")
    lines.append(f"💰 <b>Total zakatable wealth: {_fmt_bdt(res['net'])}</b>")
    lines.append("")
    lines.append(
        f"⚖️ Nisab (minimum): {_fmt_bdt(res['nisab_bdt'])} "
        f"(silver Nisab — 595g silver; gold Nisab is "
        f"{_fmt_bdt(res['gold_nisab_bdt'])})")
    if res["due"]:
        lines.append("")
        lines.append(
            f"✅ Zakat is due — your wealth is above Nisab.")
        lines.append(
            f"🕌 <b>Your Zakat: {_fmt_bdt(res['zakat'])}</b>  (2.5%)")
    else:
        lines.append("")
        lines.append(
            "ℹ️ Zakat is <b>not due</b> — your wealth is below the "
            f"Nisab of {_fmt_bdt(res['nisab_bdt'])}.")
    lines.append("")
    lines.append(
        f"📊 Rates used: gold {_fmt_bdt(gold_rate)}/vori, silver "
        f"{_fmt_bdt(silver_rate)}/vori ({rate_label}). Gold/silver "
        "prices change daily — verify today's BAJUS rate for exactness.")
    return "\n".join(lines)


_STEPS = [
    ("cash", "💵 How much <b>cash</b> do you have in hand and in the bank? (BDT)\nSend the amount, or 0 if none."),
    ("gold_vori", "🥇 How much <b>gold</b> do you own? (vori)\n1 vori = 11.664 g. Send the vori, or 0 if none."),
    ("silver_vori", "🥈 How much <b>silver</b> do you own? (vori)\nSend the vori, or 0 if none."),
    ("assets", "🏪 <b>Business stock, goods for sale, or money others owe you?</b> (BDT)\nSend the amount, or 0 if none."),
    ("debts", "💳 <b>Debts / loans you owe</b> right now? (BDT)\nSend the amount, or 0 if none."),
]


def _start_session(chat_id: int, user_id: int):
    gold_rate, silver_rate, label = _get_rates()
    _SESSIONS[(chat_id, user_id)] = {
        "step": 0, "data": {},
        "rates": (gold_rate, silver_rate, label),
        "ts": time.time(),
    }
    return _SESSIONS[(chat_id, user_id)]


def _session(chat_id: int, user_id: int):
    s = _SESSIONS.get((chat_id, user_id))
    if not s:
        return None
    if time.time() - s["ts"] > _SESSION_TTL:
        _SESSIONS.pop((chat_id, user_id), None)
        return None
    return s


def _step_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancel", callback_data="zakat:cancel")],
    ])


async def _ask_step(update: Update, session: dict):
    step_key, prompt = _STEPS[session["step"]]
    await update.message.reply_text(
        prompt + "\n\nReply <i>cancel</i> to stop.",
        parse_mode="HTML",
        reply_markup=_step_keyboard(),
    )


async def zakat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ /zakat [cash gold_vori silver_vori [assets] [debts]] """
    args = context.args or []
    if args:
        nums = [_parse_amount(a) for a in args]
        if any(n is None for n in nums) or len(nums) < 3:
            await update.message.reply_text(
                "Usage: /zakat <cash_BDT> <gold_vori> <silver_vori> "
                "[assets_BDT] [debts_BDT]\n"
                "Example: /zakat 50000 2 0\n"
                "Or just send /zakat and I will ask you step by step."
            )
            return
        data = {
            "cash": nums[0], "gold_vori": nums[1], "silver_vori": nums[2],
            "assets": nums[3] if len(nums) > 3 else 0.0,
            "debts": nums[4] if len(nums) > 4 else 0.0,
        }
        gold_rate, silver_rate, label = _get_rates()
        res = _calculate(data, gold_rate, silver_rate)
        await update.message.reply_text(
            _result_text(res, gold_rate, silver_rate, label),
            parse_mode="HTML",
        )
        return
    # Interactive flow.
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    session = _start_session(chat_id, user_id)
    await update.message.reply_text(
        "🕌 <b>Zakat Calculator</b>\n\n"
        "Zakat is <b>2.5%</b> of your zakatable wealth, due when it "
        "reaches the Nisab (85g gold or 595g silver). I will ask 5 "
        "quick questions — cash, gold, silver, assets, debts — then "
        "tell you exactly how much Zakat you owe in Taka.\n\n"
        "Rates are live when reachable, otherwise approximate — the "
        "result always shows the rate used.",
        parse_mode="HTML",
    )
    await _ask_step(update, session)


async def _collect(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Session-aware text collector (group 0). Consumes the reply
    only when this chat+user has an active Zakat session."""
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    session = _session(chat_id, user_id)
    if not session:
        return
    text = (update.message.text or "").strip()
    if text.lower() == "cancel":
        _SESSIONS.pop((chat_id, user_id), None)
        await update.message.reply_text("Zakat calculation cancelled.")
        raise ApplicationHandlerStop
    value = _parse_amount(text)
    if value is None:
        await update.message.reply_text(
            "Please send a number (e.g. 50000, 2, 0). Reply <i>cancel</i> to stop.",
            parse_mode="HTML",
        )
        raise ApplicationHandlerStop
    step_key, _prompt = _STEPS[session["step"]]
    session["data"][step_key] = value
    session["ts"] = time.time()
    session["step"] += 1
    if session["step"] >= len(_STEPS):
        gold_rate, silver_rate, label = session["rates"]
        res = _calculate(session["data"], gold_rate, silver_rate)
        _SESSIONS.pop((chat_id, user_id), None)
        await update.message.reply_text(
            _result_text(res, gold_rate, silver_rate, label),
            parse_mode="HTML",
        )
        raise ApplicationHandlerStop
    await _ask_step(update, session)
    raise ApplicationHandlerStop


async def _cancel_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    _SESSIONS.pop(
        (update.effective_chat.id, update.effective_user.id), None)
    try:
        await query.edit_message_text("Zakat calculation cancelled.")
    except BadRequest:
        # Message already deleted/edited — nothing left to do.
        pass


class _AwaitingZakat(filters.MessageFilter):
    """Matches only plain text from a user with an active Zakat
    session — so it never steals pack titles, QR text, or AI chat."""

    def filter(self, message):
        if not message.text or message.text.startswith("/"):
            return False
        return _session(message.chat_id, message.from_user.id) is not None


def register(app):
    app.add_handler(CommandHandler("zakat", zakat_cmd))
    app.add_handler(CallbackQueryHandler(_cancel_btn, pattern=r"^zakat:cancel$"))
    app.add_handler(MessageHandler(_AwaitingZakat(), _collect), group=0)
