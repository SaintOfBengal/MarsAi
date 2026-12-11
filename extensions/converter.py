"""Converter category: /con — convert media between formats.

Reply to any media with /con and the bot converts it automatically:
- Photo / sticker / image file -> PNG, JPG or WEBP (Pillow)
- Audio / voice -> MP3, WAV, OGG, M4A, FLAC (ffmpeg)
- Video / animation -> MP4, WEBM, MOV, MKV, GIF (ffmpeg)

Usage:
- /con              — reply to media, auto-picks the target format
- /con mp3          — reply to audio, convert to MP3
- /con png          — reply to a photo, convert to PNG
- /con My Song      — convert, and name the file "My Song"
- /con mp3 My Song  — convert to MP3, named "My Song"

Defaults: photo/sticker -> PNG, audio/voice -> MP3, video -> MP4.
You can also send media with /con as the caption instead of
replying.

Honest limits (phone bot):
- Image conversion uses Pillow first (comes with qrcode[pil] in
  requirements.txt). If Pillow is missing, ffmpeg is tried as a
  fallback for images too. If neither is available, /con tells
  you the exact install command (.venv/bin/pip install pillow).
- Audio/video conversion needs a working ffmpeg. The bot looks
  for it on PATH, in the project folder, and in Termux — see
  extensions/common.py get_ffmpeg_path(). On this phone, Termux
  has ffmpeg but VSCodroid cannot see Termux's private folder
  (Android sandboxing), so audio/video conversion only works if
  ffmpeg is visible to the bot, or on a host like Railway where
  ffmpeg is installed. Image conversion always works.
- Telegram only lets bots download files up to 20 MB, and bots
  can only send files up to 50 MB.
"""
import asyncio
import os
import re
import shutil
import subprocess
import tempfile

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions import jiosaavn
from extensions.common import MAX_SIZE_MB, URL_RE, download_media, get_ffmpeg_path

IMAGE_FORMATS = {"png", "jpg", "jpeg", "webp"}
AUDIO_FORMATS = {"mp3", "wav", "ogg", "m4a", "flac"}
VIDEO_FORMATS = {"mp4", "webm", "mov", "mkv", "gif"}
ALL_FORMATS = IMAGE_FORMATS | AUDIO_FORMATS | VIDEO_FORMATS
# Telegram only lets bots download files up to 20 MB.
DOWNLOAD_LIMIT_MB = 20

DEFAULT_TARGET = {"image": "png", "audio": "mp3", "video": "mp4"}

# ffmpeg args per output format (after: ffmpeg -y -i <in> <args> <out>)
FFMPEG_ARGS = {
    "mp3": ["-vn", "-c:a", "libmp3lame", "-q:a", "4"],
    "wav": ["-vn", "-c:a", "pcm_s16le"],
    "ogg": ["-vn", "-c:a", "libopus"],
    "m4a": ["-vn", "-c:a", "aac"],
    "flac": ["-vn", "-c:a", "flac"],
    "mp4": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
    "webm": ["-c:v", "libvpx-vp9", "-c:a", "libopus"],
    "mov": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
    "mkv": ["-c:v", "libx264", "-c:a", "aac"],
    "gif": ["-vf", "fps=12,scale=480:-1:flags=lanczos", "-an"],
}


def _safe_name(name: str) -> str:
    """Keep a user-supplied filename safe for Telegram/filesystem."""
    name = re.sub(r"[^\w\s.-]", "", name).strip()
    name = re.sub(r"\s+", " ", name)
    return name[:60] or "converted"


