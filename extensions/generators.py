"""Generators — random stuff, all local, no API calls.

/gen — opens the generator menu.

Buttons (callback prefix "gen:"):
- Password  — strong random password (letters + digits + symbols),
  16 chars by default, in a touch-copy <pre> block, with a
  🔄 Regenerate button. Also: /gen password <length> (8-64).
- Username  — fun gamer-style handle (adjective + noun + number),
  touch-copy <pre>, with a 🔄 Regenerate button.
- UUID      — a fresh UUID4, touch-copy <pre>, Regenerate button.
- Color     — random hex colour + a name, hex in touch-copy <pre>.
- Number    — random integer in a range. /gen number <min> <max>
  (default 1-100). The button rolls 1-100.

Stdlib only: secrets, random, uuid, string. No network.
"""
import html
import random
import secrets
import string
import uuid

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

# ---- Word lists for usernames ----
ADJECTIVES = [
    "Shadow", "Silent", "Blazing", "Frozen", "Savage", "Mystic",
    "Rapid", "Golden", "Dark", "Iron", "Storm", "Lunar", "Neon",
    "Crimson", "Thunder", "Ghost", "Pixel", "Turbo", "Venom",
    "Cosmic", "Frosty", "Rogue", "Prime", "Elite", "Hyper",
    "Lucky", "Wild", "Zero", "Alpha", "Omega", "Solar",
]
NOUNS = [
    "Wolf", "Tiger", "Falcon", "Dragon", "Viper", "Phoenix",
    "Hunter", "Knight", "Samurai", "Ninja", "Rider", "Sniper",
    "Warrior", "Reaper", "Raven", "Cobra", "Panther", "Eagle",
    "Shark", "Bear", "Lynx", "Fox", "Hawk", "Lion", "Ghost",
    "Blade", "Storm", "Ace", "King", "Legend",
]

# ---- A small list of colour names with matching-ish hexes ----
COLORS = [
    ("Crimson Red", "#DC143C"), ("Emerald Green", "#10B981"),
    ("Ocean Blue", "#2563EB"), ("Sunset Orange", "#F97316"),
    ("Royal Purple", "#7C3AED"), ("Hot Pink", "#EC4899"),
    ("Lime Punch", "#A3E635"), ("Sky Cyan", "#06B6D4"),
    ("Golden Yellow", "#EAB308"), ("Midnight Navy", "#1E3A8A"),
    ("Forest Green", "#15803D"), ("Blood Red", "#B91C1C"),
    ("Ice Blue", "#7DD3FC"), ("Lavender", "#A78BFA"),
    ("Peach", "#FDBA74"), ("Mint", "#6EE7B7"),
    ("Rose", "#FDA4AF"), ("Teal", "#14B8A6"),
    ("Amber", "#F59E0B"), ("Indigo", "#6366F1"),
]

PASSWORD_ALPHABET = (
    string.ascii_letters + string.digits + "!@#$%^&*()-_=+?"
)


# ---- Generators (pure functions) ----

def _gen_password(length=16):
    return "".join(secrets.choice(PASSWORD_ALPHABET)
                   for _ in range(length))


def _gen_username():
    adj = random.choice(ADJECTIVES)
    noun = random.choice(NOUNS)
    num = random.randint(10, 9999)
    return f"{adj}{noun}{num}"


def _gen_uuid():
    return str(uuid.uuid4())


def _gen_color():
    name, _hex = random.choice(COLORS)
    # Mostly use the named hex, sometimes a fully random one.
    if random.random() < 0.5:
        hexcode = "#%06X" % random.randint(0, 0xFFFFFF)
        return hexcode, name
    return _hex, name


def _gen_number(lo=1, hi=100):
    return random.randint(lo, hi)


# ---- Keyboards ----

def _menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Password", callback_data="gen:password"),
         InlineKeyboardButton("👤 Username", callback_data="gen:username")],
        [InlineKeyboardButton("🆔 UUID", callback_data="gen:uuid"),
         InlineKeyboardButton("🎨 Color", callback_data="gen:color")],
        [InlineKeyboardButton("🎲 Random Number",
                              callback_data="gen:number")],
    ])


def _regen_kb(kind):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Regenerate",
                              callback_data=f"gen:{kind}")],
        [InlineKeyboardButton("« Back", callback_data="gen:menu")],
    ])


# ---- Renderers (return HTML text) ----

def _password_text(length=16):
    pw = _gen_password(length)
    return (f"🔑 <b>Password</b>  <i>({length} chars)</i>\n\n"
            f"<pre>{html.escape(pw)}</pre>\n\n"
            "<i>Tap the password to copy it. "
            "Letters + digits + symbols.</i>")


def _username_text():
    name = _gen_username()
    return ("👤 <b>Username</b>\n\n"
            f"<pre>{html.escape(name)}</pre>\n\n"
            "<i>Tap it to copy. Gamer-style handle.</i>")


