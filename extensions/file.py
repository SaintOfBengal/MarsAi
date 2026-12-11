"""File category: /fdl — direct download link for a Telegram file.

Reply to a document, video, audio, photo, or animation with
/fdl and the bot makes a public download link for it (videos
also get a stream link), like the friend's bot.

How the link is made: a Telegram bot cannot link a file on its
own — Telegram's own file URL needs the bot token in it, and
sharing that would leak the token. So the bot uploads the file
to a small companion web service (filelink_server.py, same
folder) and that service serves it at a public link.

Setup (needed for real links):
- Deploy filelink_server.py somewhere public (Railway — see
  its docstring) and set FILE_LINK_BASE_URL to its address
  (e.g. https://your-app.up.railway.app) plus FILE_LINK_SECRET
  to the same secret as the server.
- Without FILE_LINK_BASE_URL the bot replies with the file
  details and says the server isn't set up yet, instead of
  faking a link.

Limits: Telegram bots can only download files up to 20 MB,
so bigger files are refused honestly.
"""
import asyncio
import io
import os

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CommandHandler, ContextTypes

MAX_BOT_DOWNLOAD = 20 * 1024 * 1024  # Telegram bot getFile limit


def _base_url() -> str:
    return os.environ.get("FILE_LINK_BASE_URL", "").rstrip("/")


def _fmt_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.2f} KB"
    return f"{n} B"


def _file_info(message):
    """(file_obj, name, size, is_video) for a message, or None."""
    if message.document:
        f = message.document
        return f, f.file_name or "file.bin", f.file_size or 0, False
    if message.video:
        f = message.video
        return f, f.file_name or "video.mp4", f.file_size or 0, True
    if message.animation:
        f = message.animation
        return f, f.file_name or "animation.mp4", f.file_size or 0, True
    if message.audio:
        f = message.audio
        return f, f.file_name or "audio.mp3", f.file_size or 0, False
    if message.voice:
        f = message.voice
        return f, "voice.ogg", f.file_size or 0, False
    if message.photo:
        f = message.photo[-1]
        return f, "photo.jpg", f.file_size or 0, False
    if message.sticker:
        f = message.sticker
        return f, "sticker.webp", f.file_size or 0, False
    return None


def _make_link(base: str, data: bytes, name: str):
    """Upload to the file-link server. Returns (download, stream)."""
    import requests
    headers = {"X-File-Name": name}
    secret = os.environ.get("FILE_LINK_SECRET", "")
    if secret:
        headers["X-Secret"] = secret
    try:
        r = requests.post(f"{base}/upload", data=data,
                          headers=headers, timeout=120)
    except Exception as e:
        raise RuntimeError(
            "Could not reach the file-link server — it may be "
            "down. Try again later.") from e
    if r.status_code == 413:
        raise RuntimeError(
            "The file is too large for the file-link server.")
    if r.status_code != 200:
        raise RuntimeError(
            "The file-link server returned an error "
            f"({r.status_code}).")
    try:
        j = r.json()
        return j["download"], j.get("stream")
    except (ValueError, KeyError):
        raise RuntimeError(
            "The file-link server returned an unreadable "
            "response.") from None


async def fdl_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reply = update.message.reply_to_message
    if not reply:
        await update.message.reply_text(
            "Usage: /fdl (reply to a file)\n\n"
            "Reply to a document, video, audio, photo, or animation "
            "with /fdl and I'll generate a direct download link. "
            "Videos also get a stream link."
        )
        return
    info = _file_info(reply)
    if not info:
        await update.message.reply_text(
            "❌ That message has no file to link. Reply to a "
            "document, video, audio, photo, or animation with /fdl."
        )
        return
    fobj, name, size, is_video = info
    if size and size > MAX_BOT_DOWNLOAD:
        await update.message.reply_text(
            f"❌ That file is {_fmt_size(size)} — Telegram bots can "
            "only download files up to 20 MB, so I can't make a "
            "link for it."
        )
        return
    base = _base_url()
    if not base:
        await update.message.reply_text(
            f"📎 File to Link\n\nFile Name: {name}\n"
            f"File Size: {_fmt_size(size)}\n\n"
            "❌ The file-link server isn't set up yet, so I can't "
            "generate a link.\n\n"
            "Deploy filelink_server.py (it comes with the bot "
            "files) and set FILE_LINK_BASE_URL to its address, "
            "then restart the bot."
        )
        return
    status = await update.message.reply_text("📎 Making your link...")
    try:
        tg_file = await context.bot.get_file(fobj.file_id)
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
        data = buf.getvalue()
        if len(data) > MAX_BOT_DOWNLOAD:
            await status.edit_text(
                "❌ That file is too large — Telegram bots can only "
                "download files up to 20 MB.")
            return
        download, stream = await asyncio.to_thread(
            _make_link, base, data, name)
        text = (f"📎 File to Link\n\nFile Name: {name}\n"
                f"File Size: {_fmt_size(size)}\n\n"
                f"Download: {download}")
        buttons = [[InlineKeyboardButton("⬇️ Download", url=download)]]
        if is_video and stream:
            text += f"\nStream: {stream}"
            buttons[0].append(
                InlineKeyboardButton("▶️ Stream", url=stream))
        await status.edit_text(
            text, reply_markup=InlineKeyboardMarkup(buttons))
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("fdl", fdl_cmd))
