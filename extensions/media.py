"""Media / File / Image / Pdf categories: what the bot does when you
send it a file instead of a command.

Photos (and image documents) are analysed by the AI instead of
getting a file-details reply: the bot reads the text in the image
with OCR, then asks the Groq AI to analyse it together with the
user's caption and the chat history, and replies with suggestions.
Videos, audio, voice, stickers and other documents still get their
real details (size, dimensions, duration, name, type).

Honest limit: Groq retired its vision models (Llama 4 Scout /
Maverick, shut down Mar–Jul 2026), so the bot can't truly *see* a
photo — it reads the text in it. Screenshots, chats, errors and
documents work great; a photo with no readable text gets a clean
message saying so, not file details.

No new commands, no new API key: OCR reuses the existing pipeline
(Datalab / OCR.space / Tesseract) and the AI is the same Groq
setup. Drop this file in extensions/ and main.py auto-loads it —
no other file needs editing.
"""
import asyncio

from telegram import Update
from telegram.ext import ContextTypes, MessageHandler, filters

from extensions.common import is_collecting


def _size(n):
    if n is None:
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def _dur(seconds):
    if seconds is None:
        return "—"
    seconds = int(seconds)
    return f"{seconds // 60}:{seconds % 60:02d} min" if seconds >= 60 else f"{seconds} sec"


async def _analyze_image_bytes(update, data: bytes, filename: str,
                               caption: str):
    """AI analysis of an image (photo or image document). Reads the
    text in the image with OCR, then asks the Groq AI to analyse it
    together with the caption and the chat history. Replies with
    suggestions — never file details.

    Uses ask_groq_models directly (not ask_ai_detailed) so the
    analysis is NOT grounded in a Tavily web search — the answer is
    about this image, not a web fact. Same Groq models and system
    instruction as the chat AI; the text AI itself is untouched.
    """
    # Lazy imports: ai.py and ocr.py are heavy, and media.py loads
    # for every bot start — only pull them in when a photo arrives.
    from extensions.ai import (
        GROQ_MODELS, _get_history, _groq_key, _on_cooldown,
        _push_history, ask_groq_models,
    )
    from extensions.ocr import _ocr_one

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    chat_type = update.effective_chat.type or "private"
    caption = (caption or "").strip()

    # Same cooldown as the AI chat (2s private, 5s group).
    if _on_cooldown(user_id, chat_type):
        await update.message.reply_text(
            "⏳ One sec — give me a moment between questions.")
        return

    status = await update.message.reply_text("🔍 Reading the photo...")
    try:
        # Read the text in the image.
        try:
            ocr_text, _engine = await asyncio.to_thread(
                _ocr_one, data, filename, "eng", False)
        except Exception:
            ocr_text = ""
        ocr_text = (ocr_text or "").strip()
        if not ocr_text:
            # No readable text — the bot can't see the photo.
            await status.delete()
            await update.message.reply_text(
                "I can see you sent a photo, but there's no readable text "
                "in it for me to analyse — and I can't truly *see* photos, "
                "only read the text in them.\n\n"
                "Try a screenshot, a document, or a photo with text in it. "
                "Or use /res to resize it, /img for image tools, "
                "/ocr to read its text, /scan to scan it to PDF.")
            return
        groq_key = _groq_key()
        if not groq_key:
            # No AI key — at least show the text we read.
            await status.delete()
            await update.message.reply_text(
                "Here's the text I found in the photo:\n\n"
                f"{ocr_text[:3000]}\n\n"
                "💡 For AI analysis, set up a Groq key — get one free at "
                "https://console.groq.com/keys and save it in "
                "api/groq_key.txt, then restart the bot.")
            return
        # Ask the AI to analyse the image text + caption + chat.
        prompt = (
            "The user sent a photo. I read the text in it with OCR — "
            "here's what the image says:\n\n"
            f"{ocr_text[:3000]}\n\n"
            + (f"The user's message with the photo: \"{caption}\"\n\n"
               if caption else "The user sent the photo with no message.\n\n")
            + "Look at what the image contains and what the user is asking "
              "about. Give a helpful analysis and practical suggestions "
              "based on the image content and our conversation. If the user "
              "is asking a question about the image, answer it. If they "
              "shared something (a bot reply, a result, an error, a "
              "screenshot), react to it and suggest what to do next. "
              "Keep it focused and concise.")
        answer, _model = await asyncio.to_thread(
            ask_groq_models, prompt, GROQ_MODELS, groq_key,
            _get_history(chat_id))
        _push_history(chat_id, f"[photo] {caption or ocr_text[:200]}", answer)
        await status.delete()
        await update.message.reply_text(answer)
    except Exception as e:
        await status.edit_text(f"❌ {e}")


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return  # channel post — nothing to answer here
    if (update.message.caption or "").startswith("/"):
        return  # a photo with a command caption is a command
    if is_collecting((update.effective_chat.id,
                      update.effective_user.id)):
        return  # a Pdf/Scanner collection session owns this photo
    photo = update.message.photo[-1]  # largest size Telegram sent
    try:
        tg_file = await photo.get_file()
        data = bytes(await tg_file.download_as_bytearray())
    except Exception as e:
        await update.message.reply_text(
            f"❌ Couldn't download that photo: {e}")
        return
    await _analyze_image_bytes(
        update, data, "photo.jpg", update.message.caption or "")


