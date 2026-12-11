"""Scanner category: /scan — paper documents to clean scans.

    /scan              -> picker: filter + output, then Start.
    /scan (photo caption, or reply to a photo)
                       -> picker with that page already added.
    Private chat only. Filters: Magic Pro, B&W, No Shadow,
    No Handwriting, Photo. Output: PDF or Images. Then send
    one or more photos and tap Scan.

What each step honestly does:
- Auto-crop / straighten: OpenCV finds the page's four corners
  in the photo and warps it flat. Without OpenCV it falls back
  to cropping to the page content and straightening text lines
  (Pillow + numpy), or just the content crop (Pillow only).
- Magic Pro: auto-contrast + colour + sharpening.
- B&W: greyscale + Otsu threshold — clean black & white.
- No Shadow: estimates the page lighting and divides it out.
- No Handwriting: removes blue-ink strokes (blue pen is the
  usual handwriting) and cleans up; black-ink handwriting
  can't be told apart from print, so it stays.
- Photo: no filter, just the crop/straighten.

Engines, first available wins — the result caption names the
engine, so it's never faked:
- OpenCV (cv2): real corner detection + perspective warp.
- Pillow + numpy: content crop + deskew + numpy filters.
- Pillow only: content crop + Pillow filters.
Install for the full experience:
  .venv/bin/pip install opencv-python-headless numpy
Sessions expire after 10 minutes.
"""
import asyncio
import io
import time

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, Update)
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters)

from extensions.common import (
    PIL_MISSING_MSG, pil_missing_error, set_collecting)

MAX_FILES = 10
MAX_DOWNLOAD_MB = 20
MAX_SEND = 49 * 1024 * 1024
SESSION_TTL = 10 * 60

FILTERS = {
    "magic": "✨ Magic Pro",
    "bw": "◼️ B&W",
    "noshadow": "🌑 No Shadow",
    "nohand": "✍️ No Handwriting",
    "photo": "📷 Photo",
}
FILTER_ROWS = [["magic", "bw"], ["noshadow", "nohand"], ["photo"]]

# (chat_id, user_id) -> {"filter", "output", "files", "at",
#   "msg_id", "stage"}
_SESSIONS: dict = {}


def _otsu(hist) -> int:
    """Otsu's threshold from a 256-bin histogram. Pure python,
    no numpy needed."""
    total = sum(hist)
    if total == 0:
        return 128
    sum_total = sum(i * h for i, h in enumerate(hist))
    w0 = sum0 = 0
    best, thr = -1, 128
    for i, h in enumerate(hist):
        w0 += h
        if w0 == 0:
            continue
        w1 = total - w0
        if w1 == 0:
            break
        sum0 += i * h
        m0 = sum0 / w0
        m1 = (sum_total - sum0) / w1
        var = w0 * w1 * (m0 - m1) ** 2
        if var >= best:
            # >=, not >: on a pure black/white image every
            # threshold between the two peaks ties, and the
            # lowest one (0) would binarize everything to
            # background. Taking the highest tied threshold
            # keeps black ink as ink.
            best, thr = var, i
    return thr


