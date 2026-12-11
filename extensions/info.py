"""Info category: /info — details about any Telegram user, bot,
group, or channel, in the friend's card style.

    /info @username      /info 123456789      /info <t.me link>
    reply to a message with /info
    /info with nothing    -> your own info

Card (users): Full Name, User ID, Username, Data Center, Chat ID,
Bio, plus an expandable More Info (Premium / Verified / Bot /
Scam / Fake / Language).

Full Name is the raw first + last name exactly as Telegram's API
returns it — no cleaning, no reformatting, no stripping. (A
cleaned version was tried and Mars rejected it: the name looked
"rip". The friend's bot shows the raw name too.)

Where each field comes from, honestly:
- Full Name, User ID, Username: the User/Chat object itself.
- Data Center: from MTProto (profile photo dc_id) when set up,
  else decoded from the user's profile-photo file_id (Pyrogram's
  file_id format: base64 + zero-RLE decode, first 8 bytes are
  file_type + dc_id). Validated against real Pyrogram on its own
  test vectors. Only shown when the value is 1-5; no photo or a
  bad decode -> the line is omitted.
- Chat ID: the chat /info ran in (a group id in groups).
- Bio: getChat, best effort.
- Premium / Verified / Bot / Scam / Fake / Language: MTProto
  (Telethon, extensions/mtproto.py) when the owner sets it up —
  that is the only reliable source for Verified/Scam/Fake, the
  same method the friend's bot uses. Without it: Premium comes
  from the Bot API User object (the Bot API omits is_premium when
  false, so a missing flag means "No"), Bot and Language too;
  Verified/Scam/Fake stay "—", never guessed.

A video link still shows video info — the old /info behaviour
from downloaders.py lives here now, so one command does both and
the Youtube category's "/info <youtube link>" keeps working.
"""
import asyncio
import base64
import html
import re
import struct

from telegram import Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import clean_error, get_info

TME_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?t\.me/([^/\s?]+)(?:/.*)?$", re.IGNORECASE)
USER_RE = re.compile(r"^@?([A-Za-z0-9_]{5,64})$")
ID_RE = re.compile(r"^-?\d{5,20}$")


def _parse_target(arg: str):
    """Returns (kind, value): kind in username | id | video |
    private_link | bad."""
    arg = arg.strip()
    m = TME_RE.match(arg)
    if m:
        name = m.group(1)
        if name.startswith("+") or name in ("joinchat", "c"):
            return "private_link", None
        return "username", name
    if ID_RE.match(arg):
        return "id", int(arg)
    if arg.startswith(("http://", "https://")):
        return "video", arg
    m = USER_RE.match(arg)
    if m:
        return "username", m.group(1)
    return "bad", None


def _rle_decode(s: bytes) -> bytes:
    r, z = [], False
    for b in s:
        if not b:
            z = True
            continue
        if z:
            r.extend((0,) * b)
            z = False
        else:
            r.append(b)
    return bytes(r)


def _dc_from_file_id(file_id: str):
    """Data center (1-5) hidden inside a Telegram file_id, or None.

    Port of Pyrogram's FileId.decode first step, validated against
    real Pyrogram on its own test vectors (document + chat photo +
    photo file_ids all decode to dc 2 there).
    """
    try:
        raw = base64.urlsafe_b64decode(
            file_id + "=" * (-len(file_id) % 4))
        decoded = _rle_decode(raw)
        if len(decoded) < 8:
            return None
        _, dc_id = struct.unpack("<ii", decoded[:8])
        return dc_id if 1 <= dc_id <= 5 else None
    except Exception:
        return None


def _yn(value):
    return "Yes" if value is True else ("No" if value is False else "—")


def _esc(text):
    return html.escape(str(text)) if text is not None else ""


def _user_card(name, user_id, username, bio, dc, chat_id, flags=None):
    flags = flags or {}
    lines = ["👤 <b>User Information</b>", "",
             f"• <b>Full Name:</b> {_esc(name)}",
             f"• <b>User ID:</b> {user_id}"]
    if username:
        lines.append(f"• <b>Username:</b> @{_esc(username)}")
    if dc:
        lines.append(f"• <b>Data Center:</b> {dc}")
    lines.append(f"• <b>Chat ID:</b> {chat_id}")
    if bio:
        lines.append(f"• <b>Bio:</b> {_esc(bio)[:500]}")
    lines.append("")
    lines.append("<blockquote expandable>📊 More Info")
    lines.append(f"• <b>Premium:</b> {_yn(flags.get('premium'))}")
    lines.append(f"• <b>Verified:</b> {_yn(flags.get('verified'))}")
    lines.append(f"• <b>Bot:</b> {_yn(flags.get('bot'))}")
    lines.append(f"• <b>Scam:</b> {_yn(flags.get('scam'))}")
    lines.append(f"• <b>Fake:</b> {_yn(flags.get('fake'))}")
    lines.append(f"• <b>Language:</b> "
                 f"{_esc(flags.get('lang')) if flags.get('lang') else '—'}")
    lines.append("</blockquote>")
    return "\n".join(lines)


