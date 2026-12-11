"""Sticker category: /kang + /q. (v3.1 — rewritten from scratch)

    /kang [emoji]       -> steal a sticker, photo or GIF into
                           your own pack. Always shows the pack
                           picker (packs in a 2-col grid, Create
                           New Pack + Quick Kang, Cancel). Quick
                           Kang adds it to the default pack.
                           Manage packs in /settings -> Sticker
                           packs.
    /q [text]           -> quote sticker: renders the text (or
                           the replied message) as a sticker
                           image with the sender's avatar and
                           name. Reply to a message to quote it.

How it works (all real Bot API, no key):
- Packs are created with createNewStickerSet and added to with
  addStickerToSet; a pack link is t.me/addstickers/<name>.
- Pack names are <base>_pack<n>_by_<botusername>.
- State (packs + pending kangs) lives in sticker_state.json
  next to main.py, so a restart no longer forgets your packs
  or the sticker you were kanging — no more "expired" after a
  restart. A pending kang stores only the Telegram file_id
  (small); the file itself is downloaded only after you pick
  a pack, so the picker opens instantly and /kang never sits
  on "Stealing it..." before you choose.
- The pack-title collector runs in group 0, before the
  downloaders' plain-text handler, and stops the update once
  the title is used — a pack title is plain text, and the
  downloaders used to answer "Please send a valid link." to
  it before the collector ever ran. The picker also says
  "set as your default" when a bare /kang has no sticker, so
  nobody taps Create New Pack on the wrong picker.
- Static stickers and photos -> static pack (photos are
  converted to 512px WEBP with Pillow). Animated .tgs and
  video .webm stickers are re-uploaded as-is into matching
  packs. GIFs/animations -> video stickers via ffmpeg (VP9,
  512x512, max 3s, max 256 KB); without a visible ffmpeg the
  bot says so plainly instead of faking it.
- Pack limits enforced: 120 static, 50 animated/video.
- /q renders with the QuotLy API first (bot.lyo.su — the
  engine the friend's bot uses), falling back to a local
  bubble renderer that draws the original name (flag, fancy
  letters and all) with per-character font fallback; missing
  fonts are downloaded once into <bot>/fonts/.
"""
import asyncio
import io
import json
import re
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputSticker,
    Update)
from telegram.ext import (
    ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters)

from extensions.common import (
    PIL_MISSING_MSG, get_ffmpeg_path, pil_missing_error)

VERSION = "3.1"
MAX_DOWNLOAD_MB = 20
SESSION_TTL = 10 * 60
PACK_LIMIT = {"static": 120, "animated": 50, "video": 50}
NAME_COLORS = ["#FF6B6B", "#E599F7", "#69DB7C", "#4DABF7",
               "#9775FA", "#F783AC", "#FFA94D", "#3BC9DB"]
# Order matters: Mars's id % 8 == 6, and the friend's bot
# shows his name in orange, so index 6 is the orange.

# Coloured inline buttons (Bot API 9.4, Feb 2026): 'primary'
# blue, 'success' green, 'danger' red — this is how the
# friend's bot gets its green Create / red Cancel buttons.
# python-telegram-bot added `style` in 22.7; older versions
# raise TypeError, so detect it once and degrade to plain
# buttons instead of crashing on an old install.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _btn(text: str, callback_data: str, style: str = None):
    if style and _BTN_STYLE:
        return InlineKeyboardButton(
            text, callback_data=callback_data, style=style)
    return InlineKeyboardButton(text, callback_data=callback_data)


# ---------------- persistent state ----------------

def _state_path():
    return Path(__file__).resolve().parent.parent \
        / "sticker_state.json"


def _load_state():
    try:
        data = json.loads(_state_path().read_text())
        if not isinstance(data, dict):
            return {"packs": {}, "pending": {}}
    except Exception:
        return {"packs": {}, "pending": {}}
    data.setdefault("packs", {})
    data.setdefault("pending", {})
    # Drop stale pending kangs (older than the session TTL).
    now = time.time()
    data["pending"] = {
        k: v for k, v in data["pending"].items()
        if isinstance(v, dict)
        and now - float(v.get("at", 0)) < SESSION_TTL}
    return data


_STATE = _load_state()


def _save_state():
    try:
        _state_path().write_text(json.dumps(_STATE))
    except Exception:
        pass


def _user_packs(user_id: int) -> dict:
    return _STATE["packs"].setdefault(
        str(user_id), {"packs": [], "default": None})


def _pending_key(chat_id: int, user_id: int) -> str:
    return f"{chat_id}:{user_id}"