def _content_bbox_pil(img):
    """Bounding box of the page content (non-white pixels),
    with a small padding. None if the image is blank."""
    gray = img.convert("L")
    mask = gray.point(lambda p: 0 if p > 245 else 255)
    box = mask.getbbox()
    if not box:
        return None
    w, h = img.size
    pad_x, pad_y = max(4, w // 100), max(4, h // 100)
    return (max(0, box[0] - pad_x), max(0, box[1] - pad_y),
            min(w, box[2] + pad_x), min(h, box[3] + pad_y))


def _cv2_warp(data: bytes):
    """Find the page's four corners and warp it flat. Returns a
    PIL image, or None if no page-shaped contour was found."""
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(data, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return None
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blur, 50, 150)
        cnts, _ = cv2.findContours(
            edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cnts = sorted(cnts, key=cv2.contourArea, reverse=True)
        area = img.shape[0] * img.shape[1]
        for c in cnts[:5]:
            if cv2.contourArea(c) < 0.1 * area:
                break
            peri = cv2.arcLength(c, True)
            approx = cv2.approxPolyDP(c, 0.02 * peri, True)
            if len(approx) != 4:
                continue
            pts = approx.reshape(4, 2).astype(np.float32)
            s = pts.sum(axis=1)
            d = np.diff(pts, axis=1).ravel()
            tl, br = pts[s.argmin()], pts[s.argmax()]
            tr, bl = pts[d.argmin()], pts[d.argmax()]
            w = max(int(np.linalg.norm(tr - tl)),
                    int(np.linalg.norm(br - bl)))
            h = max(int(np.linalg.norm(bl - tl)),
                    int(np.linalg.norm(br - tr)))
            dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1],
                            [0, h - 1]], dtype=np.float32)
            src = np.array([tl, tr, br, bl], dtype=np.float32)
            m = cv2.getPerspectiveTransform(src, dst)
            warped = cv2.warpPerspective(img, m, (w, h))
            from PIL import Image
            return Image.fromarray(
                cv2.cvtColor(warped, cv2.COLOR_BGR2RGB))
    except Exception:
        return None
    return None


def _deskew_np(img):
    """Straighten text lines: try small angles, keep the one
    whose horizontal projection varies the most (sharpest
    text rows). Needs numpy."""
    import numpy as np
    from PIL import Image
    gray = np.asarray(img.convert("L"))
    hist = np.bincount(gray.ravel(), minlength=256)
    thr = _otsu(hist.tolist())
    binary = (gray < thr).astype(np.uint8) * 255
    best_angle, best_score = 0.0, -1.0
    for angle in [a / 2 for a in range(-10, 11)]:
        rot = Image.fromarray(255 - binary).rotate(
            angle, expand=False, fillcolor=255)
        proj = (255 - np.asarray(rot).astype(float)).sum(axis=1)
        score = float(np.sum(np.diff(proj) ** 2))
        if score > best_score:
            best_score, best_angle = score, angle
    if best_angle:
        return img.rotate(best_angle, expand=True, fillcolor="white")
    return img


