"""Ocr category: /ocr — extract text from images and PDFs.

    /ocr              -> reply to a photo/document, or send a photo
                         with /ocr as the caption; an album works too
    /ocr ben          -> OCR in Bengali (default: English)
    /ocr eng fra ...  -> language codes, see _LANGS

Engines, first available wins (nothing is faked):
1. Datalab (the friend's bot's engine — "Powered by Datalab
   OCR"): POST /api/v1/convert (markdown output), poll until
   complete. Key from DATALAB_API_KEY env or datalab_key.txt.
   Free monthly allowance: $20 with a work email, $10 with a
   personal email, no card — sign up at datalab.to.
   NOT live-tested yet (needs a key).
2. OCR.space: POST https://api.ocr.space/parse/image, Engine 2.
   Key from OCRSPACE_API_KEY env or ocrspace_key.txt. Free key:
   25,000 requests/month, 1 MB files, 3 PDF pages — get one at
   https://ocr.space/ocrapi/freekey (email signup, key arrives
   by email). The shared "helloworld" demo key is NOT used: it is
   refused often and OCR.space says not to put it in code.
3. Local Tesseract binary (PATH, project folder, or Termux path):
   free, offline, no key. Images only — PDFs need an API key.

Images over 1 MB are downscaled with Pillow before OCR.space
(the free plan's limit); Datalab accepts up to 200 MB.
Bot download limit is 20 MB. Results over 3900 characters are
sent as a .txt file with a short summary message.
"""
import asyncio
import os
import re
import shutil
import subprocess
import time
from io import BytesIO
from pathlib import Path

from extensions.common import key_file_path
from telegram import Update
from telegram.ext import (
    CommandHandler, ContextTypes, MessageHandler, filters)

OCRSPACE_URL = "https://api.ocr.space/parse/image"
DATALAB_CONVERT_URL = "https://www.datalab.to/api/v1/convert"
DATALAB_POLL_URL = "https://www.datalab.to/api/v1/convert/{request_id}"
MAX_DOWNLOAD_MB = 20
MAX_ALBUM_PHOTOS = 10

# 2-letter -> 3-letter OCR language codes (OCR.space + Tesseract).
_LANGS = {
    "eng": "eng", "en": "eng",
    "ben": "ben", "bn": "ben",
    "ara": "ara", "ar": "ara",
    "hin": "hin", "hi": "hin",
    "urd": "urd", "ur": "urd",
    "fra": "fra", "fr": "fra",
    "deu": "deu", "de": "deu",
    "spa": "spa", "es": "spa",
    "rus": "rus", "ru": "rus",
    "jpn": "jpn", "ja": "jpn",
    "kor": "kor", "ko": "kor",
    "chi_sim": "chi_sim", "zh": "chi_sim",
    "tam": "tam", "ta": "tam",
    "tel": "tel", "te": "tel",
    "por": "por", "pt": "por",
    "ita": "ita", "it": "ita",
    "tur": "tur", "tr": "tur",
    "vie": "vie", "vi": "vie",
    "tha": "tha", "th": "tha",
    "ind": "ind", "id": "ind",
}

# media_group_id -> [file_id, ...] (photos seen by the bot).
# Lets /ocr on one album photo read the whole album.
_ALBUMS: dict = {}
_ALBUM_MAX_AGE = 600


def _key_from_file(env_name: str, filename: str) -> str:
    key = os.getenv(env_name, "").strip()
    if key:
        return key
    path = key_file_path(filename)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    return ""


def _datalab_key() -> str:
    return _key_from_file("DATALAB_API_KEY", "datalab_key.txt")


def _ocrspace_key() -> str:
    return _key_from_file("OCRSPACE_API_KEY", "ocrspace_key.txt")


def _find_tesseract():
    found = shutil.which("tesseract")
    if found:
        return found
    base = Path(__file__).resolve().parent.parent
    for cand in (base / "tesseract", base / "tesseract" / "tesseract",
                 Path("/data/data/com.termux/files/usr/bin/tesseract")):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _lang_arg(args) -> str:
    if args:
        return _LANGS.get(args[0].lower(), "eng")
    return "eng"