def _uuid_text():
    u = _gen_uuid()
    return ("🆔 <b>UUID</b>\n\n"
            f"<pre>{html.escape(u)}</pre>\n\n"
            "<i>Tap it to copy. Version 4, random.</i>")


def _color_text():
    hexcode, name = _gen_color()
    return ("🎨 <b>Random Color</b>\n\n"
            f"<b>{html.escape(name)}</b>\n"
            f"<pre>{html.escape(hexcode)}</pre>\n\n"
            "<i>Tap the hex code to copy it.</i>")


def _number_text(lo=1, hi=100):
    n = _gen_number(lo, hi)
    return (f"🎲 <b>Random Number</b>  <i>({lo}–{hi})</i>\n\n"
            f"<b>{n}</b>\n\n"
            "<i>Tap 🔄 Regenerate to roll again.</i>")


# ---- Handlers ----

async def gen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "🎲 <b>Generators</b>\n\n"
            "Pick something to generate — all random, all local, "
            "no internet needed.\n\n"
            "You can also use:\n"
            "<code>/gen password 20</code>\n"
            "<code>/gen number 1 1000</code>",
            parse_mode="HTML", reply_markup=_menu_kb())
        return
    kind = args[0].lower()
    if kind in ("password", "pass", "pw"):
        try:
            length = int(args[1]) if len(args) > 1 else 16
        except ValueError:
            length = 16
        length = max(8, min(64, length))
        await update.message.reply_text(
            _password_text(length), parse_mode="HTML",
            reply_markup=_regen_kb(f"password:{length}"))
        return
    if kind in ("username", "user", "name"):
        await update.message.reply_text(
            _username_text(), parse_mode="HTML",
            reply_markup=_regen_kb("username"))
        return
    if kind == "uuid":
        await update.message.reply_text(
            _uuid_text(), parse_mode="HTML",
            reply_markup=_regen_kb("uuid"))
        return
    if kind in ("color", "colour"):
        await update.message.reply_text(
            _color_text(), parse_mode="HTML",
            reply_markup=_regen_kb("color"))
        return
    if kind in ("number", "num", "random"):
        try:
            lo = int(args[1]) if len(args) > 1 else 1
            hi = int(args[2]) if len(args) > 2 else 100
        except ValueError:
            lo, hi = 1, 100
        if lo > hi:
            lo, hi = hi, lo
        await update.message.reply_text(
            _number_text(lo, hi), parse_mode="HTML",
            reply_markup=_regen_kb(f"number:{lo}:{hi}"))
        return
    await update.message.reply_text(
        "🎲 <b>Generators</b>\n\n"
        "Pick something to generate — all random, all local.\n\n"
        "You can also use:\n"
        "<code>/gen password 20</code>\n"
        "<code>/gen number 1 1000</code>",
        parse_mode="HTML", reply_markup=_menu_kb())


async def gen_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    try:
        await q.answer()
    except Exception:
        pass
    if data == "gen:menu":
        try:
            await q.edit_message_text(
                "🎲 <b>Generators</b>\n\n"
                "Pick something to generate — all random, all local, "
                "no internet needed.\n\n"
                "You can also use:\n"
                "<code>/gen password 20</code>\n"
                "<code>/gen number 1 1000</code>",
                parse_mode="HTML", reply_markup=_menu_kb())
        except Exception:
            pass
        return
    kind = parts[1] if len(parts) > 1 else ""
    if kind == "password":
        try:
            length = int(parts[2]) if len(parts) > 2 else 16
        except ValueError:
            length = 16
        length = max(8, min(64, length))
        await q.edit_message_text(
            _password_text(length), parse_mode="HTML",
            reply_markup=_regen_kb(f"password:{length}"))
        return
    if kind == "username":
        await q.edit_message_text(
            _username_text(), parse_mode="HTML",
            reply_markup=_regen_kb("username"))
        return
    if kind == "uuid":
        await q.edit_message_text(
            _uuid_text(), parse_mode="HTML",
            reply_markup=_regen_kb("uuid"))
        return
    if kind == "color":
        await q.edit_message_text(
            _color_text(), parse_mode="HTML",
            reply_markup=_regen_kb("color"))
        return
    if kind == "number":
        try:
            lo = int(parts[2]) if len(parts) > 2 else 1
            hi = int(parts[3]) if len(parts) > 3 else 100
        except ValueError:
            lo, hi = 1, 100
        if lo > hi:
            lo, hi = hi, lo
        await q.edit_message_text(
            _number_text(lo, hi), parse_mode="HTML",
            reply_markup=_regen_kb(f"number:{lo}:{hi}"))
        return


def register(app):
    app.add_handler(CommandHandler("gen", gen_cmd))
    app.add_handler(CallbackQueryHandler(
        gen_callback, pattern="^gen:"))