def _apply_filter(img, name: str):
    """One CamScanner-style filter on a PIL image."""
    from PIL import (
        Image, ImageChops, ImageEnhance, ImageFilter, ImageOps)
    if name == "photo":
        return img
    if name == "magic":
        out = ImageOps.autocontrast(img, cutoff=1)
        out = ImageEnhance.Color(out).enhance(1.15)
        out = ImageEnhance.Sharpness(out).enhance(1.4)
        return out.filter(
            ImageFilter.UnsharpMask(radius=2, percent=90, threshold=2))
    if name == "bw":
        gray = img.convert("L")
        thr = _otsu(gray.histogram())
        return gray.point(
            lambda p: 0 if p < thr else 255).convert("RGB")
    if name == "noshadow":
        try:
            import numpy as np
            gray = np.asarray(img.convert("L")).astype(np.float32)
            small = img.convert("L").resize(
                (img.width // 8 + 1, img.height // 8 + 1)).filter(
                    ImageFilter.GaussianBlur(6))
            bg = np.asarray(small.resize(img.size)).astype(np.float32)
            bg = np.clip(bg, 30, None)
            out = np.clip(gray / bg * 255, 0, 255).astype(np.uint8)
            return ImageOps.autocontrast(
                Image.fromarray(out), cutoff=1).convert("RGB")
        except ImportError:
            return ImageOps.autocontrast(img, cutoff=1)
    if name == "nohand":
        # Blue pen: pixels where blue clearly beats red and
        # green get replaced with white paper.
        r, g, b = img.convert("RGB").split()
        mask = ImageChops.subtract(b, r).point(
            lambda p: 255 if p > 25 else 0)
        mask2 = ImageChops.subtract(b, g).point(
            lambda p: 255 if p > 15 else 0)
        mask = ImageChops.multiply(mask, mask2)
        white = Image.new("RGB", img.size, "white")
        out = Image.composite(white, img, mask)
        return ImageOps.autocontrast(out, cutoff=1)
    return img


def _scan_page(data: bytes, filter_name: str):
    """(PIL image, engine, cropped). Tries OpenCV warp first,
    then Pillow + numpy crop + deskew, then Pillow crop."""
    from PIL import Image
    img = Image.open(io.BytesIO(data)).convert("RGB")
    engine, cropped = "Pillow", False
    try:
        import cv2  # noqa: F401  (presence check)
        warped = _cv2_warp(data)
        engine = "OpenCV"
        if warped is not None:
            img, cropped = warped, True
    except ImportError:
        box = _content_bbox_pil(img)
        if box:
            img, cropped = img.crop(box), True
        try:
            import numpy  # noqa: F401
            img = _deskew_np(img)
            engine = "Pillow + numpy"
        except ImportError:
            engine = "Pillow"
    return _apply_filter(img, filter_name), engine, cropped


def _pages_to_pdf(imgs: list) -> bytes:
    out = io.BytesIO()
    imgs[0].save(out, format="PDF", save_all=True,
                 append_images=imgs[1:])
    return out.getvalue()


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


def _new_session(update, initial=None):
    sess = {"filter": "magic", "output": "pdf",
            "files": [initial] if initial else [],
            "at": time.time(), "msg_id": None, "stage": "pick"}
    _SESSIONS[_session_key(update)] = sess
    set_collecting(_session_key(update), True)
    return sess


def _picker_text(sess: dict) -> str:
    return (
        "🧾 Scanner\n"
        "————————————————\n\n"
        "Pick a filter and an output, then tap Start.\n\n"
        f"Filter: {FILTERS[sess['filter']]}\n"
        f"Output: {'📄 PDF' if sess['output'] == 'pdf' else '🖼️ Images'}"
    )


def _picker_keyboard(sess: dict):
    def mark(key, current, label):
        return f"✅ {label}" if key == current else label

    rows = []
    for row in FILTER_ROWS:
        rows.append([
            InlineKeyboardButton(
                mark(name, sess["filter"], FILTERS[name]),
                callback_data=f"scan:f:{name}") for name in row])
    rows.append([
        InlineKeyboardButton(
            mark("pdf", sess["output"], "📄 PDF"),
            callback_data="scan:o:pdf"),
        InlineKeyboardButton(
            mark("images", sess["output"], "🖼️ Images"),
            callback_data="scan:o:images")])
    rows.append([InlineKeyboardButton(
        "▶️ Start scanning", callback_data="scan:go")])
    rows.append([InlineKeyboardButton(
        "🗑️ Cancel", callback_data="scan:cancel")])
    return InlineKeyboardMarkup(rows)


def _collect_text(sess: dict) -> str:
    n = len(sess["files"])
    head = (f"🧾 Scanner — {FILTERS[sess['filter']]} · "
            f"{'PDF' if sess['output'] == 'pdf' else 'Images'}\n"
            "————————————————\n\n")
    if n == 0:
        return head + ("Send one or more photos of your pages — "
                       "single files or an album.")
    return head + (f"📎 Collected: {n} page(s)\n"
                   "Send more, or tap Scan.")


def _collect_keyboard(sess: dict):
    n = len(sess["files"])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🔍 Scan ({n})",
                              callback_data="scan:done")],
        [InlineKeyboardButton("🗑️ Cancel",
                              callback_data="scan:cancel")],
    ])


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


async def _show_picker(update, sess: dict):
    text = _picker_text(sess)
    kb = _picker_keyboard(sess)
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


async def scan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        me = context.bot.username or "Mars Ai Assistant"
        await update.message.reply_text(
            "🧾 Scanner works in private chat — message me here "
            f"and use /scan 🙂\nhttps://t.me/{me}")
        return
    msg = update.message
    target = msg.reply_to_message
    initial = None
    if msg.photo:
        initial = (msg.photo[-1].file_id, "page.jpg")
    elif target and target.photo:
        initial = (target.photo[-1].file_id, "page.jpg")
    sess = _new_session(update, initial)
    await _show_picker(update, sess)


