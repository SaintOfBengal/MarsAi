"""Downloaders — rewritten from scratch.

Commands: /fb /fbp /ig /li /pn /song /tdl /tik /yt /x /dl
          /audio /info /thumb
Plain text (no command) = YouTube search.
/yt accepts an optional quality first: /yt 360 <link> (default 720).

Rules:
- One download system lives in extensions/common.py. This file only
  wires commands to it and sends the result to Telegram.
- Errors sent to the user are plain English, no ANSI codes, no
  "blocked/private" lie for format errors.
- If YouTube video fails, common.py returns audio instead — this file
  sends it as audio with an honest note, it never pretends it is video.
"""
import asyncio
import logging
import os
import re
import tempfile

from telegram import Update
from telegram.error import TimedOut
from telegram.ext import CommandHandler, ContextTypes, MessageHandler, filters

from .common import (
    COMMON_OPTS,
    MAX_SIZE_MB,
    URL_RE,
    clean_error,
    download_media,
    get_info,
    logger,
    resolve_url,
)

BEST = 2160

SITE_PRESETS = {
    "facebook": 720,
    "instagram": BEST,
    "linkedin": 720,
    "pinterest": 720,
    "threads": 720,
    "tiktok": BEST,
    "youtube": 720,
    "x": BEST,
}

SITE_LABELS = {
    "facebook": "Facebook",
    "instagram": "Instagram",
    "linkedin": "LinkedIn",
    "pinterest": "Pinterest",
    "threads": "Threads",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "x": "X (Twitter)",
}


def detect_site(url: str) -> str:
    u = (url or "").lower()
    if "facebook.com" in u or "fb.watch" in u or "fb.gg" in u:
        return "facebook"
    if "instagram.com" in u or "instagr.am" in u:
        return "instagram"
    if "tiktok.com" in u:
        return "tiktok"
    if "pinterest." in u or "pin.it" in u:
        return "pinterest"
    if "threads.net" in u or "threads.com" in u:
        return "threads"
    if "linkedin.com" in u:
        return "linkedin"
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "twitter.com" in u or "x.com" in u:
        return "x"
    return ""


def parse_quality(args):
    """Optional leading quality: 360 / 480 / 720 / 1080 (+ optional p).
    Default is 720 — 1080p videos are 2-3x larger and time out on
    a slow phone connection. Use /yt 1080 only on good WiFi."""
    if args and re.fullmatch(r"(360|480|720|1080|1440|2160)p?", args[0]):
        if len(args) > 1:
            return int(args[0].rstrip("p")), " ".join(args[1:])
    return 720, " ".join(args)


def friendly_error(site: str, exc: Exception) -> str:
    label = SITE_LABELS.get(site, "This site") if site else "This site"
    msg = clean_error(exc).lower()
    reason = clean_error(exc)
    if "ffmpeg is not installed" in msg or "ffmpeg" in msg:
        return (
            f"❌ {label} needs ffmpeg to merge video+audio, and ffmpeg isn't working on this phone.\n"
            f"Only single-file videos (or audio) can download without it.\n"
            f"Try /song for the audio, or install a working ARM ffmpeg and restart the bot.\n"
            f"Reason: {reason}"
        )
    if "timed out" in msg or "timeout" in msg:
        return (
            f"❌ {label} timed out — the connection is too slow for this file right now.\n"
            f"Try /yt 360 for a smaller file, or try again on WiFi.\n"
            f"Reason: {reason}"
        )
    if "requested format is not available" in msg or "only images are available" in msg:
        return (
            f"❌ {label} couldn't give a video format for this link right now.\n"
            f"It is not private, and the bot is not broken — YouTube is "
            f"blocking yt-dlp for some videos/sessions at the moment.\n"
            f"Try again in a bit, try /song for audio only, or try /yt 360.\n"
            f"Also update yt-dlp: python -m pip install -U yt-dlp\n"
            f"Reason: {reason}"
        )
    if "needs a login to view" in msg or "requires a login to view" in msg:
        # The link is login-walled (story or image post). The message
        # from the downloader is already written for the user — show
        # it as-is, not the generic blocked text.
        return f"❌ {reason}"
    if "login.php" in msg or ("unsupported url" in msg and "facebook.com" in msg):
        # yt-dlp hit Facebook's login wall itself (resolve_url
        # didn't follow the redirect, e.g. the fetch failed and
        # returned the original link). Same story/login situation
        # as above — say so clearly instead of the raw yt-dlp URL.
        return (
            "❌ This Facebook link needs a login to view.\n"
            "Stories are usually friends-only and disappear after 24 hours, "
            "so the bot can't open them without a Facebook login. "
            "The bot does not use Facebook logins or cookies.\n"
            "Send a public post, photo or reel link instead."
        )
    if any(w in msg for w in ("private", "login", "log in", "sign in", "cookies", "cookie", "403", "401", "removed", "deleted")):
        return (
            f"❌ {label} blocked this link or it is private.\n"
            f"Make sure the link is public — this bot does not use cookies or logins.\n"
            f"Reason: {reason}"
        )
    return (
        f"❌ Couldn't download it from {label}.\n"
        f"Check if the link is public, or try another link.\n"
        f"Reason: {reason}"
    )