def _find_media(update: Update):
    """The replied-to message's media, or the command message's own
    media (photo sent with /con as caption). Returns
    (kind, telegram_file_obj, source_ext, base_name) or None."""
    msg = None
    if update.message and update.message.reply_to_message:
        msg = update.message.reply_to_message
    elif update.message:
        msg = update.message
    if msg is None:
        return None

    def _doc_info(doc):
        mime = (doc.mime_type or "").lower()
        ext = ""
        if doc.file_name and "." in doc.file_name:
            ext = doc.file_name.rsplit(".", 1)[-1].lower()
        if mime.startswith("image/"):
            return "image", ext or "jpg"
        if mime.startswith("audio/"):
            return "audio", ext or "mp3"
        if mime.startswith("video/"):
            return "video", ext or "mp4"
        return None, None

    if msg.photo:
        photo = msg.photo[-1]
        return "image", photo, "jpg", "photo"
    if msg.sticker:
        s = msg.sticker
        if getattr(s, "is_animated", False) or getattr(s, "is_video", False):
            return "video", s, "webm", "sticker"
        return "image", s, "webp", "sticker"
    if msg.video:
        ext = "mp4"
        if msg.video.mime_type and "/" in msg.video.mime_type:
            ext = msg.video.mime_type.rsplit("/", 1)[-1].lower()
        return "video", msg.video, ext, msg.video.file_name or "video"
    if msg.animation:
        return "video", msg.animation, "mp4", "animation"
    if msg.audio:
        ext = "mp3"
        if msg.audio.file_name and "." in msg.audio.file_name:
            ext = msg.audio.file_name.rsplit(".", 1)[-1].lower()
        return "audio", msg.audio, ext, msg.audio.file_name or "audio"
    if msg.voice:
        return "audio", msg.voice, "ogg", "voice"
    if msg.document:
        kind, ext = _doc_info(msg.document)
        if kind:
            base = msg.document.file_name or "file"
            return kind, msg.document, ext, base
    return None


def _parse_args(args):
    """Split /con args into (target_format_or_None, custom_name_or_None)."""
    target = None
    name_parts = []
    for a in args:
        low = a.lower()
        if target is None and low in ALL_FORMATS:
            target = "jpg" if low == "jpeg" else low
        else:
            name_parts.append(a)
    name = _safe_name(" ".join(name_parts)) if name_parts else None
    return target, name


def _convert_image(src: str, dst: str, target: str):
    """Convert an image. Pillow first; if it is missing, ffmpeg
    can convert images too. Raises RuntimeError with a plain
    message when neither is available."""
    try:
        from PIL import Image
    except ImportError:
        if get_ffmpeg_path():
            _convert_ffmpeg(src, dst, target)
            return
        raise RuntimeError(
            "Pillow is not installed, so I can't convert images.\n\n"
            "In VSCodroid, run this in the Pyroid folder:\n"
            ".venv/bin/pip install pillow\n\n"
            "Then restart the bot."
        )
    try:
        with Image.open(src) as img:
            if target in ("jpg", "jpeg"):
                img = img.convert("RGB")
                img.save(dst, "JPEG", quality=92)
            elif target == "png":
                img.save(dst, "PNG")
            elif target == "webp":
                img.save(dst, "WEBP", quality=90)
            else:
                raise RuntimeError(f"Image conversion to {target} is not supported.")
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"Image conversion failed: {e}") from e