async def _collect_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Collect pages for an open scan session. Group 1 so it
    never blocks command handlers. Only acts while the session
    is in its collection stage."""
    if update.effective_chat.type != "private":
        return
    sess = _get_session(update)
    if not sess or sess.get("stage") != "collect":
        return
    msg = update.message
    if not msg or msg.text:
        return
    entry = None
    if msg.photo:
        entry = (msg.photo[-1].file_id, "page.jpg")
    elif msg.document and \
            (msg.document.mime_type or "").startswith("image/"):
        entry = (msg.document.file_id,
                 msg.document.file_name or "page.jpg")
    if not entry:
        return
    if len(sess["files"]) >= MAX_FILES:
        await msg.reply_text(
            f"That's {MAX_FILES} pages — tap Scan 🙂")
        return
    sess["files"].append(entry)
    sess["at"] = time.time()
    await _show_collect(update, sess)


async def scan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    sess = _get_session(update)
    if not sess:
        try:
            await q.edit_message_text(
                "That session expired — run /scan again 🙂")
        except Exception:
            pass
        return
    sess["at"] = time.time()
    if action == "f" and len(parts) > 2 and parts[2] in FILTERS:
        sess["filter"] = parts[2]
        await _show_picker(update, sess)
        return
    if action == "o" and len(parts) > 2 and parts[2] in ("pdf", "images"):
        sess["output"] = parts[2]
        await _show_picker(update, sess)
        return
    if action == "go":
        sess["stage"] = "collect"
        sess["msg_id"] = q.message.message_id
        await _show_collect(update, sess)
        return
    if action != "done":
        return
    if not sess["files"]:
        try:
            await q.edit_message_text(
                "Nothing to scan yet — send the pages first, or "
                "run /scan again 🙂")
        except Exception:
            pass
        return
    files = list(sess["files"])
    filt = sess["filter"]
    output = sess["output"]
    _drop_session(update)
    try:
        await q.edit_message_text(
            f"🔄 Scanning {len(files)} page"
            f"{'s' if len(files) > 1 else ''}...")
    except Exception:
        pass
    try:
        imgs, engine = [], None
        for fid, _name in files:
            data = await _download_file(context, fid)
            img, eng, _cropped = await asyncio.to_thread(
                _scan_page, data, filt)
            imgs.append(img)
            engine = engine or eng
        if output == "pdf":
            pdf = await asyncio.to_thread(_pages_to_pdf, imgs)
            if len(pdf) > MAX_SEND:
                raise RuntimeError(
                    "The scan is over 50 MB — Telegram bots can't "
                    "send files that big.")
            note = (f"🧾 Scanned document\n"
                    f"Pages: {len(imgs)}\n"
                    f"Filter: {FILTERS[filt]}\n"
                    f"Engine: {engine}")
            await q.message.reply_document(
                document=io.BytesIO(pdf), filename="scan.pdf",
                caption=note)
        else:
            for i, img in enumerate(imgs):
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=92)
                buf.seek(0)
                await q.message.reply_photo(
                    photo=buf,
                    caption=f"🧾 Page {i + 1}/{len(imgs)} · "
                            f"{FILTERS[filt]}")
        try:
            await q.edit_message_text("✅ Done!")
        except Exception:
            pass
    except Exception as e:
        try:
            if pil_missing_error(e):
                await q.edit_message_text(PIL_MISSING_MSG)
            else:
                await q.edit_message_text(f"❌ {e}")
        except Exception:
            pass


def register(app):
    app.add_handler(CommandHandler("scan", scan_cmd))
    app.add_handler(MessageHandler(
        filters.PHOTO | filters.Document.ALL, _collect_file), group=1)
    app.add_handler(CallbackQueryHandler(scan_callback, pattern="^scan:"))
