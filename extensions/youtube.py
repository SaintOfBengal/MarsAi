"""
Youtube — tags and thumbnails for YouTube videos.

/ytag <url> — Extract and display all tags from a video.
/yth <url> — Download the highest quality thumbnail as a PNG.
Both accept watch, youtu.be, embed, shorts, and live URLs, or a
bare 11-char video ID, and work as a reply to a message
containing a URL. Uses yt-dlp (info only, no download) + Pillow
for the PNG conversion. No cookies, no logins.
"""
import asyncio
import html
import io
import re

from telegram.ext import CommandHandler, ContextTypes

from .common import (
    URL_RE,
    clean_error,
    get_info,
    pil_missing_error,
    PIL_MISSING_MSG,
)

YT_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?"
    r"(?:youtube\.com/(?:watch\?(?:[^#\s]*&)?v=|embed/|shorts/|live/|v/)"
    r"|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})"
)
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _extract_yt_url(text):
    """First YouTube URL in `text` (any supported form), or a bare
    video ID, normalised to a watch URL. Returns None if there is
    no YouTube link."""
    if not text:
        return None
    m = YT_URL_RE.search(text)
    if m:
        return f"https://www.youtube.com/watch?v={m.group(1)}"
    # a bare video ID
    token = text.strip().split()[0] if text.strip() else ""
    if VIDEO_ID_RE.match(token):
        return f"https://www.youtube.com/watch?v={token}"
    # any other URL that merely mentions youtube — let yt-dlp judge
    for url in URL_RE.findall(text):
        if "youtube.com" in url or "youtu.be" in url:
            return url
    return None


def _url_from_update(update, context):
    if context.args:
        url = _extract_yt_url(" ".join(context.args))
        if url:
            return url
    msg = update.message
    if msg and msg.reply_to_message:
        src = msg.reply_to_message
        url = _extract_yt_url(src.text or src.caption or "")
        if url:
            return url
    return None


def _best_thumbnail(info):
    """(url, width, height) of the largest thumbnail, or (None, 0, 0)."""
    cands = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    best = None
    best_key = (-1, -1)
    for t in cands:
        key = (t.get("width") or 0, t.get("height") or 0)
        if key >= best_key:  # >= keeps the last (highest-res) on ties
            best_key = key
            best = t
    if best is not None:
        return best["url"], best_key[0], best_key[1]
    thumb = info.get("thumbnail")
    return (thumb, 0, 0) if thumb else (None, 0, 0)


def _download_png(url):
    """Download an image URL and return (png_bytes, width, height)."""
    import requests
    r = requests.get(
        url, timeout=30,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/120.0.0.0 Safari/537.36"})
    r.raise_for_status()
    from PIL import Image
    img = Image.open(io.BytesIO(r.content))
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    w, h = img.size
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf, w, h


async def _fetch_info(url):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, get_info, url)


async def ytag_cmd(update, context):
    url = _url_from_update(update, context)
    if not url:
        await update.message.reply_text(
            "Usage: /ytag <YouTube link>\n"
            "Example: /ytag https://youtu.be/dQw4w9WgXcQ\n"
            "Or reply to a message containing a link with /ytag.")
        return
    msg = await update.message.reply_text("⏳ Fetching tags...")
    try:
        info = await _fetch_info(url)
    except Exception as e:
        await msg.edit_text(f"❌ Error: {clean_error(e)}")
        return
    tags = [t for t in (info.get("tags") or []) if t and t.strip()]
    title = (info.get("title") or "video").strip()
    if not tags:
        await msg.edit_text(f"🏷️ <b>{html.escape(title[:120])}</b>\n\n"
                            f"This video has no tags.",
                            parse_mode="HTML")
        return
    body = "\n".join(tags)
    text = (f"🏷️ <b>Tags</b> — {html.escape(title[:120])}\n"
            f"{len(tags)} tag{'s' if len(tags) != 1 else ''}:\n\n"
            f"<pre>{html.escape(body)}</pre>")
    if len(text) > 4000:
        text = text[:4000] + "\n…</pre>"
    await msg.edit_text(text, parse_mode="HTML")


async def yth_cmd(update, context):
    url = _url_from_update(update, context)
    if not url:
        await update.message.reply_text(
            "Usage: /yth <YouTube link>\n"
            "Example: /yth https://youtu.be/dQw4w9WgXcQ\n"
            "Or reply to a message containing a link with /yth.")
        return
    msg = await update.message.reply_text("⏳ Fetching thumbnail...")
    try:
        info = await _fetch_info(url)
    except Exception as e:
        await msg.edit_text(f"❌ Error: {clean_error(e)}")
        return
    thumb_url, w, h = _best_thumbnail(info)
    if not thumb_url:
        await msg.edit_text("❌ Thumbnail not found for this video.")
        return
    title = (info.get("title") or "").strip()
    try:
        loop = asyncio.get_running_loop()
        png, pw, ph = await loop.run_in_executor(None, _download_png,
                                                 thumb_url)
    except Exception as e:
        if pil_missing_error(e):
            await msg.edit_text(PIL_MISSING_MSG)
            return
        await msg.edit_text(f"❌ Error: {clean_error(e)}")
        return
    png.name = "thumbnail.png"
    res = f"{pw}×{ph}" if pw and ph else (f"{w}×{h}" if w and h else "")
    caption = (title[:900] + (f"\n{res} · PNG" if res else "\nPNG")) if title else res
    await msg.delete()
    await update.message.reply_photo(photo=png, caption=caption[:1000])


def register(app):
    app.add_handler(CommandHandler("ytag", ytag_cmd))
    app.add_handler(CommandHandler("yth", yth_cmd))