def _pending_for(update: Update):
    """The pending kang for this chat+user, or None when there
    is none or it expired."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return None
    key = _pending_key(chat.id, user.id)
    pend = _STATE["pending"].get(key)
    if not pend:
        return None
    if time.time() - float(pend.get("at", 0)) >= SESSION_TTL:
        _STATE["pending"].pop(key, None)
        _save_state()
        return None
    return pend


def _store_pending(update: Update, pend):
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return
    key = _pending_key(chat.id, user.id)
    if pend is None:
        _STATE["pending"].pop(key, None)
    else:
        _STATE["pending"][key] = pend
    _save_state()


# ---------------- packs ----------------

def _pack_base(user) -> str:
    base = (user.username or f"user{user.id}").lower()
    base = re.sub(r"[^a-z0-9_]", "", base) or f"user{user.id}"
    # Capped at 20 (not 30): the full pack name rides inside
    # callback_data (stk:setdef:/stk:delok: + name), and Telegram
    # caps callback_data at 64 bytes. For this bot (12-char
    # username) the worst case is now 20 + "_pack10_by_" (11) +
    # 12 + 11-char prefix = 54 bytes — comfortable margin.
    # (A 32-char bot username would still overflow; that would
    # need short pack IDs, not a longer base cap.)
    return base[:20]


def _pack_name(user, bot_username: str, n: int) -> str:
    return (f"{_pack_base(user)}_pack{n}_by_"
            f"{(bot_username or 'bot').lower()}")


def _register_pack(state: dict, name: str, title: str):
    """Add a pack to the state unless that name is already
    there; make it the default when there is none."""
    if not any(p["name"] == name for p in state["packs"]):
        state["packs"].append({"name": name, "title": title})
    if not state.get("default"):
        state["default"] = name
    _save_state()


async def _recover_packs(user, context) -> dict:
    """After a restart with no saved state, probe pack1..pack5
    so existing packs are reused instead of duplicated."""
    state = _user_packs(user.id)
    if state["packs"]:
        return state
    bot_username = (context.bot.username or "bot")
    for n in range(1, 6):
        name = _pack_name(user, bot_username, n)
        try:
            st = await context.bot.get_sticker_set(name)
            _register_pack(state, name, st.title)
        except Exception:
            continue
    return state


async def _pack_size(context, name: str):
    """Current sticker count, or None if the pack is gone."""
    try:
        st = await context.bot.get_sticker_set(name)
        return len(st.stickers)
    except Exception:
        return None


async def _add_to_pack(context, user_id: int, name: str,
                       file_bytes: bytes, fmt: str, emoji: str):
    size = await _pack_size(context, name)
    if size is None:
        return "gone"
    if size >= PACK_LIMIT.get(fmt, 120):
        return "full"
    await context.bot.add_sticker_to_set(
        user_id, name,
        sticker=InputSticker(sticker=file_bytes,
                             emoji_list=[emoji], format=fmt))
    return "ok"


async def _create_pack(context, user, title: str,
                       file_bytes: bytes, fmt: str, emoji: str):
    """Create a new pack with the first sticker. Tries pack1..5
    in case a name is already taken."""
    bot_username = context.bot.username or "bot"
    for n in range(1, 6):
        name = _pack_name(user, bot_username, n)
        try:
            await context.bot.create_new_sticker_set(
                user.id, name, title[:64],
                stickers=[InputSticker(sticker=file_bytes,
                                      emoji_list=[emoji], format=fmt)])
            return name
        except Exception as e:
            if "occupied" in str(e).lower() or "taken" in str(e).lower():
                continue
            raise
    raise RuntimeError(
        "Couldn't create a new pack — all pack names are taken. "
        "Delete an old pack in /settings and try again 🙂")


# ---------------- media ----------------

def _photo_to_webp(data: bytes) -> bytes:
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
    img.thumbnail((512, 512))
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=90)
    return out.getvalue()


def _gif_to_webm(data: bytes) -> bytes:
    """GIF/MP4 -> video-sticker WEBM (VP9, 512x512, <=3s,
    <=256 KB). Needs a working ffmpeg."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "Video stickers need ffmpeg, and the bot can't see "
            "one from here (Android sandboxing hides Termux's). "
            "Photos and static stickers work — or try again once "
            "the bot runs on a host with ffmpeg 🙂")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.gif"
        out = Path(tmp) / "out.webm"
        src.write_bytes(data)
        for crf in (32, 42):
            cmd = [ffmpeg, "-y", "-i", str(src),
                   "-vf", "scale=512:512:force_original_aspect_ratio"
                          "=decrease,pad=512:512:(ow-iw)/2:(oh-ih)/2",
                   "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", str(crf),
                   "-an", "-t", "3", str(out)]
            r = subprocess.run(cmd, capture_output=True, timeout=90)
            if r.returncode == 0 and out.exists() \
                    and out.stat().st_size <= 256 * 1024:
                return out.read_bytes()
        raise RuntimeError(
            "That GIF is too heavy for a video sticker (max 256 KB "
            "after conversion) — try a shorter one 🙂")


async def _download_file(context, file_id: str):
    tg_file = await context.bot.get_file(file_id)
    if tg_file.file_size and tg_file.file_size > \
            MAX_DOWNLOAD_MB * 1024 * 1024:
        raise RuntimeError(
            "That file is over 20 MB — Telegram bots can't download "
            "files that big.")
    buf = io.BytesIO()
    await tg_file.download_to_memory(buf)
    return buf.getvalue()


async def _prepare_sticker(context, pend: dict):
    """Download + convert the pending kang. Returns
    (file_bytes, format). Runs only after the user picks a
    pack, so /kang itself never waits on a download."""
    data = await _download_file(context, pend["file_id"])
    kind = pend.get("kind", "sticker")
    if kind == "photo":
        return (await asyncio.to_thread(_photo_to_webp, data),
                "static")
    if kind == "gif":
        return (await asyncio.to_thread(_gif_to_webm, data),
                "video")
    return data, pend["format"]



# ---------------- /kang ----------------

def _kang_picker_text(has_sticker: bool) -> str:
    if has_sticker:
        return ("<b>Select Sticker Pack</b>\n\n"
                "Choose a pack to add your sticker to:")
    # No sticker in this /kang (bare /kang): say so plainly,
    # so nobody taps "Create New Pack" on the wrong picker
    # and wonders why it says the pack needs a sticker.
    return ("<b>Select Sticker Pack</b>\n\n"
            "Choose a pack to set as your default:")


def _pack_keyboard(state: dict):
    """The friend's /kang picker: packs in a 2-column grid,
    then Create New Pack (green) + Quick Kang (blue), then
    Cancel (red) full-width."""
    rows = []
    packs = state["packs"]
    for i in range(0, len(packs), 2):
        rows.append([
            _btn(p["title"], f"stk:pick:{p['name']}", "primary")
            for p in packs[i:i + 2]])
    rows.append([
        _btn("Create New Pack", "stk:new", "success"),
        _btn("Quick Kang", "stk:quick", "primary")])
    rows.append([_btn("🗑️ Cancel", "stk:cancel", "danger")])
    return InlineKeyboardMarkup(rows)


def _packs_view_text(state: dict) -> str:
    if not state["packs"]:
        return ("🎭 Sticker packs\n\n"
                "You have no packs yet. Reply to a sticker, photo "
                "or GIF with /kang and pick “New pack” 🙂"
                f"\n\nSticker v{VERSION}")
    lines = ["🎭 Sticker packs\n"]
    for p in state["packs"]:
        mark = " ✅ default" if p["name"] == state.get("default") else ""
        lines.append(f"• {p['title']}{mark}")
    lines.append("\nTap a pack to set it as the default — /kang "
                 "then goes straight in.")
    lines.append(f"\nSticker v{VERSION}")
    return "\n".join(lines)