def _chat_card(chat, chat_id, member_count=None):
    is_channel = chat.type == "channel"
    title = getattr(chat, "title", None) or "—"
    head = ("📢 <b>Channel Information</b>" if is_channel
            else "👥 <b>Group Information</b>")
    lines = [head, "",
             f"• <b>Title:</b> <b><i>{_esc(title)}</i></b>",
             f"• <b>Chat ID:</b> {chat.id}"]
    if getattr(chat, "username", None):
        lines.append(f"• <b>Username:</b> @{_esc(chat.username)}")
    if member_count is not None:
        lines.append(f"• <b>Members:</b> {member_count}")
    desc = getattr(chat, "description", None)
    if desc:
        lines.append(f"• <b>Description:</b> {_esc(desc)[:500]}")
    lines.append("")
    lines.append("<blockquote expandable>📊 More Info")
    lines.append(f"• <b>Type:</b> "
                 f"{'Channel' if is_channel else chat.type.capitalize()}")
    lines.append("</blockquote>")
    return "\n".join(lines)


async def _user_extras(context, user_id, user_obj=None, username=None):
    """Returns dict(bio, dc, flags) for a user.

    flags: premium/verified/bot/scam/fake/lang. MTProto (Telethon)
    wins when it is set up — the only reliable source for
    Verified/Scam/Fake. Otherwise the Bot API User object fills
    what it can: the Bot API omits is_premium when false, so a
    missing flag on a User object means "No"; Verified/Scam/Fake
    stay unknown ("—"). With no User object at all (lookups via
    getChat), only MTProto can fill the flags.
    """
    flags = {}
    if user_obj is not None:
        premium = getattr(user_obj, "is_premium", None)
        flags = {
            "premium": False if premium is None else bool(premium),
            "verified": None,
            "bot": bool(getattr(user_obj, "is_bot", False)),
            "scam": None, "fake": None,
            "lang": getattr(user_obj, "language_code", None),
        }
    dc = None
    try:
        from extensions import mtproto as _mt
        uname = username or getattr(user_obj, "username", None)
        mt = await _mt.fetch_user_flags(user_id, username=uname)
    except Exception:
        mt = None
    if mt:
        flags.update({k: mt[k] for k in
                      ("premium", "verified", "bot", "scam", "fake",
                       "lang")})
        dc = mt.get("dc")
    bio = None
    try:
        chat = await context.bot.get_chat(user_id)
        bio = getattr(chat, "bio", None)
    except Exception:
        pass
    if dc is None:
        try:
            photos = await context.bot.get_user_profile_photos(
                user_id, limit=1)
            if photos.photos:
                dc = _dc_from_file_id(photos.photos[0][-1].file_id)
        except Exception:
            pass
    return {"bio": bio, "dc": dc, "flags": flags}


async def _lookup_text(context, kind, value, chat_id):
    """Full card text for a @username / ID lookup.

    Bot API getChat() only resolves users the bot already knows
    (they messaged it, or share a group). For a stranger, fall
    back to MTProto ResolveUsername, which works for any public
    @username — that's how the friend's bot does it. Needs
    Telethon + api/telegram_api.txt; without it, strangers stay
    unresolvable and the error says so plainly.
    """
    try:
        chat = await context.bot.get_chat(value)
    except (BadRequest, Forbidden) as e:
        # Bot API can't see this user — try MTProto (any public
        # @username resolves there, even a stranger's).
        resolved = None
        mt_available = False
        try:
            from extensions import mtproto as _mt
            mt_available = _mt.available()
            if mt_available:
                uname = value if kind == "username" else None
                resolved = await _mt.resolve_user(value, username=uname)
        except Exception:
            resolved = None
        if resolved is not None:
            name = " ".join(p for p in
                            (resolved["first_name"],
                             resolved["last_name"]) if p) or "—"
            flags = {k: resolved[k] for k in
                     ("premium", "verified", "bot", "scam", "fake",
                      "lang")}
            return _user_card(name, resolved["id"],
                              resolved["username"],
                              None, resolved["dc"], chat_id,
                              flags=flags)
        if kind in ("username", "id") and not mt_available:
            raise RuntimeError(
                "Couldn't find that user — the Bot API only sees "
                "people who already talked to the bot. To look up "
                "any public @username, set up MTProto: create an "
                "app at my.telegram.org/apps, save api_id + api_hash "
                "in api/telegram_api.txt, pip install telethon, "
                "restart, then check /mtstatus.") from e
        raise RuntimeError(
            "Couldn't find that — check the username/ID, or the "
            "chat may be private.") from e
    if chat.type == "private":
        ex = await _user_extras(
            context, chat.id,
            username=getattr(chat, "username", None))
        name = " ".join(p for p in
                        (getattr(chat, "first_name", ""),
                         getattr(chat, "last_name", "")) if p) or "—"
        return _user_card(name, chat.id,
                          getattr(chat, "username", None),
                          ex["bio"], ex["dc"], chat_id,
                          flags=ex["flags"])
    member_count = None
    try:
        member_count = await context.bot.get_chat_member_count(chat.id)
    except Exception:
        member_count = None
    return _chat_card(chat, chat_id, member_count)