async def video_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    v = update.message.video
    await update.message.reply_text(
        f"🎬 Video\n"
        f"📐 {v.width} × {v.height} px\n"
        f"⏱ {_dur(v.duration)}\n"
        f"📦 {_size(v.file_size)}\n"
        f"🎞️ {v.mime_type or '—'}"
    )


async def animation_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    a = update.message.animation
    await update.message.reply_text(
        f"🎞️ GIF / animation\n"
        f"📐 {a.width} × {a.height} px\n"
        f"⏱ {_dur(a.duration)}\n"
        f"📦 {_size(a.file_size)}"
    )


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = update.message.document
    name = d.file_name or "unnamed file"
    if (d.mime_type or "").startswith("image/"):
        # An image sent as a file — analyse it like a photo, not
        # file details. (Pdf/Scanner sessions own documents, not
        # this handler, so no is_collecting check is needed here.)
        if (update.message.caption or "").startswith("/"):
            return
        try:
            tg_file = await d.get_file()
            data = bytes(await tg_file.download_as_bytearray())
        except Exception as e:
            await update.message.reply_text(
                f"❌ Couldn't download that file: {e}")
            return
        await _analyze_image_bytes(
            update, data, name, update.message.caption or "")
        return
    extra = ""
    if (d.mime_type or "").lower() == "application/pdf":
        extra = "\n\n📄 That's a PDF — PDF text extraction / creation needs a PDF library next."
    await update.message.reply_text(
        f"📁 File: {name}\n"
        f"📦 {_size(d.file_size)}\n"
        f"🏷️ {d.mime_type or '—'}"
        f"{extra}"
    )


async def audio_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    a = update.message.audio
    title = f"{a.performer} - {a.title}" if a.performer or a.title else (a.file_name or "Audio")
    await update.message.reply_text(
        f"🎵 Audio: {title}\n"
        f"⏱ {_dur(a.duration)}\n"
        f"📦 {_size(a.file_size)}\n"
        f"🎞️ {a.mime_type or '—'}"
    )


async def sticker_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = update.message.sticker
    await update.message.reply_text(
        f"😀 Sticker\n"
        f"Emoji: {s.emoji or '—'}\n"
        f"Set: {s.set_name or '—'}\n"
        f"📐 {s.width} × {s.height} px\n"
        f"📦 {_size(s.file_size)}\n\n"
        f"To save it to your pack, reply to it with /kang"
    )


def register(app):
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_handler(MessageHandler(filters.VIDEO, video_handler))
    app.add_handler(MessageHandler(filters.ANIMATION, animation_handler))
    app.add_handler(MessageHandler(filters.Document.ALL, document_handler))
    app.add_handler(MessageHandler(filters.AUDIO, audio_handler))
    app.add_handler(MessageHandler(filters.Sticker.ALL, sticker_handler))