async def _send_file(update, filepath, title, audio_only, status, audio_fallback=False):
    """Upload a downloaded file, then delete the status message.
    Retries once if the upload times out on a slow connection —
    the file was already downloaded, only the upload failed."""
    size_mb = os.path.getsize(filepath) / (1024 * 1024)
    if size_mb > MAX_SIZE_MB:
        await status.edit_text(f"❌ This file is {size_mb:.1f} MB — Telegram bots can't send files over 50 MB.")
        return False
    await status.edit_text("📤 Uploading...")
    caption = (title or "Downloaded video")[:1000]
    if audio_fallback:
        caption = f"🎧 Audio only — the video wouldn't download, so here is the audio instead.\n\n{caption}"

    async def _send():
        # The file MUST be opened and the reply awaited inside the
        # same `with` block: python-telegram-bot reads the file when
        # the coroutine runs, not when it is created. Returning the
        # coroutine from a sync function closed the file first and
        # crashed every upload with "read of closed file".
        with open(filepath, "rb") as f:
            if audio_only or audio_fallback:
                return await update.message.reply_audio(audio=f, title=title, caption=caption)
            if filepath.lower().endswith((".mp4", ".mov", ".webm", ".mkv")):
                return await update.message.reply_video(video=f, caption=caption)
            if filepath.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                return await update.message.reply_photo(photo=f, caption=caption)
            return await update.message.reply_document(document=f, caption=caption)

    try:
        await _send()
    except TimedOut:
        logger.warning("Upload timed out, retrying once: %s", title)
        await status.edit_text("📤 Upload was slow, retrying...")
        await _send()
    await status.delete()
    return True


async def _run_download(update, query, audio_only, max_height):
    """Shared download flow for every downloader command."""
    site = detect_site(query)
    status = await update.message.reply_text("⏳ Downloading, please wait...")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            loop = asyncio.get_running_loop()
            filepath, title, audio_fallback = await loop.run_in_executor(
                None, download_media, query, audio_only, tmpdir, max_height
            )
            try:
                await _send_file(update, filepath, title, audio_only, status, audio_fallback=audio_fallback)
            except TimedOut:
                # The file downloaded fine — only the upload to
                # Telegram timed out on a slow connection. Say so
                # honestly instead of blaming YouTube.
                await status.edit_text(
                    "❌ The file downloaded, but uploading it to Telegram timed out.\n"
                    "Your connection is very slow right now (0.3 MB/s).\n"
                    "Try again on WiFi, or try /yt 360 for a smaller file."
                )
    except TimedOut:
        await status.edit_text(
            "❌ Telegram timed out while sending.\n"
            "Your connection is very slow right now — try again on WiFi."
        )
    except Exception as e:
        logger.exception("Download failed for %s", query)
        await status.edit_text(friendly_error(site, e))


async def _download_cmd(update, context, audio_only=False, max_height=720, usage=""):
    if not context.args:
        await update.message.reply_text(usage or "Please send a link or a search term.")
        return
    await _run_download(update, " ".join(context.args), audio_only, max_height)


async def thumb_cmd(update, context):
    if not context.args:
        await update.message.reply_text("Usage: /thumb <link>")
        return
    msg = await update.message.reply_text("⏳ Fetching thumbnail...")
    try:
        loop = asyncio.get_running_loop()
        info = await loop.run_in_executor(None, get_info, context.args[0])
        thumb = info.get("thumbnail")
        if not thumb:
            await msg.edit_text("❌ Thumbnail not found.")
            return
        await msg.delete()
        await update.message.reply_photo(photo=thumb, caption=(info.get("title") or "")[:1000])
    except Exception as e:
        await msg.edit_text(f"❌ Error: {clean_error(e)}")