async def _video_info_text(url: str) -> str:
    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(None, get_info, url)
    dur = info.get("duration")
    dur_s = f"{dur//60}:{dur%60:02d} min" if dur else "—"
    return (
        f"🎬 {info.get('title', '—')}\n"
        f"👤 {info.get('uploader', '—')}\n⏱ {dur_s}\n"
        f"👁 {info.get('view_count', '—')} views\n"
        f"👍 {info.get('like_count', '—')} likes"
    )


async def _reply_user_text(context, rep, chat_id):
    """Card for the sender of the replied-to message."""
    origin = getattr(rep, "forward_origin", None)
    if origin is not None:
        sender = getattr(origin, "sender_user", None)
        sender_chat = getattr(origin, "sender_chat", None)
        if sender is not None:
            ex = await _user_extras(context, sender.id, sender)
            name = " ".join(p for p in
                            (getattr(sender, "first_name", ""),
                             getattr(sender, "last_name", "")) if p) or "—"
            return _user_card(
                name, sender.id, getattr(sender, "username", None),
                ex["bio"], ex["dc"], chat_id, flags=ex["flags"])
        if sender_chat is not None:
            return _chat_card(sender_chat, chat_id)
        return ("That message was forwarded from a hidden sender — "
                "Telegram doesn't share their info.")
    sender = rep.from_user or rep.sender_chat
    if sender is None:
        return "Couldn't tell who sent that message."
    if hasattr(sender, "is_bot"):
        ex = await _user_extras(context, sender.id, sender)
        name = " ".join(p for p in
                        (getattr(sender, "first_name", ""),
                         getattr(sender, "last_name", "")) if p) or "—"
        return _user_card(
            name, sender.id, getattr(sender, "username", None),
            ex["bio"], ex["dc"], chat_id, flags=ex["flags"])
    return _chat_card(sender, chat_id)


async def info_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    chat_id = update.effective_chat.id
    rep = msg.reply_to_message
    if rep is not None and not context.args:
        await msg.reply_text(
            await _reply_user_text(context, rep, chat_id),
            parse_mode="HTML")
        return
    if not context.args:
        me = update.effective_user
        ex = await _user_extras(context, me.id, me)
        name = " ".join(p for p in
                        (getattr(me, "first_name", ""),
                         getattr(me, "last_name", "")) if p) or "—"
        await msg.reply_text(
            _user_card(name, me.id, getattr(me, "username", None),
                       ex["bio"], ex["dc"], chat_id,
                       flags=ex["flags"]),
            parse_mode="HTML")
        return
    arg = context.args[0]
    kind, value = _parse_target(arg)
    if kind == "bad":
        await msg.reply_text(
            "Usage: /info @username or /info 123456789\n"
            "Reply to a message with /info, or use /info <username/id/link>. "
            "Without arguments shows your own info.\n"
            "A video link shows video info instead.")
        return
    if kind == "private_link":
        await msg.reply_text(
            "I can't look up private invite links (t.me/+...) or "
            "private group links (t.me/c/...) — Telegram only lets "
            "bots see public chats. Send a public @username or an ID.")
        return
    if kind == "video":
        status = await msg.reply_text("⏳ Fetching info...")
        try:
            await status.edit_text(await _video_info_text(value))
        except Exception as e:
            await status.edit_text(
                f"❌ Couldn't get info: {clean_error(e)}")
        return
    status = await msg.reply_text("⏳ Looking it up...")
    try:
        await status.edit_text(
            await _lookup_text(context, kind, value, chat_id),
            parse_mode="HTML")
    except RuntimeError as e:
        await status.edit_text(f"❌ {e}")
    except Exception as e:
        await status.edit_text(f"❌ Couldn't get info: {clean_error(e)}")


def register(app):
    app.add_handler(CommandHandler("info", info_cmd))