def _convert_ffmpeg(src: str, dst: str, target: str):
    """Convert audio/video with ffmpeg. Raises RuntimeError with a
    plain message when ffmpeg is missing or the conversion fails."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not available to this bot, so I can't convert "
            "audio or video right now.\n\n"
            "Termux has ffmpeg, but VSCodroid can't see Termux's folder "
            "(Android sandboxing). Put a working ARM64 ffmpeg file in "
            "the bot folder, or run the bot on a host with ffmpeg "
            "(like Railway). Image conversion still works."
        )
    cmd = [ffmpeg, "-y", "-i", src, *FFMPEG_ARGS.get(target, []), dst]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Conversion timed out (over 5 minutes).") from e
    if r.returncode != 0 or not os.path.exists(dst):
        err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        detail = err[-1][:200] if err else "unknown error"
        raise RuntimeError(f"ffmpeg failed: {detail}")


def _convert(src: str, target: str, kind: str) -> str:
    """Convert src to target format. Returns the output path."""
    dst = os.path.splitext(src)[0] + f".{target}"
    if kind == "image":
        _convert_image(src, dst, target)
    else:
        _convert_ffmpeg(src, dst, target)
    if not os.path.exists(dst) or os.path.getsize(dst) == 0:
        raise RuntimeError("Conversion finished but produced no file.")
    if os.path.getsize(dst) > MAX_SIZE_MB * 1024 * 1024:
        raise RuntimeError(
            f"Converted file is over {MAX_SIZE_MB} MB — too big for Telegram bots to send.")
    return dst


async def con_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    found = _find_media(update)
    if not found:
        await update.message.reply_text(
            "Usage: reply to any media with /con\n"
            "Example: reply to a photo, then send /con png\n\n"
            "• Photo / sticker → PNG, JPG or WEBP\n"
            "• Audio / voice → MP3, WAV, OGG, M4A, FLAC\n"
            "• Video / animation → MP4, WEBM, MOV, MKV, GIF\n\n"
            "Add a format: /con mp3\n"
            "Add a name: /con My Song\n"
            "Both: /con mp3 My Song"
        )
        return
    kind, tg_file, src_ext, base_name = found
    target, custom_name = _parse_args(context.args or [])
    if target is None:
        target = DEFAULT_TARGET[kind]
    # The target must match the media kind (no video->mp3 confusion).
    if kind == "image" and target not in IMAGE_FORMATS:
        await update.message.reply_text(
            f"❌ That's an image — convert it to PNG, JPG or WEBP.\nExample: /con png")
        return
    if kind == "audio" and target not in AUDIO_FORMATS:
        await update.message.reply_text(
            f"❌ That's audio — convert it to MP3, WAV, OGG, M4A or FLAC.\nExample: /con mp3")
        return
    if kind == "video" and target not in VIDEO_FORMATS:
        await update.message.reply_text(
            f"❌ That's a video — convert it to MP4, WEBM, MOV, MKV or GIF.\nExample: /con mp4")
        return
    if src_ext == target:
        await update.message.reply_text(f"It's already {target.upper()} 🙂")
        return
    file_size = getattr(tg_file, "file_size", None)
    if file_size and file_size > DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await update.message.reply_text(
            f"❌ That file is over {DOWNLOAD_LIMIT_MB} MB — Telegram only "
            "lets bots download files up to 20 MB.")
        return
    stem = custom_name or os.path.splitext(os.path.basename(str(base_name)))[0]
    stem = _safe_name(stem)
    status = await update.message.reply_text(
        f"🔄 Converting to {target.upper()}...")
    workdir = tempfile.mkdtemp(prefix="con_")
    try:
        src_path = os.path.join(workdir, f"source.{src_ext}")
        tg = await tg_file.get_file()
        await tg.download_to_drive(src_path)
        out_path = await asyncio.to_thread(
            _convert, src_path, target, kind)
        out_name = f"{stem}.{target}"
        with open(out_path, "rb") as f:
            await update.message.reply_document(
                document=f, filename=out_name,
                caption=f"🔄 Converted to {target.upper()}")
        await status.delete()
    except Exception as e:
        await status.edit_text(f"❌ {e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _extract_mp3(src: str, dst: str):
    """Extract audio from a video/audio file to MP3. Uses 64 kbps
    mono — clear for speech (lectures, meetings) and keeps long
    recordings under Telegram's 50 MB send limit (~1.7 hours).
    Raises RuntimeError with a plain message on failure."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not available to this bot, so I can't extract "
            "audio right now.\n\n"
            "Termux has ffmpeg, but VSCodroid can't see Termux's folder "
            "(Android sandboxing). Put a working ARM64 ffmpeg file in "
            "the bot folder, or run the bot on a host with ffmpeg "
            "(like Railway)."
        )
    cmd = [ffmpeg, "-y", "-i", src, "-vn", "-c:a", "libmp3lame",
           "-b:a", "64k", "-ac", "1", dst]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Audio extraction timed out (over 5 minutes).") from e
    if r.returncode != 0 or not os.path.exists(dst):
        err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        detail = err[-1][:200] if err else "unknown error"
        raise RuntimeError(f"ffmpeg failed: {detail}")
    if os.path.getsize(dst) == 0:
        raise RuntimeError("Extraction finished but produced no file.")
    if os.path.getsize(dst) > MAX_SIZE_MB * 1024 * 1024:
        raise RuntimeError(
            f"The MP3 is over {MAX_SIZE_MB} MB — too big for Telegram bots "
            "to send. Try a shorter clip.")


