"""Mediainfo category: /minfo — metadata + hashes for any media file.

    Reply to a video, audio, photo, sticker, animation, or document
    with /minfo (or send the media with /minfo as its caption).

Engine chain — first one that works wins for the deep details:
1. `mediainfo` binary (PATH or project folder) — the real MediaInfo.
2. `ffprobe` (PATH or next to a found ffmpeg) — stream/codec details.
3. Pure Python: Pillow for images (format/size/mode/EXIF),
   stdlib wave for WAV, mutagen if installed for audio tags.

Always, whatever the engine: Telegram's own metadata (size,
dimensions, duration, mime) + MD5 / SHA1 / SHA256 of the file.

Honest phone note: the bot only sees a binary if it is visible
from the bot's own app (VSCodroid can't see Termux's private
folders, same sandboxing as ffmpeg). On a host with mediainfo or
ffmpeg installed, the full report works; on the phone the Pillow /
hashes path is what usually runs.
"""
import asyncio
import hashlib
import html
import json
import os
import shutil
import struct
import subprocess
import tempfile
import wave

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

MAX_SIZE = 20 * 1024 * 1024  # Telegram bot download limit
EXIF_TAGS = {271: "Make", 272: "Model", 306: "DateTime",
             274: "Orientation", 282: "XResolution", 283: "YResolution",
             33434: "ExposureTime", 33437: "FNumber",
             34855: "ISOSpeed", 37386: "FocalLength",
             271: "Make", 272: "Model"}