def _downscale_for_ocrspace(data: bytes) -> bytes:
    """Shrink an image under ~1 MB for the OCR.space free plan.
    Returns the original bytes when Pillow is missing."""
    if len(data) <= 900_000:
        return data
    try:
        from PIL import Image
    except Exception:
        return data
    try:
        img = Image.open(BytesIO(data))
        img.thumbnail((2000, 2000))
        out = BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return data


def _ocrspace(data: bytes, filename: str, lang: str, api_key: str) -> str:
    import requests

    files = {"file": (filename, data)}
    resp = requests.post(
        OCRSPACE_URL,
        headers={"apikey": api_key},
        files=files,
        data={"language": lang, "OCREngine": "2",
              "isOverlayRequired": "false", "scale": "true"},
        timeout=60,
    )
    try:
        payload = resp.json()
    except ValueError:
        raise RuntimeError(
            f"OCR.space returned an unreadable response ({resp.status_code}).")
    if payload.get("IsErroredOnProcessing"):
        msg = " ".join(payload.get("ErrorMessage") or
                       ["OCR.space could not process the file."])
        raise RuntimeError(f"OCR.space error: {msg}")
    results = payload.get("ParsedResults") or []
    return "\n".join((r.get("ParsedText") or "")
                     for r in results).strip()


def _strip_markdown(md: str) -> str:
    text = re.sub(r"!\[.*?\]\(.*?\)", "", md or "")
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"(\*\*|__)(.*?)\1", r"\2", text)
    text = re.sub(r"(`{1,3})(.*?)(\1)", r"\2", text, flags=re.DOTALL)
    text = re.sub(r"^[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _datalab(data: bytes, filename: str, api_key: str) -> str:
    """Datalab /convert (markdown) + poll. Returns plain text."""
    import requests

    headers = {"X-API-Key": api_key}
    files = {"file": (filename, data)}
    resp = requests.post(
        DATALAB_CONVERT_URL, headers=headers, files=files,
        data={"output_format": "markdown", "mode": "balanced"},
        timeout=60,
    )
    try:
        started = resp.json()
    except ValueError:
        raise RuntimeError(
            f"Datalab returned an unreadable response ({resp.status_code}).")
    if resp.status_code == 401:
        raise RuntimeError(
            "Datalab rejected the API key (401). Check datalab_key.txt.")
    request_id = started.get("request_id") or started.get("id")
    if not request_id:
        raise RuntimeError(
            f"Datalab did not start the conversion: {started}")
    for _ in range(30):
        time.sleep(3)
        poll = requests.get(
            DATALAB_POLL_URL.format(request_id=request_id),
            headers=headers, timeout=30)
        try:
            result = poll.json()
        except ValueError:
            continue
        status = str(result.get("status", "")).lower()
        if status == "complete":
            return _strip_markdown(result.get("markdown") or "")
        if status in ("failed", "error"):
            raise RuntimeError(
                f"Datalab conversion failed: {result.get('error') or status}")
    raise RuntimeError(
        "Datalab is taking too long (over 90 seconds). Try again later.")


def _tesseract(data: bytes, lang: str, binary: str) -> str:
    proc = subprocess.run(
        [binary, "stdin", "stdout", "-l", lang, "--psm", "3"],
        input=data, capture_output=True, timeout=120)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"Tesseract failed: {err or proc.returncode}")
    return proc.stdout.decode("utf-8", "replace").strip()


def _ocr_one(data: bytes, filename: str, lang: str, is_pdf: bool):
    """(text, engine_name). Raises RuntimeError on failure."""
    if _datalab_key():
        return _datalab(data, filename, _datalab_key()), "Datalab OCR"
    if _ocrspace_key():
        return _ocrspace(_downscale_for_ocrspace(data), filename,
                         lang, _ocrspace_key()), "OCR.space"
    binary = _find_tesseract()
    if binary:
        if is_pdf:
            raise RuntimeError(
                "PDFs need an API key — Tesseract only reads images. "
                "Add a free OCR.space key (api/ocrspace_key.txt) or a "
                "Datalab key (api/datalab_key.txt).")
        return _tesseract(data, lang, binary), "Tesseract"
    raise RuntimeError(
        "OCR isn't set up yet — no API key and no Tesseract found.\n\n"
        "Easiest (free): get an OCR.space key at "
        "https://ocr.space/ocrapi/freekey (email signup, the key "
        "arrives by email, 25,000 requests/month), save it in "
        "api/ocrspace_key.txt, restart.\n"
        "Or a Datalab key at https://www.datalab.to (free "
        "$10–20/month) in api/datalab_key.txt.\n"
        "Or install Tesseract for offline OCR (Termux: pkg install "
        "tesseract).")


