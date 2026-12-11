"""Qrcode category: /qr — QR codes with size, style, logo, label.

    /qr <text|url>   -> QR photo at once, with an options
                        keyboard under it (Size / Style / Logo /
                        Label). Tapping an option regenerates the
                        same QR with the new setting.
    /qr (reply)      -> QR for the replied message's text.
    /qr              -> interactive mode: asks for the content,
                        then shows the QR with the options.
    /qr wifi <ssid> [password] [WPA|WEP|nopass]
                     -> WiFi QR (WIFI:T:...;S:...;P:...;;).
                        A raw WIFI:T:... string works as-is too.

Options (tapping cycles or prompts, nothing is faked):
- Size: S (512px) / M (1024px) / L (2048px).
- Style: Square / Rounded / Dots (styled QR modules).
- Logo: tap, then send a logo photo — placed in the centre
  with a white rounded background. Tap again to replace it,
  or Remove logo.
- Label: tap, then send the label text — drawn under the QR.

Engine: the `qrcode` library (qrcode[pil], already in
requirements). Styled modules via StyledPilImage; logo and
label composited locally with Pillow. No key, no network.
Sessions expire after 10 minutes.
"""
import asyncio
import io
import re
import time

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto,
    Update)
from telegram.ext import (
    ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters)

MAX_CONTENT = 2000
MAX_DOWNLOAD_MB = 20
SESSION_TTL = 10 * 60
SIZES = ["S", "M", "L"]
SIZE_PX = {"S": 512, "M": 1024, "L": 2048}
STYLES = ["square", "rounded", "dots"]
STYLE_LABEL = {"square": "Square", "rounded": "Rounded",
               "dots": "Dots"}

# (chat_id, user_id) -> {"content", "size", "style",
#   "logo_file_id", "label", "msg_id", "awaiting", "at"}
_SESSIONS: dict = {}


def _escape_wifi(text: str) -> str:
    return re.sub(r"([;,:\"\\])", r"\\\1", text)


def _wifi_content(args: list):
    """['wifi', ssid, password?, auth?] -> WIFI:T:... string."""
    if len(args) < 2:
        return None
    ssid, password = args[1], args[2] if len(args) > 2 else ""
    auth = args[3].upper() if len(args) > 3 else (
        "WPA" if password else "nopass")
    if auth not in ("WPA", "WEP", "NOPASS"):
        auth = "WPA" if password else "nopass"
    return (f"WIFI:T:{auth};S:{_escape_wifi(ssid)};"
            f"P:{_escape_wifi(password)};;")


def _caption(content: str) -> str:
    if content.startswith("WIFI:T:"):
        m = re.search(r"S:((?:\\.|[^;])*)", content)
        ssid = m.group(1).replace("\\;", ";") if m else ""
        return f"📷 WiFi QR: {ssid}" if ssid else "📷 WiFi QR"
    return f"📷 QR for:\n{content[:200]}"


def _keyboard(sess: dict):
    size = sess.get("size", "M")
    style = sess.get("style", "square")
    logo = "🖼️ Logo ✓" if sess.get("logo_file_id") else "🖼️ Logo"
    label = "🏷️ Label ✓" if sess.get("label") else "🏷️ Label"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"📏 Size: {size}",
                              callback_data="qr:size"),
         InlineKeyboardButton(
             f"🎨 Style: {STYLE_LABEL[style]}",
             callback_data="qr:style")],
        [InlineKeyboardButton(logo, callback_data="qr:logo"),
         InlineKeyboardButton(label, callback_data="qr:label")],
    ])


