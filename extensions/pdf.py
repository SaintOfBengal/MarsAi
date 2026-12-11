"""Pdf category: /pdf — images to PDF, merge PDFs, compress PDFs.
Rebuilt to match the friend's bot flow, same to same:

    /pdf                 -> PDF Tools menu (Image to PDF / Merge
                          PDF / Compress PDF / Cancel). Private
                          chat only. Replying to an image also
                          shows the menu (the image is NOT
                          auto-added — the friend makes you send
                          it again after Continue).
    /pdf (photo caption) -> Image to PDF options screen with
                          that photo already added (the only
                          sensible deviation: the photo is
                          already sent, so it counts).
    /pdf (reply to PDF)  -> menu, with that PDF remembered for
                          Merge/Compress.

    Image to PDF -> options screen: Orientation (Portrait /
    Landscape), Page Size (Fit / A4 / US Letter), Margin (None /
    Small / Big), File Name (Automatic or a custom name you send).
    Tap Continue -> collection screen: "Send one or more images
    — single files or an album." Each image updates the message
    to "Collected: N image(s)" with a "Generate PDF (N)" button.
    The result is sent as document.pdf (or your custom name)
    with a caption listing Images / Orientation / Page size.

    Merge / Compress -> collection screen, then "Merge PDFs (N)"
    / "Compress PDF". Sessions expire after 10 minutes.

Engines, first available wins (nothing is faked):
- iLovePDF (the friend's bot's engine — "Powered by iLovePDF"):
  imagepdf / merge / compress via the iLoveAPI, the same
  free keys as iLoveIMG (ILOVEIMG_SECRET_KEY / ILOVEIMG_PUBLIC_KEY
  env or iloveimg_key.txt + iloveimg_public.txt — 2,500
  credits/month, no card, same project at developer.iloveimg.com).
  Auth is the official JWT (Bearer, HS256, jti = public key) —
  the X-Api-Key shortcut was rejected with 401 even for fresh
  keys, while JWT worked live for /img on 2026-12-10. Image to
  PDF passes the chosen options through: orientation, pagesize
  (fit/A4/letter), margin (0/20/50 px).
- Local fallbacks when no key is set: Pillow converts images to
  PDF (with the same orientation / page-size / margin applied),
  pypdf merges PDFs. Compression has no local fallback —
  it needs iLovePDF, and the bot says so plainly.

Telegram limits enforced: bot download <= 20 MB per file,
send <= 49 MB.
"""
import asyncio
import io
import re
import time
from pathlib import Path

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, Update)
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters)

from extensions.common import key_file_path, set_collecting

ILOVE_BASE = "https://api.ilovepdf.com/v1"
ILOVE_HOST = "api.ilovepdf.com"
MAX_FILES = 10
MAX_DOWNLOAD_MB = 20
MAX_SEND = 49 * 1024 * 1024
SESSION_TTL = 10 * 60

# (chat_id, user_id) -> {"mode", "files": [(file_id, name)],
#   "at", "options": {...}, "msg_id", "stage", "awaiting_filename"}
_SESSIONS: dict = {}
# bot menu message id -> {"file_id", "name"} (a PDF the user
# replied to when opening the menu, pre-added on Merge/Compress).
_MENU_CONTEXT: dict = {}

OPTIONS_DEFAULT = {
    "orientation": "portrait",
    "pagesize": "fit",
    "margin": "none",
    "filename": None,
}
# Margin choice -> iLovePDF margin in pixels.
MARGIN_PX = {"none": 0, "small": 20, "big": 50}
PAGESIZE_LABEL = {"fit": "Fit", "A4": "A4", "letter": "US Letter"}
MARGIN_LABEL = {"none": "None", "small": "Small", "big": "Big"}