def _collect_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Record every photo's album, so /ocr on one album photo can
    read the whole album. Runs in handler group 1 so it never
    blocks command handlers. Replies to nothing."""
    msg = update.message
    if not msg or not msg.photo or not msg.media_group_id:
        return
    now = time.time()
    stale = [g for g, (ts, _) in _ALBUMS.items()
             if now - ts > _ALBUM_MAX_AGE]
    for g in stale:
        _ALBUMS.pop(g, None)
    group = _ALBUMS.setdefault(msg.media_group_id, (now, []))
    file_id = msg.photo[-1].file_id
    if file_id not in group[1]:
        group[1].append(file_id)


def _target_message(update: Update):
    """The message holding the media: the command message itself
    (photo with /ocr caption) or the message it replies to."""
    msg = update.message
    if msg.photo or msg.document:
        return msg
    if msg.reply_to_message and (msg.reply_to_message.photo or
                                 msg.reply_to_message.document):
        return msg.reply_to_message
    return None


async def ocr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = _lang_arg(context.args)
    target = _target_message(update)
    if not target:
        await update.message.reply_text(
            "Usage: /ocr (reply to an image or PDF)\n"
            "Or send a photo with /ocr as the caption — an album "
            "works too.\n"
            "Languages: /ocr ben for Bengali, /ocr eng for English "
            "(default).")
        return
    # Album? Wait a moment for the rest of the photos to arrive,
    # then OCR the whole group (max 10).
    file_ids = []
    group_id = getattr(target, "media_group_id", None)
    if group_id:
        await asyncio.sleep(1.5)
        _group = _ALBUMS.get(group_id)
        if _group:
            file_ids = list(_group[1][:MAX_ALBUM_PHOTOS])
    if target.photo:
        own = target.photo[-1].file_id
        if own not in file_ids:
            file_ids.insert(0, own)
    elif target.document:
        file_ids = [target.document.file_id]
    if not file_ids:
        await update.message.reply_text("❌ I couldn't read that file.")
        return
    status = await update.message.reply_text(
        f"🔎 Reading {len(file_ids)} image{'s' if len(file_ids) > 1 else ''}...")
    try:
        texts = []
        for i, fid in enumerate(file_ids):
            tg_file = await context.bot.get_file(fid)
            if tg_file.file_size and tg_file.file_size > \
                    MAX_DOWNLOAD_MB * 1024 * 1024:
                texts.append(f"[Photo {i + 1}: over the 20 MB limit, skipped]")
                continue
            buf = BytesIO()
            await tg_file.download_to_memory(buf)
            data = buf.getvalue()
            name = getattr(target.document, "file_name", None) \
                if target.document else f"photo_{i + 1}.jpg"
            is_pdf = (name or "").lower().endswith(".pdf")
            text, engine = await asyncio.to_thread(
                _ocr_one, data, name or f"photo_{i + 1}.jpg", lang, is_pdf)
            if len(file_ids) > 1:
                texts.append(f"📄 Photo {i + 1}:\n{text}" if text else
                             f"📄 Photo {i + 1}: (no text found)")
            else:
                texts.append(text)
        combined = "\n\n".join(t for t in texts if t).strip()
        engine = "Datalab OCR" if _datalab_key() else (
            "OCR.space" if _ocrspace_key() else "Tesseract")
        await status.delete()
        if not combined:
            await update.message.reply_text(
                "🔎 No text found in the image 🙂")
            return
        header = f"🔎 OCR ({engine}):\n\n"
        if len(header) + len(combined) <= 3900:
            await update.message.reply_text(header + combined)
            return
        await update.message.reply_text(
            header + combined[:500] + "…\n\n(Full text attached as a file)")
        await update.message.reply_document(
            document=BytesIO(combined.encode("utf-8")),
            filename="ocr.txt",
            caption="🔎 Full OCR text")
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("ocr", ocr_cmd))
    app.add_handler(MessageHandler(filters.PHOTO, _collect_photo),
                    group=1)