def _packs_view_keyboard(state: dict):
    rows = []
    for p in state["packs"]:
        mark = "✅ " if p["name"] == state.get("default") else ""
        rows.append([InlineKeyboardButton(
            f"{mark}{p['title']}",
            callback_data=f"stk:setdef:{p['name']}")])
    rows.append([InlineKeyboardButton(
        "🗑️ Delete a pack", callback_data="stk:delmenu")])
    rows.append([InlineKeyboardButton(
        "« Back", callback_data="mail:hub")])
    return InlineKeyboardMarkup(rows)


def _capture_target(src):
    """(file_id, kind, format) for the replied-to media, or
    (None, None, None) when there is none to kang."""
    if not src:
        return None, None, None
    if src.sticker:
        fmt = ("animated" if src.sticker.is_animated else
               "video" if src.sticker.is_video else "static")
        return src.sticker.file_id, "sticker", fmt
    if src.photo:
        return src.photo[-1].file_id, "photo", "static"
    doc = src.animation or src.document
    if doc:
        return doc.file_id, "gif", "video"
    return None, None, None


async def kang_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The friend's /kang flow: capture only the file_id, then
    show the pack picker right away — no download, no waiting.
    The sticker is fetched + converted only after you pick a
    pack. Works even without a sticker: picking a pack then
    just selects it as the default."""
    msg = update.message
    src = msg.reply_to_message
    emoji = (context.args[0] if context.args else None) or \
        (src.sticker.emoji if src and src.sticker else None) or "⭐"
    user = update.effective_user
    state = await _recover_packs(user, context)
    file_id, kind, fmt = _capture_target(src)
    _store_pending(update, {
        "file_id": file_id, "kind": kind, "format": fmt,
        "emoji": emoji, "awaiting": None, "at": time.time()})
    await msg.reply_text(
        _kang_picker_text(file_id is not None),
        parse_mode="HTML",
        reply_markup=_pack_keyboard(state))


async def _collect_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The title for a new pack, after tapping Create New Pack.
    It only matches when a pack title is actually awaited (see
    _AwaitingPackTitle) and stops the update once the title is
    used. This is the bug that broke the flow twice over:
    PTB runs only ONE handler per group, and a plain-text
    collector that matches every message swallows the update
    for the others — so the downloaders' handler answered
    "Please send a valid link." to the title, and the sticker
    collector (group 1, behind the QR collector) never ran at
    all. A pack title is not a link and must never reach the
    downloaders."""
    pend = _pending_for(update)
    if not pend or pend.get("awaiting") != "packtitle":
        return
    msg = update.message
    if not msg or not msg.text or msg.text.startswith("/"):
        return
    title = re.sub(r"\s+", " ", msg.text.strip())[:64]
    if not title:
        await msg.reply_text("Send a valid pack name 🙂")
        raise ApplicationHandlerStop
    if not pend.get("file_id"):
        _store_pending(update, None)
        await msg.reply_text(
            "A pack needs its first sticker — reply to a sticker, "
            "photo or GIF with /kang and pick “New pack” 🙂")
        raise ApplicationHandlerStop
    pend["awaiting"] = None
    user = update.effective_user
    state = _user_packs(user.id)
    try:
        file_bytes, fmt = await _prepare_sticker(context, pend)
        name = await _create_pack(
            context, user, title, file_bytes, fmt, pend["emoji"])
    except Exception as e:
        _store_pending(update, None)
        if pil_missing_error(e):
            await msg.reply_text(PIL_MISSING_MSG)
        else:
            await msg.reply_text(f"❌ {e}")
        raise ApplicationHandlerStop
    _register_pack(state, name, title)
    _store_pending(update, None)
    await msg.reply_text(
        f"✅ Created pack <b>{title}</b> and added the sticker!\n"
        f"https://t.me/addstickers/{name}",
        parse_mode="HTML")
    raise ApplicationHandlerStop


async def _kang_into(update: Update, context, q, name: str):
    """Add the pending sticker to pack `name`. Returns True on
    success (caller edits the message), False otherwise."""
    pend = _pending_for(update)
    if not pend:
        try:
            await q.edit_message_text(
                "That sticker expired — /kang it again 🙂")
        except Exception:
            pass
        return False
    user = q.from_user
    state = _user_packs(user.id)
    if not pend.get("file_id"):
        # No sticker in this /kang — picking a pack just makes
        # it the default.
        if any(p["name"] == name for p in state["packs"]):
            state["default"] = name
            _save_state()
        title = next((p["title"] for p in state["packs"]
                      if p["name"] == name), name)
        _store_pending(update, None)
        try:
            await q.edit_message_text(
                f"✅ <b>{title}</b> is now your default pack.\n"
                "Reply to a sticker, photo or GIF with /kang "
                "to add it 🙂",
                parse_mode="HTML")
        except Exception:
            pass
        return False
    try:
        await q.edit_message_text("🔄 Stealing it...")
    except Exception:
        pass
    try:
        file_bytes, fmt = await _prepare_sticker(context, pend)
        result = await _add_to_pack(
            context, user.id, name, file_bytes, fmt, pend["emoji"])
    except Exception as e:
        _store_pending(update, None)
        try:
            if pil_missing_error(e):
                await q.edit_message_text(PIL_MISSING_MSG)
            else:
                await q.edit_message_text(f"❌ {e}")
        except Exception:
            pass
        return False
    _store_pending(update, None)
    if result == "ok":
        state["default"] = name
        _save_state()
        title = next((p["title"] for p in state["packs"]
                      if p["name"] == name), name)
        try:
            await q.edit_message_text(
                f"✅ Added to <b>{title}</b>! "
                f"https://t.me/addstickers/{name}",
                parse_mode="HTML")
        except Exception:
            pass
        return True
    if result == "gone":
        state["packs"] = [p for p in state["packs"]
                          if p["name"] != name]
        if state.get("default") == name:
            state["default"] = None
        _save_state()
        try:
            await q.edit_message_text(
                "That pack doesn't exist anymore — /kang it "
                "again and pick another 🙂")
        except Exception:
            pass
        return False
    try:
        await q.edit_message_text(
            "That pack is full (120 static / 50 animated "
            "or video stickers). Make a new pack 🙂")
    except Exception:
        pass
    return False