def _load_font(size: int):
    from PIL import ImageFont
    for path in ("/usr/share/fonts/truetype/dejavu/"
                 "DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/system/fonts/Roboto-Bold.ttf",
                 "/system/fonts/DroidSans-Bold.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _make_qr(content: str, size: str = "M", style: str = "square",
             logo_bytes: bytes = None, label: str = None) -> bytes:
    """Render the QR as PNG bytes. Size is the target width in
    px; style picks the module drawer; a logo is centred on a
    white rounded tile; a label is drawn under the code."""
    import qrcode
    from qrcode.image.styledpil import StyledPilImage
    from qrcode.image.styles.moduledrawers import (
        CircleModuleDrawer, RoundedModuleDrawer, SquareModuleDrawer)
    from qrcode.image.styles.colormasks import SolidFillColorMask
    from PIL import Image, ImageDraw

    ec = (qrcode.constants.ERROR_CORRECT_H if logo_bytes else
          qrcode.constants.ERROR_CORRECT_M)
    drawers = {"square": SquareModuleDrawer(),
               "rounded": RoundedModuleDrawer(),
               "dots": CircleModuleDrawer()}
    # First pass with box_size 1, just to count the modules.
    probe = qrcode.QRCode(error_correction=ec, box_size=1, border=2)
    probe.add_data(content)
    probe.make(fit=True)
    modules = len(probe.modules)
    box = max(1, SIZE_PX.get(size, 1024) // (modules + 4))
    qr = qrcode.QRCode(error_correction=ec, box_size=box, border=2)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(
        image_factory=StyledPilImage,
        module_drawer=drawers.get(style, SquareModuleDrawer()),
        color_mask=SolidFillColorMask(
            back_color=(255, 255, 255), front_color=(0, 0, 0)),
    ).convert("RGB")

    if logo_bytes:
        logo = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
        tile_w = img.width // 5
        logo.thumbnail((tile_w, tile_w))
        pad = max(6, tile_w // 12)
        tile = Image.new(
            "RGBA",
            (logo.width + 2 * pad, logo.height + 2 * pad),
            (255, 255, 255, 255))
        mask = Image.new(
            "L", tile.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, tile.width - 1, tile.height - 1],
            radius=pad * 2, fill=255)
        tile.paste(logo, (pad, pad), logo)
        img.paste(tile, ((img.width - tile.width) // 2,
                         (img.height - tile.height) // 2), mask)

    if label:
        strip = max(40, img.height // 9)
        canvas = Image.new(
            "RGB", (img.width, img.height + strip), "white")
        canvas.paste(img, (0, 0))
        draw = ImageDraw.Draw(canvas)
        font_size = int(strip * 0.55)
        font = _load_font(font_size)
        while font_size > 12:
            bbox = draw.textbbox((0, 0), label, font=font)
            if bbox[2] - bbox[0] <= img.width - 20:
                break
            font_size -= 2
            font = _load_font(font_size)
        bbox = draw.textbbox((0, 0), label, font=font)
        draw.text(((img.width - (bbox[2] - bbox[0])) // 2,
                   img.height + (strip - (bbox[3] - bbox[1])) // 2),
                  label, font=font, fill=(0, 0, 0))
        img = canvas

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _session_key(update: Update):
    return (update.effective_chat.id, update.effective_user.id)


def _get_session(update: Update):
    sess = _SESSIONS.get(_session_key(update))
    if sess and time.time() - sess["at"] > SESSION_TTL:
        _SESSIONS.pop(_session_key(update), None)
        return None
    return sess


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


async def _render(sess: dict, context) -> bytes:
    """Make the PNG for a session (logo downloaded if set)."""
    logo = None
    if sess.get("logo_file_id"):
        logo = await _download_file(context, sess["logo_file_id"])
    return await asyncio.to_thread(
        _make_qr, sess["content"], sess.get("size", "M"),
        sess.get("style", "square"), logo, sess.get("label"))


async def _edit_qr(update, context, sess: dict):
    """Regenerate the QR and edit the session's photo message."""
    png = await _render(sess, context)
    media = InputMediaPhoto(
        media=io.BytesIO(png), caption=_caption(sess["content"]))
    try:
        await context.bot.edit_message_media(
            chat_id=update.effective_chat.id,
            message_id=sess["msg_id"], media=media,
            reply_markup=_keyboard(sess))
    except Exception:
        pass


async def _send_qr(update, sess: dict, context):
    png = await _render(sess, context)
    sent = await update.effective_message.reply_photo(
        photo=io.BytesIO(png), caption=_caption(sess["content"]),
        reply_markup=_keyboard(sess))
    sess["msg_id"] = sent.message_id
    return sent


async def qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    content = None
    if context.args and context.args[0].lower() == "wifi":
        content = _wifi_content(context.args)
        if content is None:
            await msg.reply_text(
                "Usage: /qr wifi <ssid> [password] [WPA|WEP|nopass]\n"
                "Example: /qr wifi MyWiFi secret123")
            return
    elif context.args:
        content = " ".join(context.args)
    elif msg.reply_to_message and (
            msg.reply_to_message.text or msg.reply_to_message.caption):
        content = (msg.reply_to_message.text or
                   msg.reply_to_message.caption)
    if content is not None and len(content) > MAX_CONTENT:
        await msg.reply_text(
            "That text is too long for a QR code — keep it under "
            "2,000 characters 🙂")
        return
    sess = {"content": content, "size": "M", "style": "square",
            "logo_file_id": None, "label": None, "msg_id": None,
            "awaiting": None, "at": time.time()}
    _SESSIONS[_session_key(update)] = sess
    if content is None:
        sess["awaiting"] = "content"
        await msg.reply_text(
            "📷 Send me the text, link, WiFi details or email to "
            "turn into a QR code.\n\n"
            "Tip: /qr wifi MyWiFi password — makes a WiFi QR.")
        return
    try:
        await _send_qr(update, sess, context)
    except Exception as e:
        _SESSIONS.pop(_session_key(update), None)
        await msg.reply_text(f"❌ Couldn't create QR code: {e}")


async def _collect_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Content for a fresh /qr, or the label text after tapping
    Label. It only matches when QR text is actually awaited
    (see _AwaitingQrText) and stops the update once the text is
    used — QR content and labels are plain text, and the
    downloaders used to answer "Please send a valid link." to
    them (same bug the sticker pack-title collector had)."""
    sess = _get_session(update)
    if not sess:
        return
    msg = update.message
    if not msg or not msg.text or msg.text.startswith("/"):
        return
    waiting = sess.get("awaiting")
    if waiting == "content":
        content = msg.text.strip()
        if len(content) > MAX_CONTENT:
            await msg.reply_text(
                "That text is too long for a QR code — keep it "
                "under 2,000 characters 🙂")
            raise ApplicationHandlerStop
        sess["content"] = content
        sess["awaiting"] = None
        sess["at"] = time.time()
        try:
            await _send_qr(update, sess, context)
        except Exception as e:
            await msg.reply_text(f"❌ Couldn't create QR code: {e}")
        raise ApplicationHandlerStop
    elif waiting == "label":
        label = re.sub(r"\s+", " ", msg.text.strip())[:60]
        if not label:
            await msg.reply_text("Send a valid label 🙂")
            raise ApplicationHandlerStop
        sess["label"] = label
        sess["awaiting"] = None
        sess["at"] = time.time()
        await _edit_qr(update, context, sess)
        raise ApplicationHandlerStop


async def _collect_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Logo photo after tapping Logo. Group 1."""
    sess = _get_session(update)
    if not sess or sess.get("awaiting") != "logo":
        return
    msg = update.message
    if not msg or not msg.photo:
        return
    sess["logo_file_id"] = msg.photo[-1].file_id
    sess["awaiting"] = None
    sess["at"] = time.time()
    await _edit_qr(update, context, sess)


async def qr_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    action = (q.data or "").split(":")[1] if ":" in (q.data or "") else ""
    try:
        await q.answer()
    except Exception:
        pass
    sess = _get_session(update)
    if not sess or not sess.get("content"):
        try:
            await q.edit_message_caption("That QR expired — run "
                                         "/qr again 🙂")
        except Exception:
            pass
        return
    sess["at"] = time.time()
    if action == "size":
        cur = SIZES.index(sess.get("size", "M"))
        sess["size"] = SIZES[(cur + 1) % len(SIZES)]
        await _edit_qr(update, context, sess)
    elif action == "style":
        cur = STYLES.index(sess.get("style", "square"))
        sess["style"] = STYLES[(cur + 1) % len(STYLES)]
        await _edit_qr(update, context, sess)
    elif action == "logo":
        sess["awaiting"] = "logo"
        rows = []
        if sess.get("logo_file_id"):
            rows.append([InlineKeyboardButton(
                "🗑️ Remove logo", callback_data="qr:unlogo")])
        rows.append([InlineKeyboardButton(
            "« Back", callback_data="qr:back")])
        try:
            await q.edit_message_caption(
                "🖼️ Send me the logo image (PNG/JPG) — I'll place "
                "it in the centre of the QR.",
                reply_markup=InlineKeyboardMarkup(rows))
        except Exception:
            pass
    elif action == "label":
        sess["awaiting"] = "label"
        try:
            await q.edit_message_caption(
                "🏷️ Send the label text — I'll draw it under the "
                "QR.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "« Back", callback_data="qr:back")]]))
        except Exception:
            pass
    elif action == "unlogo":
        sess["logo_file_id"] = None
        sess["awaiting"] = None
        await _edit_qr(update, context, sess)
    elif action == "back":
        sess["awaiting"] = None
        try:
            await q.edit_message_caption(
                _caption(sess["content"]),
                reply_markup=_keyboard(sess))
        except Exception:
            pass


class _AwaitingQrText(filters.MessageFilter):
    """Matches only when this chat+user has a /qr session
    waiting for content or a label. Same reason as the sticker
    pack-title filter: PTB runs only ONE handler per group, so
    a collector that matches every plain-text message swallows
    the update for the other collectors and the downloaders."""

    def filter(self, message):
        if not message or not message.text \
                or message.text.startswith("/"):
            return False
        chat = message.chat
        user = message.from_user
        if not chat or not user:
            return False
        sess = _SESSIONS.get((chat.id, user.id))
        if not sess or sess.get("awaiting") not in (
                "content", "label"):
            return False
        return time.time() - sess["at"] <= SESSION_TTL


def register(app):
    app.add_handler(CommandHandler("qr", qr_cmd))
    # Group 0 (and qrcode loads before downloaders), but only
    # matching when QR text is awaited — see _AwaitingQrText.
    # The downloaders' plain-text handler is the catch-all that
    # runs when no collector matches.
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _AwaitingQrText(),
        _collect_text))
    app.add_handler(MessageHandler(filters.PHOTO, _collect_photo),
                    group=1)
    app.add_handler(CallbackQueryHandler(qr_callback, pattern="^qr:"))