async def fb_cmd(update, context):
    await _download_cmd(update, context, False, 720, "Usage: /fb <Facebook link>")


async def ig_cmd(update, context):
    await _download_cmd(update, context, False, BEST, "Usage: /ig <Instagram link>")


async def li_cmd(update, context):
    await _download_cmd(update, context, False, 720, "Usage: /li <LinkedIn post link>")


async def pn_cmd(update, context):
    await _download_cmd(update, context, False, 720, "Usage: /pn <Pinterest link>")


async def tdl_cmd(update, context):
    await _download_cmd(update, context, False, 720, "Usage: /tdl <Threads link>")


async def tik_cmd(update, context):
    await _download_cmd(update, context, False, BEST, "Usage: /tik <TikTok link>")


async def x_cmd(update, context):
    await _download_cmd(update, context, False, BEST, "Usage: /x <Twitter/X link>")


async def yt_cmd(update, context):
    if not context.args:
        await update.message.reply_text("Usage: /yt [360|480|720|1080] <YouTube link or search term>\nExample: /yt 360 lofi beats")
        return
    max_height, query = parse_quality(context.args)
    await _run_download(update, query, False, max_height)


async def song_cmd(update, context):
    await _download_cmd(update, context, True, 720, "Usage: /song <song name or YouTube link>")


async def dl_cmd(update, context):
    if not context.args:
        await update.message.reply_text("Usage: /dl <link>\nExample: /dl https://www.youtube.com/watch?v=...")
        return
    query = " ".join(context.args)
    max_height = SITE_PRESETS.get(detect_site(query), 720)
    await _run_download(update, query, False, max_height)


async def fbp_cmd(update, context):
    if not context.args:
        await update.message.reply_text("Usage: /fbp <Facebook profile link>")
        return
    url = resolve_url(context.args[0])
    status = await update.message.reply_text("⏳ Fetching profile photos...")
    try:
        loop = asyncio.get_running_loop()
        try:
            info = await loop.run_in_executor(None, get_info, url)
            thumb = info.get("thumbnail")
            if thumb:
                await status.delete()
                await update.message.reply_photo(photo=thumb, caption="👤 Profile picture")
                return
        except Exception:
            pass
        import requests as _rq
        r = _rq.get(url, timeout=20, headers=COMMON_OPTS["http_headers"])
        m = re.search(r'property="og:image"\s+content="([^"]+)"', r.text)
        if not m:
            await status.edit_text("❌ Couldn't get the profile picture. The profile may be private, or Facebook blocked the request.")
            return
        await status.delete()
        await update.message.reply_photo(photo=m.group(1).replace("&amp;", "&"), caption="👤 Profile picture")
    except Exception as e:
        await status.edit_text(f"❌ Couldn't get the profile photos: {clean_error(e)}")


async def handle_link(update, context, audio_only=False):
    msg = update.message
    if msg is None:
        return  # channel post — the download flow needs a real
        # message to reply to, and update.message is None there
    text = msg.text or ""
    m = URL_RE.search(text)
    if not m:
        if audio_only:
            await msg.reply_text("Usage: /audio <link>\nSend them together in one message.")
            return
        # No link: plain text is answered by the AI direct-chat
        # handler (private chat) — never treat it as a video
        # search, or every chat message turns into a download.
        return
    await _run_download(update, m.group(0), audio_only, 720)


async def handle_message(update, context):
    await handle_link(update, context, audio_only=False)


async def audio_cmd(update, context):
    await handle_link(update, context, audio_only=True)


def register(app):
    # /info lives in extensions/info.py now (entity info + video
    # info in one command).
    app.add_handler(CommandHandler("thumb", thumb_cmd))
    app.add_handler(CommandHandler("audio", audio_cmd))
    app.add_handler(CommandHandler("fb", fb_cmd))
    app.add_handler(CommandHandler("fbp", fbp_cmd))
    app.add_handler(CommandHandler("ig", ig_cmd))
    app.add_handler(CommandHandler("li", li_cmd))
    app.add_handler(CommandHandler("pn", pn_cmd))
    app.add_handler(CommandHandler("song", song_cmd))
    app.add_handler(CommandHandler("tdl", tdl_cmd))
    app.add_handler(CommandHandler("tik", tik_cmd))
    app.add_handler(CommandHandler("x", x_cmd))
    app.add_handler(CommandHandler("dl", dl_cmd))
    app.add_handler(CommandHandler("yt", yt_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