async def mp3_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Video/audio -> MP3. Reply to a video (or audio/voice) with
    /mp3, or send a video with /mp3 as its caption. Optional name:
    /mp3 My Lecture. For a video URL, use /audio instead."""
    found = _find_media(update)
    if not found:
        await update.message.reply_text(
            "🎵 Video → MP3\n\n"
            "Reply to a video (or audio/voice) with /mp3 and I'll send "
            "back the audio as an MP3.\n\n"
            "• Lecture, meeting recording or clip — perfect for speech.\n"
            "• Add a name: /mp3 My Lecture\n"
            "• Send a video with /mp3 as its caption — same thing.\n"
            "• For a video link (YouTube etc.), use /audio instead.\n\n"
            "Limits: the video must be under 20 MB (Telegram's bot "
            "download limit) and the MP3 under 50 MB."
        )
        return
    kind, tg_file, src_ext, base_name = found
    if kind == "image":
        await update.message.reply_text(
            "❌ That's an image — /mp3 needs a video or audio file.\n"
            "Reply to a video and send /mp3.")
        return
    if kind == "audio" and src_ext == "mp3":
        await update.message.reply_text("It's already MP3 🙂")
        return
    file_size = getattr(tg_file, "file_size", None)
    if file_size and file_size > DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await update.message.reply_text(
            f"❌ That file is over {DOWNLOAD_LIMIT_MB} MB — Telegram only "
            "lets bots download files up to 20 MB.")
        return
    custom_name = _safe_name(" ".join(context.args or [])) if context.args else None
    stem = custom_name or os.path.splitext(os.path.basename(str(base_name)))[0]
    stem = _safe_name(stem)
    status = await update.message.reply_text("🎵 Extracting audio...")
    workdir = tempfile.mkdtemp(prefix="mp3_")
    try:
        src_path = os.path.join(workdir, f"source.{src_ext}")
        tg = await tg_file.get_file()
        await tg.download_to_drive(src_path)
        out_path = os.path.join(workdir, "audio.mp3")
        await asyncio.to_thread(_extract_mp3, src_path, out_path)
        out_name = f"{stem}.mp3"
        with open(out_path, "rb") as f:
            await update.message.reply_audio(
                audio=f, filename=out_name, title=stem,
                caption=f"🎵 {stem}.mp3")
        await status.delete()
    except Exception as e:
        await status.edit_text(f"❌ {e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _extract_flac(src: str, dst: str):
    """Extract audio from a video/audio file to FLAC (lossless).
    No bitrate — FLAC keeps every bit of the source. That also
    means big files: ~7 MB per minute, so a long recording can
    hit Telegram's 50 MB send limit. Raises RuntimeError with a
    plain message on failure."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not available to this bot, so I can't extract "
            "audio right now.\n\n"
            "Termux has ffmpeg, but VSCodroid can't see Termux's folder "
            "(Android sandboxing). Put a working ARM64 ffmpeg file in "
            "the bot folder, or run the bot on a host with ffmpeg "
            "(like Railway)."
        )
    cmd = [ffmpeg, "-y", "-i", src, "-vn", "-c:a", "flac", dst]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Audio extraction timed out (over 5 minutes).") from e
    if r.returncode != 0 or not os.path.exists(dst):
        err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        detail = err[-1][:200] if err else "unknown error"
        raise RuntimeError(f"ffmpeg failed: {detail}")
    if os.path.getsize(dst) == 0:
        raise RuntimeError("Extraction finished but produced no file.")
    if os.path.getsize(dst) > MAX_SIZE_MB * 1024 * 1024:
        raise RuntimeError(
            f"The FLAC is over {MAX_SIZE_MB} MB — too big for Telegram bots "
            "to send. FLAC is ~7 MB per minute, so try a shorter clip, "
            "or use /mp3 instead (much smaller).")