async def stk_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        await q.answer()
    except Exception:
        pass
    user = q.from_user
    state = _user_packs(user.id)
    if action == "cancel":
        _store_pending(update, None)
        try:
            await q.edit_message_text("❌ Cancelled.")
        except Exception:
            pass
        return
    if action == "packs":
        state = await _recover_packs(user, context)
        try:
            await q.edit_message_text(
                _packs_view_text(state),
                reply_markup=_packs_view_keyboard(state))
        except Exception:
            pass
        return
    if action == "setdef" and len(parts) > 2:
        name = ":".join(parts[2:])
        if any(p["name"] == name for p in state["packs"]):
            state["default"] = name
            _save_state()
            title = next(p["title"] for p in state["packs"]
                         if p["name"] == name)
            try:
                await q.answer(f"Default pack: {title} ✅")
            except Exception:
                pass
            try:
                await q.edit_message_text(
                    _packs_view_text(state),
                    reply_markup=_packs_view_keyboard(state))
            except Exception:
                pass
        return
    if action == "delmenu":
        rows = []
        for p in state["packs"]:
            rows.append([InlineKeyboardButton(
                f"🗑️ {p['title']}",
                callback_data=f"stk:del:{p['name']}")])
        rows.append([InlineKeyboardButton(
            "« Back", callback_data="stk:packs")])
        try:
            await q.edit_message_text(
                "🗑️ Which pack should I delete? This removes it "
                "for everyone.",
                reply_markup=InlineKeyboardMarkup(rows))
        except Exception:
            pass
        return
    if action == "del" and len(parts) > 2:
        name = ":".join(parts[2:])
        title = next((p["title"] for p in state["packs"]
                      if p["name"] == name), name)
        try:
            await q.edit_message_text(
                f"Delete pack <b>{title}</b>? This removes it for "
                "everyone.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        "Yes, delete it",
                        callback_data=f"stk:delok:{name}")],
                    [InlineKeyboardButton(
                        "« Back", callback_data="stk:packs")]]))
        except Exception:
            pass
        return
    if action == "delok" and len(parts) > 2:
        name = ":".join(parts[2:])
        try:
            await context.bot.delete_sticker_set(name)
        except Exception as e:
            try:
                await q.edit_message_text(f"❌ {e}")
            except Exception:
                pass
            return
        state["packs"] = [p for p in state["packs"]
                          if p["name"] != name]
        if state.get("default") == name:
            state["default"] = (state["packs"][0]["name"]
                                if state["packs"] else None)
        _save_state()
        try:
            await q.edit_message_text(
                "👋 Pack deleted.\n\n" + _packs_view_text(state),
                reply_markup=_packs_view_keyboard(state))
        except Exception:
            pass
        return
    if action == "new":
        pend = _pending_for(update)
        if not pend or not pend.get("file_id"):
            try:
                await q.edit_message_text(
                    "To make a new pack, reply to a sticker, photo "
                    "or GIF with /kang and pick “New pack” — a pack "
                    "needs its first sticker to be created 🙂")
            except Exception:
                pass
            return
        pend["awaiting"] = "packtitle"
        _store_pending(update, pend)
        try:
            await q.edit_message_text(
                "<b>Create New Sticker Pack</b>\n\n"
                "Send a name for your new sticker pack below.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    _btn("🗑️ Cancel", "stk:cancel", "danger")]]))
        except Exception:
            pass
        return
    if action == "quick":
        pend = _pending_for(update)
        if not pend:
            try:
                await q.edit_message_text(
                    "That sticker expired — /kang it again 🙂")
            except Exception:
                pass
            return
        if not pend.get("file_id"):
            try:
                await q.edit_message_text(
                    "Reply to a sticker, photo or GIF with /kang "
                    "to add it to your pack 🙂")
            except Exception:
                pass
            return
        default = state.get("default")
        if default and not any(p["name"] == default
                               for p in state["packs"]):
            default = None
        if not default and state["packs"]:
            default = state["packs"][0]["name"]
            state["default"] = default
            _save_state()
        if not default:
            # First pack ever: create it with this sticker.
            title = f"{user.first_name or 'My'}'s Pack"
            try:
                await q.edit_message_text("🔄 Stealing it...")
            except Exception:
                pass
            try:
                file_bytes, fmt = await _prepare_sticker(context, pend)
                name = await _create_pack(
                    context, user, title, file_bytes, fmt,
                    pend["emoji"])
            except Exception as e:
                _store_pending(update, None)
                try:
                    if pil_missing_error(e):
                        await q.edit_message_text(PIL_MISSING_MSG)
                    else:
                        await q.edit_message_text(f"❌ {e}")
                except Exception:
                    pass
                return
            _register_pack(state, name, title)
            _store_pending(update, None)
            try:
                await q.edit_message_text(
                    f"✅ Created pack <b>{title}</b> and added the "
                    f"sticker!\nhttps://t.me/addstickers/{name}",
                    parse_mode="HTML")
            except Exception:
                pass
            return
        await _kang_into(update, context, q, default)
        return
    if action == "pick" and len(parts) > 2:
        name = ":".join(parts[2:])
        await _kang_into(update, context, q, name)
        return

# ---------------- /q : quote stickers ----------------

# /q renders with the QuotLy API first (bot.lyo.su) — the same
# engine the friend's bot uses, so emoji, flags, fancy names
# and Bangla come out exactly like his. If the API can't be
# reached, the bot falls back to the local renderer below,
# which draws the same bubble shape with per-character font
# fallback (verified glyph-by-glyph, so nothing renders as
# tofu boxes). The quoted text and the sender's name/avatar
# are sent to the QuotLy API to render; the avatar is first
# uploaded to telegra.ph (anonymous, unlisted link) because
# the API needs a public URL for it — Telegram file_ids are
# scoped to our bot and the API server can't download them.

QUOTLY_URL = "https://bot.lyo.su/quote/generate"
TELEGRAPH_UPLOAD_URL = "https://telegra.ph/upload"

_FONT_DIRS = (
    "/usr/share/fonts/truetype/dejavu/",
    "/usr/share/fonts/truetype/noto/",
    "/system/fonts/",
    "/product/fonts/",
    "/system_ext/fonts/",
    "/vendor/fonts/",
    "/data/data/com.termux/files/usr/share/fonts/truetype/dejavu/",
)
# Fonts the bot downloads once (into <bot>/fonts/) when the
# phone doesn't have them. Bengali/Math/Symbols2 come as
# single files from google/fonts; DejaVu comes as a release
# ZIP (no single-file URL). DejaVu is the one font that has
# everything a Telegram name needs — — (U+2014), » (U+00BB),
# ✝ (U+271D) and all Latin — so once it is there, no
# character of a name is ever dropped. NotoColorEmoji has no
# stable raw URL, so it is only used when it is already on
# the device — every Android phone ships it at
# /system/fonts/NotoColorEmoji.ttf.
_FONT_DL = {
    "NotoSansBengali-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosansbengali/NotoSansBengali%5Bwdth%2Cwght%5D.ttf",
    "NotoSansBengali-Bold.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosansbengali/NotoSansBengali%5Bwdth%2Cwght%5D.ttf",
    "NotoSansMath-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosansmath/NotoSansMath-Regular.ttf",
    "NotoSansSymbols2-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosanssymbols2/NotoSansSymbols2-Regular.ttf",
    "NotoSansSymbols-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosanssymbols/NotoSansSymbols-Regular.ttf",
}
_FONT_ZIP = {
    "DejaVuSans.ttf": (
        "https://github.com/dejavu-fonts/dejavu-fonts/releases/"
        "download/version_2_37/dejavu-fonts-ttf-2.37.zip"),
    "DejaVuSans-Bold.ttf": (
        "https://github.com/dejavu-fonts/dejavu-fonts/releases/"
        "download/version_2_37/dejavu-fonts-ttf-2.37.zip"),
}
# kind -> (regular candidates, bold candidates), first file
# that exists AND has the glyph wins (checked per character).
_FONT_CANDIDATES = {
    "latin": (["DejaVuSans.ttf", "Roboto-Regular.ttf",
               "NotoSans-Regular.ttf"],
              ["DejaVuSans-Bold.ttf", "Roboto-Bold.ttf",
               "NotoSans-Bold.ttf"]),
    "bengali": (["NotoSansBengali-Regular.ttf"],
                ["NotoSansBengali-Bold.ttf",
                 "NotoSansBengali-Regular.ttf"]),
    "math": (["NotoSansMath-Regular.ttf"],
             ["NotoSansMath-Regular.ttf"]),
    "symbol": (["DejaVuSans.ttf", "NotoSansSymbols2-Regular.ttf",
                "NotoSansSymbols-Regular.ttf", "Roboto-Regular.ttf"],
               ["DejaVuSans-Bold.ttf", "NotoSansSymbols2-Regular.ttf",
                "NotoSansSymbols-Regular.ttf", "Roboto-Bold.ttf"]),
    "cjk": (["NotoSansCJK-Regular.ttc", "DroidSansFallback.ttf"],
            ["NotoSansCJK-Bold.ttc", "DroidSansFallback.ttf"]),
    "emoji": (["NotoColorEmoji.ttf"], ["NotoColorEmoji.ttf"]),
}
_FONT_PATH_CACHE: dict = {}
_FONT_OBJ_CACHE: dict = {}
_GLYPH_CACHE: dict = {}
_MISS_SIG_CACHE: dict = {}
_FLAG_CACHE: dict = {}
_MEASURE_DRAW = None


def _project_fonts_dir():
    return Path(__file__).resolve().parent.parent / "fonts"


def _find_font_file(fname: str):
    """Path to a font file, downloading it once into <bot>/fonts/
    when a download URL is known. Cached, including failures,
    so a missing font is never re-fetched per character."""
    if fname in _FONT_PATH_CACHE:
        return _FONT_PATH_CACHE[fname]
    path = None
    for d in _FONT_DIRS:
        p = Path(d) / fname
        if p.is_file():
            path = str(p)
            break
    if path is None:
        p = _project_fonts_dir() / fname
        if p.is_file():
            path = str(p)
    if path is None and fname in _FONT_DL:
        try:
            import requests
            _project_fonts_dir().mkdir(parents=True, exist_ok=True)
            r = requests.get(_FONT_DL[fname], timeout=60)
            if (r.ok and len(r.content) > 10_000
                    and r.content[:4] in (
                        b"\x00\x01\x00\x00", b"OTTO", b"true",
                        b"ttcf")):
                p.write_bytes(r.content)
                path = str(p)
        except Exception:
            path = None
    if path is None and fname in _FONT_ZIP:
        try:
            import requests
            import zipfile
            _project_fonts_dir().mkdir(parents=True, exist_ok=True)
            r = requests.get(_FONT_ZIP[fname], timeout=120)
            if r.ok and r.content[:2] == b"PK":
                zf = zipfile.ZipFile(io.BytesIO(r.content))
                for member in zf.namelist():
                    base = member.rsplit("/", 1)[-1]
                    if base in _FONT_ZIP:
                        data = zf.read(member)
                        if data[:4] in (
                                b"\x00\x01\x00\x00", b"OTTO",
                                b"true"):
                            (_project_fonts_dir() / base).write_bytes(
                                data)
                if p.is_file():
                    path = str(p)
        except Exception:
            path = None
    _FONT_PATH_CACHE[fname] = path
    return path


def _load_font_obj(path: str, size: int):
    from PIL import ImageFont
    key = (path, size)
    if key not in _FONT_OBJ_CACHE:
        try:
            _FONT_OBJ_CACHE[key] = ImageFont.truetype(path, size)
        except Exception:
            _FONT_OBJ_CACHE[key] = None
    return _FONT_OBJ_CACHE[key]


def _font_has_glyph(font, ch: str) -> bool:
    """True when the font really has a glyph for ch. A missing
    glyph renders as the font's .notdef box, which has the same
    bbox + advance as a known-missing char (private-use U+E000)
    — so equal signatures mean 'no glyph'."""
    try:
        key = (id(font), ch)
        if key in _GLYPH_CACHE:
            return _GLYPH_CACHE[key]
        miss_key = id(font)
        if miss_key not in _MISS_SIG_CACHE:
            _MISS_SIG_CACHE[miss_key] = (
                font.getbbox("\ue000"), font.getlength("\ue000"))
        sig = (font.getbbox(ch), font.getlength(ch))
        has = sig != _MISS_SIG_CACHE[miss_key]
        _GLYPH_CACHE[key] = has
        return has
    except Exception:
        return True


def _pick_font(kind: str, bold: bool, size: int, ch: str):
    """First candidate font that exists and has the glyph for
    ch, or None. Emoji fonts are bitmaps at one fixed size
    (109 for NotoColorEmoji) and are never glyph-checked."""
    names = _FONT_CANDIDATES[kind][1 if bold else 0]
    for fname in names:
        path = _find_font_file(fname)
        if not path:
            continue
        want = 109 if kind == "emoji" else size
        font = _load_font_obj(path, want)
        if font is None:
            continue
        if kind == "emoji" or _font_has_glyph(font, ch):
            return font
    return None


def _char_kind(ch: str) -> str:
    o = ord(ch)
    if (o in (0x200D, 0x200C, 0xFE0E, 0xFE0F, 0x20E3)
            or 0x300 <= o <= 0x36F):
        return "joiner"
    if 0x1F1E6 <= o <= 0x1F1FF or 0x1F000 <= o <= 0x1FAFF:
        return "emoji"
    if 0x980 <= o <= 0x9FF:
        return "bengali"
    if 0x1D400 <= o <= 0x1D7FF:
        return "math"
    if (0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF
            or 0xAC00 <= o <= 0xD7AF):
        return "cjk"
    if 0x2200 <= o <= 0x2BFF:
        return "symbol"
    return "latin"


def _seg_append(runs: list, ch: str, bold: bool, size: int):
    kind = _char_kind(ch)
    if kind == "joiner":
        if runs:
            runs[-1]["text"] += ch
        return
    font = _pick_font(kind, bold, size, ch)
    if font is None:
        if kind == "math":
            # No math font: NFKD turns 𝐖 into plain W.
            for pch in unicodedata.normalize("NFKD", ch):
                _seg_append(runs, pch, bold, size)
            return
        if kind == "symbol":
            font = _pick_font("latin", bold, size, ch)
            if font is None:
                return
            kind = "latin"
        else:
            # emoji/Bengali/CJK with no font on the device:
            # drop the char instead of drawing a tofu box.
            return
    if (runs and runs[-1]["kind"] == kind
            and runs[-1]["font"] is font):
        runs[-1]["text"] += ch
    else:
        runs.append({"kind": kind, "font": font, "text": ch,
                     "size": size})


def _flag_png(cc: str):
    """(path, aspect) for a country-code flag PNG from flagcdn,
    downloaded once into <bot>/fonts/flags/. Returns None when
    the download fails. This is how the local renderer draws
    flags even when the phone has no colour-emoji font or no
    Raqm shaping — the flag is a picture, not a glyph."""
    cc = cc.lower()
    if cc in _FLAG_CACHE:
        return _FLAG_CACHE[cc]
    result = None
    try:
        from PIL import Image
        d = _project_fonts_dir() / "flags"
        p = d / f"{cc}.png"
        if not p.is_file():
            import requests
            r = requests.get(f"https://flagcdn.com/w160/{cc}.png",
                             timeout=20)
            if r.ok and r.content[:8] == b"\x89PNG\r\n\x1a\n":
                d.mkdir(parents=True, exist_ok=True)
                p.write_bytes(r.content)
        if p.is_file():
            with Image.open(p) as im:
                result = (str(p), im.size[0] / im.size[1])
    except Exception:
        result = None
    _FLAG_CACHE[cc] = result
    return result


def _segment(text: str, bold: bool, size: int) -> list:
    """Split text into runs of (kind, font, text) — one run per
    font change, so a decorated name like '—🇧🇩 »𝐖𝐢𝐧𝐭𝐞𝐫𝐠𝐫𝐞𝐞𝐧
    𝐌𝐚𝐫𝐬✝' draws its flag from the emoji font, its fancy
    letters from the math font and the rest from Roboto."""
    runs: list = []
    i = 0
    while i < len(text):
        ch = text[i]
        # A flag (two regional indicators) is a picture, not a
        # glyph: if its PNG is available, make a run for it even
        # when the phone has no colour-emoji font at all — the
        # run would otherwise be dropped before the PNG could
        # ever attach to it.
        if (0x1F1E6 <= ord(ch) <= 0x1F1FF
                and i + 1 < len(text)
                and 0x1F1E6 <= ord(text[i + 1]) <= 0x1F1FF):
            cc = "".join(chr(0x61 + ord(c) - 0x1F1E6)
                         for c in text[i:i + 2])
            got = _flag_png(cc)
            if got:
                runs.append({"kind": "emoji", "font": None,
                             "text": text[i:i + 2], "size": size,
                             "flag": (cc, got[0], got[1])})
                i += 2
                continue
        _seg_append(runs, ch, bold, size)
        i += 1
    return runs


def _measure_draw():
    global _MEASURE_DRAW
    if _MEASURE_DRAW is None:
        from PIL import Image, ImageDraw
        _MEASURE_DRAW = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    return _MEASURE_DRAW


def _emoji_glyph_count(s: str) -> int:
    """How many emoji glyphs a run draws as: a flag (RI pair)
    is 1, a ZWJ family is 1, an emoji + VS16 is 1."""
    n = 0
    prev_ri = False
    prev_zwj = False
    for ch in s:
        o = ord(ch)
        if o in (0xFE0F, 0x200D) or 0x300 <= o <= 0x36F \
                or o == 0x20E3:
            prev_zwj = (o == 0x200D)
            continue
        if prev_zwj:
            prev_zwj = False
            prev_ri = False
            continue
        if 0x1F1E6 <= o <= 0x1F1FF:
            if prev_ri:
                prev_ri = False
                continue
            prev_ri = True
            n += 1
            continue
        prev_ri = False
        n += 1
    return max(n, 1)


def _run_flag(run: dict):
    """If a run is exactly one flag (two regional indicators),
    return (country_code, png_path, aspect) or None. Cached
    on the run so layout and drawing agree on the width."""
    if "flag" not in run:
        run["flag"] = None
        t = run["text"]
        if len(t) == 2 and all(
                0x1F1E6 <= ord(c) <= 0x1F1FF for c in t):
            cc = "".join(chr(0x61 + ord(c) - 0x1F1E6) for c in t)
            got = _flag_png(cc)
            if got:
                run["flag"] = (cc, got[0], got[1])
    return run["flag"]


def _run_width(run: dict) -> float:
    if run["kind"] == "emoji":
        flag = _run_flag(run)
        if flag:
            return run["size"] * flag[2]
        return _emoji_glyph_count(run["text"]) * run["size"]
    return _measure_draw().textlength(run["text"], font=run["font"])


def _runs_width(runs: list) -> float:
    return sum(_run_width(r) for r in runs)


def _space_width(bold: bool, size: int) -> float:
    font = _pick_font("latin", bold, size, " ")
    if font is None:
        return size * 0.35
    return _measure_draw().textlength(" ", font=font)


def _wrap_text_runs(text: str, bold: bool, size: int,
                    max_w: float) -> list:
    """Word-wrap into lines; a line is a list of words, a word
    is a list of runs. Over-wide single words are broken
    character by character so a long URL never overflows."""
    lines: list = []
    for para in text.split("\n"):
        if not para.strip():
            lines.append([])
            continue
        words: list = []
        for w in para.split(" "):
            if not w:
                continue
            wruns = _segment(w, bold, size)
            if wruns:
                words.append(wruns)
        space_w = _space_width(bold, size)
        cur: list = []
        cur_w = 0.0
        for wruns in words:
            ww = sum(_run_width(r) for r in wruns)
            if ww > max_w:
                # break this word into single characters
                chars: list = []
                for r in wruns:
                    for ch in r["text"]:
                        chars.append(_segment(ch, bold, size))
                for cruns in chars:
                    cw = sum(_run_width(r) for r in cruns)
                    if cur and cur_w + space_w + cw > max_w:
                        lines.append(cur)
                        cur, cur_w = [cruns], cw
                    else:
                        if cur:
                            cur_w += space_w
                        cur.append(cruns)
                        cur_w += cw
                continue
            add = ww if not cur else ww + space_w
            if cur and cur_w + add > max_w:
                lines.append(cur)
                cur, cur_w = [wruns], ww
            else:
                cur.append(wruns)
                cur_w += add
        if cur:
            lines.append(cur)
    return lines


def _flatten_line(words: list, bold: bool, size: int) -> list:
    """Words -> one run list with a space run between words."""
    runs: list = []
    for i, wruns in enumerate(words):
        if i:
            _seg_append(runs, " ", bold, size)
        runs.extend(wruns)
    return runs


def _fit_text(text: str, bold: bool, sizes: tuple,
              max_w: float):
    """(size, runs) with the text shrunk until it fits, then
    truncated with … as a last resort."""
    for size in sizes:
        runs = _segment(text, bold, size)
        if runs and _runs_width(runs) <= max_w:
            return size, runs
    size = sizes[-1]
    t = text
    while len(t) > 1:
        runs = _segment(t + "…", bold, size)
        if runs and _runs_width(runs) <= max_w:
            return size, runs
        t = t[:-1]
    return size, _segment("…", bold, size)


def _initials(name: str) -> str:
    """First letters of the first two words, ignoring leading
    decoration ("— »Wintergreen Mars" -> "WM", not "—»").
    NFKD first: the name's fancy math-bold letters (𝐖) are
    alphanumeric, so without this the initials come out as
    math-bold too — and the latin font has no glyphs for them."""
    name = unicodedata.normalize("NFKD", name)
    letters = []
    for word in name.split():
        clean = "".join(c for c in word if c.isalnum())
        if clean:
            letters.append(clean[0])
        if len(letters) == 2:
            break
    return "".join(letters).upper() or "?"


def _draw_runs(draw, img, x: float, y: float, runs: list,
               fill: str):
    """Draw run list at (x, y). Emoji runs are rendered on a
    layer with the bitmap emoji font (size 109 only), then
    resized to the text size and pasted in colour."""
    from PIL import Image, ImageDraw
    for run in runs:
        if run["kind"] == "emoji":
            flag = _run_flag(run)
            if flag:
                with Image.open(flag[1]) as fim:
                    fim = fim.convert("RGBA")
                    w = int(round(run["size"] * flag[2]))
                    fim = fim.resize((w, run["size"]), Image.LANCZOS)
                    img.paste(fim, (int(x), int(y)), fim)
                x += w
                continue
            if run["font"] is None:
                # Emoji with no font and no flag picture: leave
                # a gap instead of drawing a tofu box.
                x += _run_width(run)
                continue
            n = _emoji_glyph_count(run["text"])
            w = n * run["size"]
            layer = Image.new("RGBA", (n * 109, 109), (0, 0, 0, 0))
            ImageDraw.Draw(layer).text(
                (0, 0), run["text"], font=run["font"],
                embedded_color=True)
            layer = layer.resize((w, run["size"]), Image.LANCZOS)
            img.paste(layer, (int(x), int(y)), layer)
            x += w
        else:
            draw.text((x, y), run["text"], font=run["font"],
                      fill=fill)
            x += _run_width(run)
    return x


def _render_quote(name: str, text: str, color: str,
                  avatar_bytes: bytes = None) -> bytes:
    """Local fallback renderer: a QuotLy-style bubble (512 wide,
    height sized to the content) with the sender's real avatar
    or initials, the ORIGINAL name (flag, fancy letters and
    all) and the original text — nothing cleaned away."""
    from PIL import Image, ImageDraw
    name = (name or "").strip() or "Mars"
    text = (text or "").strip() or "[emoji]"
    W = 512
    P = 24
    D = 64
    tx = P + D + 14
    max_text_w = W - tx - P
    name_size, name_runs = _fit_text(
        name, True, (30, 26, 22, 18), max_text_w)
    lines = _wrap_text_runs(text, False, 28, max_text_w)
    lines = lines[:7]
    if len(lines) == 7:
        last = _flatten_line(lines[-1], False, 28)
        dot_font = _pick_font("latin", False, 28, "…")
        if dot_font is not None:
            last.append({"kind": "latin", "font": dot_font,
                         "text": "…", "size": 28})
        lines[-1] = [last]
    line_h = 40
    content_h = max(D, 34 + 6 + line_h * max(len(lines), 1))
    H = P + content_h + P
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, W - 4, H - 4], radius=26,
                           fill=(27, 20, 41, 255))
    # avatar: circle, 64px, at (24, 24)
    ax, ay = P, P
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
            av.thumbnail((D, D))
            canvas = Image.new("RGBA", (D, D), (0, 0, 0, 0))
            mask = Image.new("L", (D, D), 0)
            ImageDraw.Draw(mask).ellipse([0, 0, D - 1, D - 1],
                                         fill=255)
            sq = Image.new("RGBA", (D, D), (0, 0, 0, 0))
            sq.paste(av, ((D - av.width) // 2,
                          (D - av.height) // 2))
            canvas.paste(sq, (0, 0), mask)
            img.paste(canvas, (ax, ay), canvas)
            avatar_bytes = True
        except Exception:
            avatar_bytes = None
    if not avatar_bytes:
        initials = _initials(name)
        mask = Image.new("L", (D, D), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, D - 1, D - 1], fill=255)
        tile = Image.new("RGBA", (D, D), color + "FF")
        img.paste(tile, (ax, ay), mask)
        font = _pick_font("latin", True, 30, initials[0])
        if font is not None:
            bbox = draw.textbbox((0, 0), initials, font=font)
            draw.text((ax + (D - (bbox[2] - bbox[0])) // 2,
                       ay + (D - (bbox[3] - bbox[1])) // 2 - 2),
                      initials, font=font, fill="white")
    # name next to the avatar
    _draw_runs(draw, img, tx, ay + 2, name_runs, color)
    # message text below the name, same column as the name
    y = ay + 34 + 6
    for words in lines:
        if not words:
            y += line_h
            continue
        _draw_runs(draw, img, tx, y,
                   _flatten_line(words, False, 28), "white")
        y += line_h
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=92)
    return out.getvalue()


def _quotly_quote(name: str, text: str, user_id: int,
                  username: str | None,
                  avatar_bytes: bytes | None):
    """Render via the QuotLy API (bot.lyo.su/quote/generate) —
    the engine the friend's bot uses. Returns WEBP bytes, or
    None when the API can't be reached (the caller then uses
    the local renderer). The avatar is uploaded to telegra.ph
    first because the API needs a public URL for it."""
    import base64
    import requests
    avatar_url = None
    if avatar_bytes:
        try:
            r = requests.post(
                TELEGRAPH_UPLOAD_URL,
                files={"file": ("avatar.jpg", io.BytesIO(avatar_bytes),
                                "image/jpeg")},
                timeout=20)
            src = r.json()[0].get("src")
            if src:
                avatar_url = "https://telegra.ph" + src
        except Exception:
            avatar_url = None
    frm = {"id": user_id or 0, "name": name}
    if username:
        frm["username"] = username
    if avatar_url:
        frm["photo"] = {"url": avatar_url}
    payload = {
        "type": "quote", "format": "webp",
        "backgroundColor": "#1b1429", "width": 512,
        "height": 768, "scale": 2,
        "messages": [{"entities": [], "avatar": True, "from": frm,
                      "text": text, "replyMessage": {}}]}
    try:
        r = requests.post(QUOTLY_URL, json=payload, timeout=45)
        data = r.json()
        raw = base64.b64decode(data.get("result", {}).get("image", ""))
        if data.get("ok") and raw[:4] == b"RIFF" \
                and b"WEBP" in raw[:16]:
            return raw
    except Exception as e:
        print(f"[quotly] failed: {e}")
    return None


async def quote_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    text = None
    target = None
    if msg.reply_to_message and (
            msg.reply_to_message.text or msg.reply_to_message.caption):
        text = (msg.reply_to_message.text or
                msg.reply_to_message.caption)
        target = msg.reply_to_message.from_user
    elif context.args:
        text = " ".join(context.args)
        target = update.effective_user
    if not text:
        await msg.reply_text(
            "Reply to a message with /q to quote it, or use "
            "/q <text> for a custom quote 🙂\nExample: /q Hello World")
        return
    text = re.sub(r"\s+", " ", text.strip())[:400]
    name = " ".join(filter(None, [
        target.first_name if target else "",
        target.last_name if target else ""])).strip() or "Mars"
    color = NAME_COLORS[(target.id if target else 0) % len(NAME_COLORS)]
    avatar = None
    if target:
        try:
            photos = await context.bot.get_user_profile_photos(
                target.id, limit=1)
            if photos.photos:
                avatar = await _download_file(
                    context, photos.photos[0][-1].file_id)
        except Exception:
            avatar = None
    webp = None
    try:
        webp = await asyncio.to_thread(
            _quotly_quote, name, text, target.id if target else 0,
            target.username if target else None, avatar)
    except Exception:
        webp = None
    if webp is None:
        # QuotLy API unreachable — local bubble renderer.
        try:
            webp = await asyncio.to_thread(
                _render_quote, name, text, color, avatar)
        except Exception as e:
            if pil_missing_error(e):
                await msg.reply_text(PIL_MISSING_MSG)
            else:
                await msg.reply_text(f"❌ Couldn't make the quote: {e}")
            return
    await msg.reply_sticker(sticker=io.BytesIO(webp))


class _AwaitingPackTitle(filters.MessageFilter):
    """Matches only when this chat+user has a /kang pending
    that is waiting for a pack title. Without this the
    collector would match every plain-text message — and PTB
    runs only ONE handler per group, so the first matching
    TEXT handler swallows the update for all the others."""

    def filter(self, message):
        if not message or not message.text \
                or message.text.startswith("/"):
            return False
        chat = message.chat
        user = message.from_user
        if not chat or not user:
            return False
        pend = _STATE["pending"].get(_pending_key(chat.id, user.id))
        if not pend or pend.get("awaiting") != "packtitle":
            return False
        return time.time() - float(pend.get("at", 0)) < SESSION_TTL


def register(app):
    app.add_handler(CommandHandler("kang", kang_cmd))
    app.add_handler(CommandHandler("q", quote_cmd))
    # Group 0 (and sticker loads before downloaders), but only
    # matching when a pack title is awaited — see
    # _AwaitingPackTitle. The downloaders' plain-text handler
    # is the catch-all that runs when no collector matches.
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _AwaitingPackTitle(),
        _collect_text))
    app.add_handler(CallbackQueryHandler(stk_callback, pattern="^stk:"))