ILOVE_SETUP = (
    "This needs the free iLoveAPI keys — 2,500 credits/month, no "
    "card. Create a free project at developer.iloveimg.com, put "
    "the SECRET key in api/iloveimg_key.txt and the PUBLIC key "
    "from the same project in api/iloveimg_public.txt "
    "(same as api/groq_key.txt), then restart the bot."
)


def _read_key_file(filename: str) -> str:
    """Read a key file robustly. Some Android editors save a UTF-8
    BOM, or the file ends up with a label/extra lines around the
    key — any of which silently breaks the key (401) when the whole
    file is used verbatim. So: strip a BOM, then take the longest
    key-like token (letters/digits/_/-/.)."""
    import os
    path = key_file_path(filename)
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except Exception:
        return ""
    tokens = [t for t in re.split(r"\s+", text) if t]
    keyish = [t for t in tokens
              if len(t) >= 20 and re.fullmatch(r"[A-Za-z0-9_.\-]+", t)]
    if keyish:
        return max(keyish, key=len)
    return tokens[0] if tokens else ""


def _ilove_key() -> str:
    import os
    key = os.getenv("ILOVEIMG_SECRET_KEY", "").strip()
    if key:
        return key
    return _read_key_file("iloveimg_key.txt")


def _ilove_public_key() -> str:
    import os
    key = os.getenv("ILOVEIMG_PUBLIC_KEY", "").strip()
    if key:
        return key
    return _read_key_file("iloveimg_public.txt")


def _key_status() -> str:
    """Short, value-free diagnosis of the key setup, for error
    messages. Never includes any key material."""
    secret = bool(_ilove_key())
    public = bool(_ilove_public_key())
    if secret and public:
        return "both keys found"
    if secret:
        return "secret key found, PUBLIC key missing (api/iloveimg_public.txt)"
    if public:
        return "public key found, SECRET key missing (api/iloveimg_key.txt)"
    return "no iLoveAPI keys found"