def _extract_mp3_hq(src: str, dst: str):
    """Extract/convert audio to a 192 kbps stereo MP3 (music
    quality). Used as the /flac fallback when the FLAC is too
    big for Telegram to send — same audio, much smaller file.
    Raises RuntimeError with a plain message on failure."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not available to this bot, so I can't convert "
            "audio right now.")
    cmd = [ffmpeg, "-y", "-i", src, "-vn", "-c:a", "libmp3lame",
           "-b:a", "192k", dst]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Audio conversion timed out (over 5 minutes).") from e
    if r.returncode != 0 or not os.path.exists(dst):
        err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        detail = err[-1][:200] if err else "unknown error"
        raise RuntimeError(f"ffmpeg failed: {detail}")
    if os.path.getsize(dst) == 0:
        raise RuntimeError("Conversion finished but produced no file.")
    if os.path.getsize(dst) > MAX_SIZE_MB * 1024 * 1024:
        raise RuntimeError(
            f"Even the MP3 is over {MAX_SIZE_MB} MB — that audio is "
            "far too long for Telegram bots to send.")


async def _flac_from_link(update: Update, query: str):
    """Download audio from a link/search term as FLAC and send it.
    If the FLAC is over Telegram's 50 MB send limit, convert it
    to a 192k MP3 and send that instead — the user still gets
    their audio, with a clear note about why it's MP3."""
    status = await update.message.reply_text("🎧 Downloading audio as FLAC...")
    workdir = tempfile.mkdtemp(prefix="flac_")
    try:
        filepath, title, _fb = await asyncio.to_thread(
            download_media, query, True, workdir, 720, "flac")
        size_mb = os.path.getsize(filepath) / (1024 * 1024)
        stem = os.path.splitext(os.path.basename(filepath))[0][:60]
        if size_mb > MAX_SIZE_MB:
            mp3_path = os.path.join(workdir, "audio.mp3")
            await asyncio.to_thread(_extract_mp3_hq, filepath, mp3_path)
            with open(mp3_path, "rb") as f:
                await update.message.reply_audio(
                    audio=f, filename=f"{stem}.mp3", title=stem,
                    caption=f"🎧 {stem}.mp3\n\n"
                            f"⚠️ The FLAC was {size_mb:.1f} MB — too big for "
                            "Telegram bots to send (50 MB limit), so here's "
                            "the MP3 instead. Same audio, much smaller.")
            await status.delete()
            return
        with open(filepath, "rb") as f:
            await update.message.reply_audio(
                audio=f, filename=f"{stem}.flac", title=stem,
                caption=f"🎧 {stem}.flac")
        await status.delete()
    except Exception as e:
        await status.edit_text(f"❌ {e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def _flac_from_jiosaavn(update: Update, query: str) -> bool:
    """Try JioSaavn first for a song search: best quality (320 kbps
    when available, else 160 kbps), downloaded and converted to
    FLAC. Returns True if the song was sent, False if JioSaavn had
    no match or failed (caller falls back to YouTube)."""
    status = await update.message.reply_text(
        "🎧 Searching for the best quality...")
    workdir = tempfile.mkdtemp(prefix="flacjs_")
    try:
        found = await asyncio.to_thread(jiosaavn.best_song, query)
        if not found:
            await status.delete()
            return False
        title, artist, url, quality = found
        src_path = os.path.join(workdir, "song.m4a")
        await asyncio.to_thread(jiosaavn.download_file, url, src_path)
        out_path = os.path.join(workdir, "audio.flac")
        try:
            await asyncio.to_thread(_extract_flac, src_path, out_path)
        except RuntimeError as e:
            if "over 50 MB" in str(e):
                out_path = os.path.join(workdir, "audio.mp3")
                await asyncio.to_thread(_extract_mp3_hq, src_path, out_path)
                stem = _safe_name(f"{title} - {artist}" if artist else title)
                with open(out_path, "rb") as f:
                    await update.message.reply_audio(
                        audio=f, filename=f"{stem}.mp3", title=stem,
                        caption=f"🎧 {stem}.mp3\n\n"
                                f"⚠️ The FLAC was over 50 MB — too big for "
                                "Telegram bots to send, so here's the MP3 "
                                "instead. Same audio, much smaller.\n"
                                f"Source: JioSaavn ({quality})")
                await status.delete()
                return True
            raise
        stem = _safe_name(f"{title} - {artist}" if artist else title)
        with open(out_path, "rb") as f:
            await update.message.reply_audio(
                audio=f, filename=f"{stem}.flac", title=stem,
                caption=f"🎧 {stem}.flac\n"
                        f"Source: JioSaavn ({quality}) — best free quality")
        await status.delete()
        return True
    except Exception:
        # Any JioSaavn failure -> let the caller fall back to YouTube.
        try:
            await status.delete()
        except Exception:
            pass
        return False
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def flac_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Audio -> FLAC. Three ways to use it:
    - /flac <song title or artist> — best quality first: JioSaavn
      320 kbps when the song is there, else YouTube best audio.
      Converted to FLAC.
    - /flac <link> — download audio from a link (YouTube etc.)
      as a FLAC file.
    - Reply to a video (or audio/voice) with /flac — extract the
      audio as FLAC. Optional name: /flac My Song.
    Honest note: the source is lossy (320 kbps at best), so the
    FLAC is bigger but sounds the same as the source — true
    lossless needs a lossless source, and no free API has
    mainstream songs in true lossless. FLAC is ~7 MB/min, so a
    long song may exceed Telegram's 50 MB send limit; then the
    bot sends an MP3 instead so you still get it."""
    args = context.args or []
    has_url = bool(args) and bool(URL_RE.search(" ".join(args)))
    found = _find_media(update)
    if found and not has_url:
        kind, tg_file, src_ext, base_name = found
        if kind == "image":
            await update.message.reply_text(
                "❌ That's an image — /flac needs a video or audio file.\n"
                "Reply to a video and send /flac.")
            return
        if kind == "audio" and src_ext == "flac":
            await update.message.reply_text("It's already FLAC 🙂")
            return
        file_size = getattr(tg_file, "file_size", None)
        if file_size and file_size > DOWNLOAD_LIMIT_MB * 1024 * 1024:
            await update.message.reply_text(
                f"❌ That file is over {DOWNLOAD_LIMIT_MB} MB — Telegram only "
                "lets bots download files up to 20 MB.")
            return
        custom_name = _safe_name(" ".join(args)) if args else None
        stem = custom_name or os.path.splitext(os.path.basename(str(base_name)))[0]
        stem = _safe_name(stem)
        status = await update.message.reply_text("🎧 Extracting audio as FLAC...")
        workdir = tempfile.mkdtemp(prefix="flac_")
        try:
            src_path = os.path.join(workdir, f"source.{src_ext}")
            tg = await tg_file.get_file()
            await tg.download_to_drive(src_path)
            out_path = os.path.join(workdir, "audio.flac")
            caption = f"🎧 {stem}.flac"
            try:
                await asyncio.to_thread(_extract_flac, src_path, out_path)
            except RuntimeError as e:
                if "over 50 MB" in str(e):
                    # FLAC too big for Telegram — fall back to a
                    # music-quality MP3 so the user still gets audio.
                    out_path = os.path.join(workdir, "audio.mp3")
                    await asyncio.to_thread(_extract_mp3_hq, src_path, out_path)
                    caption = (f"🎧 {stem}.mp3\n\n"
                               "⚠️ The FLAC was over 50 MB — too big for "
                               "Telegram bots to send, so here's the MP3 "
                               "instead. Same audio, much smaller.")
                else:
                    raise
            ext = os.path.splitext(out_path)[1].lstrip(".")
            out_name = f"{stem}.{ext}"
            with open(out_path, "rb") as f:
                await update.message.reply_audio(
                    audio=f, filename=out_name, title=stem,
                    caption=caption)
            await status.delete()
        except Exception as e:
            await status.edit_text(f"❌ {e}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return
    if args:
        if has_url:
            await _flac_from_link(update, " ".join(args))
        else:
            # Song title / artist — best quality first: JioSaavn
            # 320 kbps; if JioSaavn has no match (or fails), fall
            # back to YouTube best audio. Both convert to FLAC.
            sent = await _flac_from_jiosaavn(update, " ".join(args))
            if not sent:
                await _flac_from_link(update, " ".join(args))
        return
    await update.message.reply_text(
        "🎧 Audio → FLAC\n\n"
        "• /flac <song title or artist> — best quality first:\n"
        "  JioSaavn 320 kbps when the song is there, else YouTube\n"
        "  best audio. Converted to FLAC.\n"
        "• /flac <link> — download audio from a link (YouTube etc.)\n"
        "  as a FLAC file.\n"
        "• Reply to a video (or audio/voice) with /flac — extract\n"
        "  the audio as FLAC. Add a name: /flac My Song\n"
        "• Send a video/audio with /flac as its caption — same thing.\n\n"
        "Honest note: the source is lossy (320 kbps at best), so\n"
        "the FLAC is bigger but sounds the same as the source.\n"
        "True lossless needs a lossless source, and no free API\n"
        "has mainstream songs in true lossless. FLAC is ~7 MB per\n"
        "minute, so a long song may pass Telegram's 50 MB send\n"
        "limit — if that happens I'll send you the MP3 instead\n"
        "(same audio, much smaller) so you still get it."
    )


def register(app):
    app.add_handler(CommandHandler("con", con_cmd))
    app.add_handler(CommandHandler("mp3", mp3_cmd))
    # Handler-only: BOT_COMMANDS is at Telegram's 100-command cap.
    app.add_handler(CommandHandler("flac", flac_cmd))