def _find_binary(name):
    path = shutil.which(name)
    if path:
        return path
    here = os.getcwd()
    for cand in (os.path.join(here, name),
                 os.path.join(here, name, name),
                 os.path.join(here, "ffmpeg", name),
                 f"/data/data/com.termux/files/usr/bin/{name}"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _find_ffprobe():
    probe = _find_binary("ffprobe")
    if probe:
        return probe
    ff = _find_binary("ffmpeg")
    if ff:
        sibling = os.path.join(os.path.dirname(ff), "ffprobe")
        if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
            return sibling
    return None


def _hashes(path):
    h = {"md5": hashlib.md5(), "sha1": hashlib.sha1(),
         "sha256": hashlib.sha256()}
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            for v in h.values():
                v.update(chunk)
    return {k: v.hexdigest() for k, v in h.items()}


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return f"{n:.1f} GB"


def _mediainfo_text(path):
    binary = _find_binary("mediainfo")
    if not binary:
        return None
    try:
        r = subprocess.run([binary, path], capture_output=True,
                           text=True, timeout=30)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return r.stdout.strip()


def _ffprobe_text(path):
    binary = _find_ffprobe()
    if not binary:
        return None
    try:
        r = subprocess.run(
            [binary, "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        data = json.loads(r.stdout)
    except Exception:
        return None
    lines = []
    fmt = data.get("format", {})
    if fmt:
        lines.append("Format: " + str(fmt.get("format_long_name")
                                      or fmt.get("format_name", "—")))
        if fmt.get("duration"):
            lines.append(f"Duration: {float(fmt['duration']):.2f} s")
        if fmt.get("bit_rate"):
            lines.append(f"Bit rate: {int(fmt['bit_rate']) // 1000} kb/s")
        for k in ("encoder",):
            if fmt.get(k):
                lines.append(f"{k.capitalize()}: {fmt[k]}")
    for s in data.get("streams", []):
        kind = s.get("codec_type", "?").capitalize()
        codec = s.get("codec_name", "?")
        detail = [f"{kind}: {codec}"]
        if s.get("width"):
            detail.append(f"{s['width']}x{s['height']}")
        if s.get("r_frame_rate") and s["r_frame_rate"] != "0/0":
            try:
                num, den = s["r_frame_rate"].split("/")
                if int(den):
                    detail.append(f"{int(num) / int(den):.2f} fps")
            except Exception:
                pass
        if s.get("sample_rate"):
            detail.append(f"{s['sample_rate']} Hz")
        if s.get("channels"):
            detail.append(f"{s['channels']} ch")
        if s.get("duration"):
            detail.append(f"{float(s['duration']):.2f} s")
        if s.get("codec_long_name"):
            detail.append(str(s["codec_long_name"]))
        lines.append(" | ".join(detail))
    return "\n".join(lines) if lines else None


def _pillow_text(path):
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        with Image.open(path) as img:
            lines = [f"Format: {img.format}",
                     f"Dimensions: {img.width}x{img.height}",
                     f"Mode: {img.mode}"]
            try:
                exif = img.getexif()
            except Exception:
                exif = {}
            for tag_id, name in EXIF_TAGS.items():
                if tag_id in exif:
                    lines.append(f"{name}: {exif[tag_id]}")
            return "\n".join(lines)
    except Exception:
        return None


def _wave_text(path):
    try:
        with wave.open(path, "rb") as w:
            dur = w.getnframes() / w.getframerate()
            return (f"Format: WAV\nChannels: {w.getnchannels()}\n"
                    f"Sample rate: {w.getframerate()} Hz\n"
                    f"Sample width: {w.getsampwidth() * 8} bit\n"
                    f"Duration: {dur:.2f} s")
    except Exception:
        return None


def _mutagen_text(path):
    try:
        from mutagen import File as MutagenFile
    except Exception:
        return None
    try:
        audio = MutagenFile(path)
        if audio is None:
            return None
        lines = []
        if getattr(audio, "info", None) and getattr(
                audio.info, "length", None):
            lines.append(f"Duration: {audio.info.length:.2f} s")
        tags = getattr(audio, "tags", None)
        if tags:
            for key in ("title", "artist", "album", "date", "genre",
                        "tracknumber"):
                val = None
                for k in tags.keys():
                    if k.lower().endswith(key):
                        val = tags[k]
                        break
                if val:
                    lines.append(f"{key.capitalize()}: {val}")
        return "\n".join(lines) if lines else None
    except Exception:
        return None


def _extract(path):
    """(engine_name, details_text) — best engine that works."""
    text = _mediainfo_text(path)
    if text:
        return "MediaInfo", text
    text = _ffprobe_text(path)
    if text:
        return "ffprobe", text
    text = _pillow_text(path)
    if text:
        return "Pillow", text
    text = _wave_text(path)
    if text:
        return "WAV", text
    text = _mutagen_text(path)
    if text:
        return "mutagen", text
    return None, ""


def _pick_media(message):
    """(file_obj, tg_lines) from a message, or (None, None)."""
    if message is None:
        return None, None
    photo = message.photo
    if photo:
        f = photo[-1]
        return f, [f"Type: Photo",
                   f"Dimensions: {f.width}x{f.height}",
                   f"Size: {_human(f.file_size or 0)}"]
    for attr, label in (("video", "Video"), ("audio", "Audio"),
                        ("voice", "Voice"), ("animation", "Animation"),
                        ("document", "Document"), ("sticker", "Sticker")):
        obj = getattr(message, attr, None)
        if obj is None:
            continue
        lines = [f"Type: {label}"]
        if getattr(obj, "file_name", None):
            lines.append(f"File name: {obj.file_name}")
        if getattr(obj, "mime_type", None):
            lines.append(f"MIME: {obj.mime_type}")
        lines.append(f"Size: {_human(obj.file_size or 0)}")
        if getattr(obj, "width", None):
            lines.append(
                f"Dimensions: {obj.width}x{obj.height}")
        if getattr(obj, "duration", None):
            lines.append(f"Duration: {obj.duration} s")
        return obj, lines
    return None, None


async def minfo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    target = msg.reply_to_message or msg
    file_obj, tg_lines = _pick_media(target)
    if file_obj is None:
        await msg.reply_text(
            "Reply to a video, audio, photo, sticker, animation, or "
            "document with /minfo 🙂")
        return
    if (file_obj.file_size or 0) > MAX_SIZE:
        await msg.reply_text(
            "That file is over 20 MB — Telegram bots can't download "
            "it, so I can't read its metadata 🙂")
        return
    status = await msg.reply_text("⏳ Reading metadata...")
    tmp = tempfile.mkdtemp(prefix="minfo_")
    path = os.path.join(tmp, "file")
    try:
        tg_file = await file_obj.get_file()
        await tg_file.download_to_drive(path)
        hashes = await asyncio.to_thread(_hashes, path)
        engine, details = await asyncio.to_thread(_extract, path)
    except Exception as e:
        await status.edit_text(f"❌ Couldn't read it: {e}")
        return
    finally:
        try:
            if os.path.exists(path):
                os.remove(path)
            os.rmdir(tmp)
        except Exception:
            pass
    name = getattr(file_obj, "file_name", None) or "media"
    head = [f"📊 MediaInfo — {name}"]
    head.extend(tg_lines)
    head.append(f"MD5: {hashes['md5']}")
    head.append(f"SHA1: {hashes['sha1']}")
    head.append(f"SHA256: {hashes['sha256']}")
    if engine:
        head.append(f"\nEngine: {engine}")
        body = "\n".join(head) + "\n" + details
    else:
        body = "\n".join(head) + (
            "\n\nNo detailed metadata engine was available — "
            "install mediainfo or ffmpeg to get the full report.")
    if len(body) <= 3900:
        await status.edit_text(body)
    else:
        summary = "\n".join(head[:6])
        await status.edit_text(
            summary + "\n\n📎 Full report is in the attached file "
            "(too long for one message).")
        await msg.reply_document(
            document=body.encode("utf-8"),
            filename=f"{name}_mediainfo.txt",
            caption="📊 Full MediaInfo report")


def register(app):
    app.add_handler(CommandHandler("minfo", minfo_cmd))