def _ilove_jwt(public_key: str, secret_key: str) -> str:
    """Build the iLoveAPI JWT (HS256) the official libraries use.
    Stdlib only — no PyJWT needed. Payload matches the official
    iloveimg-python library exactly: iss/aud = api.ilovepdf.com,
    jti = public key, 1h expiry with the library's 5400s clock
    skew allowance. Signed with the secret key. Same helper as
    image.py — the X-Api-Key shortcut was rejected with 401 even
    for fresh keys, while this JWT auth worked live for /img
    (AI upscale 4x, 2026-12-10)."""
    import base64
    import hashlib
    import hmac
    import json
    import time

    def b64url(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    now = int(time.time())
    delay = 5400
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {
        "iss": ILOVE_HOST,
        "aud": ILOVE_HOST,
        "iat": now - delay,
        "nbf": now - delay,
        "exp": now + 3600 + delay,
        "jti": public_key,
    }
    h = b64url(json.dumps(header, separators=(",", ":")).encode())
    p = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{h}.{p}".encode()
    sig = hmac.new(secret_key.encode(), signing_input,
                   hashlib.sha256).digest()
    return f"{h}.{p}.{b64url(sig)}"


def _ilove_auth_headers() -> dict:
    """Auth headers for iLoveAPI. JWT (Bearer) when both keys are
    present — the reliable path, proven live by /img. Falls back
    to X-Api-Key with just the secret key so a public-key-less
    setup still tries (and will likely 401, as before)."""
    secret = _ilove_key()
    public = _ilove_public_key()
    if secret and public:
        return {"Authorization": "Bearer " + _ilove_jwt(public, secret),
                "Accept": "application/json"}
    return {"X-Api-Key": secret}


def _ilovepdf_process(tool: str, files, extra: dict = None) -> bytes:
    """One iLovePDF task with one or more files: start -> upload
    each -> process -> download. files = [(data, filename)].
    Returns the output file bytes.

    Tool names are the API's own: imagepdf / merge / compress
    (not mergepdf/compresspdf — those don't exist and the API
    rejects them). Errors name the step that failed, so a 401 can
    be traced instead of guessed at."""
    import requests
    headers = _ilove_auth_headers()
    key_note = f"({_key_status()}.)"
    try:
        r = requests.get(f"{ILOVE_BASE}/start/{tool}",
                         headers=headers, timeout=30)
    except Exception as e:
        raise RuntimeError(
            "iLovePDF didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 401:
        raise RuntimeError(
            "iLovePDF rejected the API keys at the start step (401). "
            f"{key_note} It needs the SECRET key in "
            "api/iloveimg_key.txt AND the PUBLIC key in "
            "api/iloveimg_public.txt, both from the SAME project at "
            "developer.iloveimg.com.")
    if r.status_code != 200:
        raise RuntimeError(
            f"iLovePDF returned an error at the start step "
            f"({r.status_code}). Try again.")
    try:
        start = r.json()
        server, task = start["server"], start["task"]
    except (ValueError, KeyError) as e:
        raise RuntimeError(
            "iLovePDF sent an unexpected reply. Try again.") from e
    try:
        uploaded = []
        for data, filename in files:
            r = requests.post(
                f"https://{server}/v1/upload",
                headers=headers, data={"task": task},
                files={"file": (filename, io.BytesIO(data))}, timeout=120)
            if r.status_code == 401:
                raise RuntimeError(
                    "iLovePDF rejected the API key at the upload step "
                    f"(401). {key_note}")
            r.raise_for_status()
            uploaded.append({
                "server_filename": r.json()["server_filename"],
                "filename": filename})
        body = {"task": task, "tool": tool, "files": uploaded}
        if extra:
            body.update(extra)
        r = requests.post(f"https://{server}/v1/process",
                          headers=headers, json=body, timeout=180)
        if r.status_code == 401:
            raise RuntimeError(
                "iLovePDF rejected the API key at the process step "
                f"(401). {key_note}")
        if r.status_code != 200:
            raise RuntimeError(_ilovepdf_error(r))
        status = r.json().get("status", "")
        if status not in ("TaskSuccess", "TaskSuccessWithWarnings"):
            raise RuntimeError(
                f"iLovePDF couldn't process that file ({status}).")
        r = requests.get(f"https://{server}/v1/download/{task}",
                         headers=headers, timeout=180)
        if r.status_code == 401:
            raise RuntimeError(
                "iLovePDF rejected the API key at the download step "
                f"(401). {key_note}")
        r.raise_for_status()
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"iLovePDF failed: {e}") from e
    if len(r.content) > MAX_SEND:
        raise RuntimeError(
            "The result is over 50 MB — Telegram bots can't send "
            "files that big.")
    return r.content


def _ilovepdf_error(r) -> str:
    try:
        msg = r.json().get("message", "")
    except ValueError:
        msg = ""
    if r.status_code == 402:
        return ("iLovePDF credits ran out — the free plan gives "
                "2,500 credits a month.")
    if r.status_code == 429:
        return "iLovePDF rate limit — wait a bit and try again."
    if r.status_code == 401:
        return ("iLovePDF rejected the API keys (401). Make sure "
                "api/iloveimg_key.txt holds the SECRET key and "
                "api/iloveimg_public.txt holds the PUBLIC key, both "
                "from the SAME project at developer.iloveimg.com — "
                "not keys from different projects, and not a "
                "regenerated key saved in only one file.")
    return (f"iLovePDF returned an error ({r.status_code}). "
            f"{msg}".strip())


def _apply_options(im, options: dict):
    """Apply the Image to PDF options to one Pillow image:
    landscape rotates a portrait image, margin adds a white
    border, page size pads the image to A4/Letter aspect."""
    from PIL import Image
    o = options or {}
    if o.get("orientation") == "landscape" and im.height > im.width:
        im = im.rotate(-90, expand=True)
    margin = o.get("margin", "none")
    if margin != "none":
        frac = 0.02 if margin == "small" else 0.05
        pad = max(1, int(min(im.size) * frac))
        canvas = Image.new(
            "RGB", (im.width + 2 * pad, im.height + 2 * pad), "white")
        canvas.paste(im, (pad, pad))
        im = canvas
    pagesize = o.get("pagesize", "fit")
    if pagesize in ("A4", "letter"):
        if pagesize == "A4":
            ratio = 297 / 210 if o.get("orientation") == "landscape" \
                else 210 / 297
        else:
            ratio = 11 / 8.5 if o.get("orientation") == "landscape" \
                else 8.5 / 11
        w, h = im.size
        if w / h > ratio:
            nh = int(w / ratio)
            canvas = Image.new("RGB", (w, nh), "white")
            canvas.paste(im, (0, (nh - h) // 2))
            im = canvas
        else:
            nw = int(h * ratio)
            canvas = Image.new("RGB", (nw, h), "white")
            canvas.paste(im, ((nw - w) // 2, 0))
            im = canvas
    return im


def _pillow_images_to_pdf(datas: list, options: dict = None) -> bytes:
    from PIL import Image
    imgs = [_apply_options(Image.open(io.BytesIO(d)).convert("RGB"),
                           options) for d in datas]
    out = io.BytesIO()
    imgs[0].save(out, format="PDF", save_all=True,
                 append_images=imgs[1:])
    return out.getvalue()


def _pypdf_merge(datas: list) -> bytes:
    from pypdf import PdfWriter
    writer = PdfWriter()
    for d in datas:
        writer.append(io.BytesIO(d))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _imagepdf_extra(options: dict) -> dict:
    """The friend's Image to PDF options as iLovePDF process
    params (from the API docs: orientation portrait/landscape,
    pagesize fit/A4/letter, margin in pixels)."""
    o = options or {}
    return {
        "orientation": o.get("orientation", "portrait"),
        "pagesize": o.get("pagesize", "fit"),
        "margin": MARGIN_PX.get(o.get("margin", "none"), 0),
        "merge_after": True,
    }


def _images_to_pdf(datas: list, names: list, options: dict = None):
    """(pdf_bytes, engine, warning_or_None). iLovePDF first; if it
    fails (bad key, no credits, offline), fall back to local
    Pillow instead of failing the user."""
    warning = None
    if _ilove_key():
        try:
            return _ilovepdf_process(
                "imagepdf", list(zip(datas, names)),
                _imagepdf_extra(options)), "iLovePDF", None
        except RuntimeError as e:
            warning = str(e)
    try:
        return _pillow_images_to_pdf(datas, options), \
            "Pillow (local)", warning
    except ImportError:
        if warning:
            raise RuntimeError(warning)
        raise RuntimeError(
            "No iLovePDF key and Pillow isn't installed, so I can't "
            "make a PDF from images.\n\n" + ILOVE_SETUP +
            "\nOr install Pillow: .venv/bin/pip install pillow")


def _merge_pdfs(datas: list, names: list):
    """(pdf_bytes, engine, warning_or_None). iLovePDF first, then
    local pypdf on any iLovePDF failure."""
    warning = None
    if _ilove_key():
        try:
            return _ilovepdf_process(
                "merge", list(zip(datas, names))), "iLovePDF", None
        except RuntimeError as e:
            warning = str(e)
    try:
        return _pypdf_merge(datas), "pypdf (local)", warning
    except ImportError:
        if warning:
            raise RuntimeError(warning)
        raise RuntimeError(
            "No iLovePDF key and pypdf isn't installed, so I can't "
            "merge PDFs.\n\n" + ILOVE_SETUP +
            "\nOr install pypdf: .venv/bin/pip install pypdf")


def _compress_pdf(data: bytes, name: str):
    """(pdf_bytes, engine). iLovePDF only — no honest local way
    to recompress a PDF."""
    if not _ilove_key():
        raise RuntimeError(
            "Compressing a PDF needs the iLovePDF key — there's no "
            "good offline way to shrink one.\n\n" + ILOVE_SETUP)
    return _ilovepdf_process(
        "compress", [(data, name)],
        {"compression_level": "recommended"}), "iLovePDF"


def _menu_text() -> str:
    return (
        "PDF Tools\n"
        "————————————————\n\n"
        "Select a tool to begin:\n"
        "• Image to PDF: Combine images into a PDF.\n"
        "• Merge PDF: Join multiple PDFs into one.\n"
        "• Compress PDF: Reduce a PDF's file size."
    )


def _menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Image to PDF", callback_data="pdf:img"),
         InlineKeyboardButton("Merge PDF", callback_data="pdf:merge")],
        [InlineKeyboardButton("Compress PDF",
                              callback_data="pdf:compress")],
        [InlineKeyboardButton("🗑️ Cancel", callback_data="pdf:cancel")],
    ])


def _options_text(options: dict) -> str:
    o = options or {}
    name = o.get("filename") or "Automatic"
    orient = "Portrait" if o.get("orientation") == "portrait" \
        else "Landscape"
    return (
        "Image to PDF\n"
        "————————————————\n\n"
        "Choose your output options, then tap Continue.\n\n"
        "Output Options\n"
        "————————————————\n\n"
        "| Setting | Value |\n"
        f"| Orientation | {orient} |\n"
        f"| Page Size | {PAGESIZE_LABEL.get(o.get('pagesize'), 'Fit')} |\n"
        f"| Margin | {MARGIN_LABEL.get(o.get('margin'), 'None')} |\n"
        f"| File Name | {name} |"
    )


def _options_keyboard(options: dict):
    o = options or {}
    orient = o.get("orientation", "portrait")
    size = o.get("pagesize", "fit")
    margin = o.get("margin", "none")
    name = o.get("filename") or "Automatic"
    if len(name) > 22:
        name = name[:20] + "…"

    def mark(value, current, label):
        return f"✅ {label}" if value == current else label

    return InlineKeyboardMarkup([
        [InlineKeyboardButton(mark("portrait", orient, "Portrait"),
                              callback_data="pdf:opt:o:portrait"),
         InlineKeyboardButton(mark("landscape", orient, "Landscape"),
                              callback_data="pdf:opt:o:landscape")],
        [InlineKeyboardButton(mark("fit", size, "Fit"),
                              callback_data="pdf:opt:s:fit"),
         InlineKeyboardButton(mark("A4", size, "A4"),
                              callback_data="pdf:opt:s:A4"),
         InlineKeyboardButton(mark("letter", size, "US Letter"),
                              callback_data="pdf:opt:s:letter")],
        [InlineKeyboardButton(mark("none", margin, "None"),
                              callback_data="pdf:opt:m:none"),
         InlineKeyboardButton(mark("small", margin, "Small"),
                              callback_data="pdf:opt:m:small"),
         InlineKeyboardButton(mark("big", margin, "Big"),
                              callback_data="pdf:opt:m:big")],
        [InlineKeyboardButton(f"✏️ File name: {name}",
                              callback_data="pdf:opt:f")],
        [InlineKeyboardButton("Continue",
                              callback_data="pdf:opt:go")],
        [InlineKeyboardButton("🗑️ Cancel", callback_data="pdf:cancel")],
    ])


def _collect_text(sess: dict) -> str:
    mode = sess["mode"]
    n = len(sess["files"])
    title = {"images": "🖼️ Image to PDF",
             "merge": "📑 Merge PDF",
             "compress": "🗜️ Compress PDF"}.get(mode, "📄 PDF")
    if n == 0:
        hint = {"images": "Send one or more images — single files "
                          "or an album.",
                "merge": "Send the PDFs to join — up to 10.",
                "compress": "Send the PDF to shrink."}.get(mode, "")
        return f"{title}\n————————————————\n\n{hint}"
    noun = {"images": "image(s)", "merge": "PDF(s)",
            "compress": "PDF"}.get(mode, "file(s)")
    return (f"{title}\n————————————————\n\n"
            f"📎 Collected: {n} {noun}\n"
            "Send more, or use the button below.")


def _collect_keyboard(sess: dict):
    n = len(sess["files"])
    mode = sess["mode"]
    if mode == "images":
        main = InlineKeyboardButton(
            f"Generate PDF ({n})", callback_data="pdf:done")
    elif mode == "merge":
        main = InlineKeyboardButton(
            f"Merge PDFs ({n})", callback_data="pdf:done")
    else:
        main = InlineKeyboardButton(
            "Compress PDF", callback_data="pdf:done")
    return InlineKeyboardMarkup([
        [main],
        [InlineKeyboardButton("🗑️ Cancel", callback_data="pdf:cancel")],
    ])


def _session_key(update: Update):
    return (update.effective_chat.id, update.effective_user.id)


def _get_session(update: Update):
    sess = _SESSIONS.get(_session_key(update))
    if sess and time.time() - sess["at"] > SESSION_TTL:
        _drop_session(update)
        return None
    return sess


def _drop_session(update: Update):
    key = _session_key(update)
    _SESSIONS.pop(key, None)
    set_collecting(key, False)


def _new_session(update, mode: str, initial=None):
    sess = {"mode": mode, "files": [initial] if initial else [],
            "at": time.time(), "options": dict(OPTIONS_DEFAULT),
            "msg_id": None, "stage": "collect",
            "awaiting_filename": False}
    _SESSIONS[_session_key(update)] = sess
    set_collecting(_session_key(update), True)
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


async def _show_options(update, sess: dict):
    """Edit the session message into the Image to PDF options
    screen (or send it, when there is no message yet)."""
    text = _options_text(sess["options"])
    kb = _options_keyboard(sess["options"])
    msg_id = sess.get("msg_id")
    if msg_id:
        try:
            await update.effective_chat.bot.edit_message_text(
                text, chat_id=update.effective_chat.id,
                message_id=msg_id, reply_markup=kb)
            return
        except Exception:
            pass
    sent = await update.effective_message.reply_text(text, reply_markup=kb)
    sess["msg_id"] = sent.message_id


async def _show_collect(update, sess: dict):
    """Edit the session message into the collection screen."""
    text = _collect_text(sess)
    kb = _collect_keyboard(sess)
    msg_id = sess.get("msg_id")
    if msg_id:
        try:
            await update.effective_chat.bot.edit_message_text(
                text, chat_id=update.effective_chat.id,
                message_id=msg_id, reply_markup=kb)
            return
        except Exception:
            pass
    sent = await update.effective_message.reply_text(text, reply_markup=kb)
    sess["msg_id"] = sent.message_id


async def pdf_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        me = context.bot.username or "Mars Ai Assistant"
        await update.message.reply_text(
            "📄 PDF tools work in private chat — message me here "
            f"and use /pdf 🙂\nhttps://t.me/{me}")
        return
    msg = update.message
    target = msg.reply_to_message
    # Photo sent with /pdf as the caption -> options screen with
    # that photo already added.
    if msg.photo:
        sess = _new_session(
            update, "images", (msg.photo[-1].file_id, "image.jpg"))
        sess["stage"] = "options"
        await _show_options(update, sess)
        return
    # Reply to a PDF -> menu, with that PDF remembered for
    # Merge/Compress.
    if target and target.document and \
            (target.document.file_name or "").lower().endswith(".pdf"):
        sent = await msg.reply_text(
            "📄 What should I do with this PDF?",
            reply_markup=_menu_keyboard())
        _MENU_CONTEXT[sent.message_id] = (
            target.document.file_id,
            target.document.file_name or "file.pdf")
        return
    # Everything else (plain /pdf, or reply to an image) -> the
    # PDF Tools menu, like the friend's bot.
    await msg.reply_text(_menu_text(), reply_markup=_menu_keyboard())


async def _collect_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Collect files for an open PDF session. Group 1 so it never
    blocks command handlers. Only acts while the session is in
    its collection stage, and edits the collection message
    in place."""
    if update.effective_chat.type != "private":
        return
    sess = _get_session(update)
    if not sess or sess.get("stage") != "collect":
        return
    msg = update.message
    if not msg or msg.text:
        return  # commands and plain text are not files
    entry = None
    if sess["mode"] == "images" and msg.photo:
        entry = (msg.photo[-1].file_id, "image.jpg")
    elif sess["mode"] == "images" and msg.document and \
            (msg.document.mime_type or "").startswith("image/"):
        entry = (msg.document.file_id,
                 msg.document.file_name or "image.jpg")
    elif sess["mode"] in ("merge", "compress") and msg.document and \
            (msg.document.file_name or "").lower().endswith(".pdf"):
        entry = (msg.document.file_id,
                 msg.document.file_name or "file.pdf")
    if not entry:
        return
    if sess["mode"] == "compress" and sess["files"]:
        await msg.reply_text(
            "Compress takes one PDF — tap Compress PDF to shrink "
            "it 🙂")
        return
    if len(sess["files"]) >= MAX_FILES:
        await msg.reply_text(
            f"That's {MAX_FILES} files — tap the button below 🙂")
        return
    sess["files"].append(entry)
    sess["at"] = time.time()
    await _show_collect(update, sess)


async def _filename_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The user tapped 'File name' and now sends the name."""
    if update.effective_chat.type != "private":
        return
    sess = _get_session(update)
    if not sess or not sess.get("awaiting_filename"):
        return
    msg = update.message
    if not msg or not msg.text or msg.text.startswith("/"):
        return
    name = re.sub(r"[/\\:*?\"<>|]", "", msg.text.strip())
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE).strip()
    name = re.sub(r"\s+", " ", name)[:50]
    if not name:
        await msg.reply_text("Send a valid file name 🙂")
        return
    sess["options"]["filename"] = name
    sess["awaiting_filename"] = False
    sess["at"] = time.time()
    await msg.reply_text(f"✅ File name: {name}.pdf")
    await _show_options(update, sess)


async def pdf_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        await q.answer()
    except Exception:
        pass
    if action == "cancel":
        _drop_session(update)
        try:
            await q.edit_message_text("❌ Cancelled.")
        except Exception:
            pass
        return
    if action in ("img", "merge", "compress"):
        mode = {"img": "images", "merge": "merge",
                "compress": "compress"}[action]
        initial = None
        ctx = _MENU_CONTEXT.pop(q.message.message_id, None)
        if ctx and mode in ("merge", "compress"):
            initial = ctx
        sess = _new_session(update, mode, initial)
        sess["msg_id"] = q.message.message_id
        if mode == "images":
            sess["stage"] = "options"
            await _show_options(update, sess)
        else:
            await _show_collect(update, sess)
        return
    if action == "opt":
        sess = _get_session(update)
        if not sess or sess["mode"] != "images":
            try:
                await q.edit_message_text(
                    "That session expired — run /pdf again 🙂")
            except Exception:
                pass
            return
        sess["at"] = time.time()
        sub = parts[2] if len(parts) > 2 else ""
        value = parts[3] if len(parts) > 3 else ""
        if sub == "o" and value in ("portrait", "landscape"):
            sess["options"]["orientation"] = value
            await _show_options(update, sess)
        elif sub == "s" and value in ("fit", "A4", "letter"):
            sess["options"]["pagesize"] = value
            await _show_options(update, sess)
        elif sub == "m" and value in ("none", "small", "big"):
            sess["options"]["margin"] = value
            await _show_options(update, sess)
        elif sub == "f":
            sess["awaiting_filename"] = True
            await q.message.reply_text(
                "✏️ Send me the file name for the PDF (without "
                ".pdf) — for example: My Photos\n\n"
                "Or tap Automatic to keep the default name.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "Automatic",
                        callback_data="pdf:opt:fname:auto")]]))
        elif sub == "fname" and value == "auto":
            sess["options"]["filename"] = None
            sess["awaiting_filename"] = False
            try:
                await q.edit_message_text("File name: Automatic 🙂")
            except Exception:
                pass
            await _show_options(update, sess)
        elif sub == "go":
            sess["stage"] = "collect"
            sess["awaiting_filename"] = False
            await _show_collect(update, sess)
        return
    if action != "done":
        return
    sess = _get_session(update)
    if not sess or not sess["files"]:
        try:
            await q.edit_message_text(
                "Nothing to process yet — send the files first, or "
                "run /pdf again 🙂")
        except Exception:
            pass
        return
    mode = sess["mode"]
    files = list(sess["files"])
    options = dict(sess.get("options") or OPTIONS_DEFAULT)
    _drop_session(update)
    try:
        await q.edit_message_text(
            f"🔄 Processing {len(files)} file"
            f"{'s' if len(files) > 1 else ''}...")
    except Exception:
        pass
    try:
        datas = []
        names = []
        for fid, name in files:
            datas.append(await _download_file(context, fid))
            names.append(name)
        warning = None
        if mode == "images":
            out, engine, warning = await asyncio.to_thread(
                _images_to_pdf, datas, names, options)
            out_name = (options.get("filename") or "document") + ".pdf"
            orient = "Portrait" if options.get(
                "orientation") == "portrait" else "Landscape"
            size = PAGESIZE_LABEL.get(
                options.get("pagesize"), "Fit")
            note = ("Image to PDF\n"
                    "————————————————\n"
                    f"Images: {len(files)}\n"
                    f"Orientation: {orient}\n"
                    f"Page size: {size}")
            if warning:
                note += ("\n⚠️ iLovePDF didn't work, used the local "
                         "engine instead. iLovePDF needs BOTH keys "
                         "from the same project: iloveimg_key.txt (SECRET) "
                         "+ iloveimg_public.txt (PUBLIC).")
        elif mode == "merge":
            out, engine, warning = await asyncio.to_thread(
                _merge_pdfs, datas, names)
            out_name = "merged.pdf"
            note = f"📑 Merged PDF ({engine})\nPDFs: {len(files)}"
            if warning:
                note += ("\n⚠️ iLovePDF didn't work, used the local "
                         "engine instead. iLovePDF needs BOTH keys "
                         "from the same project: iloveimg_key.txt (SECRET) "
                         "+ iloveimg_public.txt (PUBLIC).")
        else:
            before = len(datas[0])
            out, engine = await asyncio.to_thread(
                _compress_pdf, datas[0], names[0])
            after = len(out)
            pct = max(0, round(100 * (1 - after / before))) if before else 0
            out_name = "compressed.pdf"
            note = (f"🗜️ Compressed PDF ({engine})\n"
                    f"{before // 1024} KB → {after // 1024} KB "
                    f"(-{pct}%)")
        await q.message.reply_document(
            document=io.BytesIO(out), filename=out_name, caption=note)
        try:
            await q.edit_message_text("✅ Done!")
        except Exception:
            pass
    except Exception as e:
        try:
            await q.edit_message_text(f"❌ {e}")
        except Exception:
            pass


def register(app):
    app.add_handler(CommandHandler("pdf", pdf_cmd))
    app.add_handler(MessageHandler(
        filters.PHOTO | filters.Document.ALL, _collect_file), group=1)
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND, _filename_text), group=1)
    app.add_handler(CallbackQueryHandler(pdf_callback, pattern="^pdf:"))
