"""Image tools — rewritten from scratch (2026-12-10).

/img  — AI image ops (Upscale 2x/4x, Remove BG, BG effects, Strip
        metadata) via iLoveIMG, with Pillow fallbacks.
/res  — resize by dimensions / percentage (photos, GIFs, animations).
/resize — compress a photo to a target KB size for forms.

iLoveIMG auth uses the official JWT method (HS256, signed with the
SECRET key, jti = PUBLIC key, sent as "Authorization: Bearer <jwt>").
Both keys come from ONE project at developer.iloveimg.com:
  api/iloveimg_key.txt    -> SECRET key (just the key, nothing else)
  api/iloveimg_public.txt -> PUBLIC key (just the key, nothing else)
The old X-Api-Key shortcut kept getting 401 even with fresh keys,
so it is only a fallback when the public key file is missing.

Dimension guard: iLoveIMG rejects images whose output would exceed
its limits ("Photo_invalid_dimensions"). Before any iLoveIMG call the
image is pre-scaled so the result fits (upscale output capped at
4000px per side), so that error should not surface. If iLoveIMG
still fails, Upscale falls back to Pillow; Remove BG gives a clear
message naming the key file to check.
"""

import asyncio
import io
import os
import re
import secrets
import subprocess
import tempfile

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)
from telegram import Update

from extensions.common import get_ffmpeg_path, key_file_path

MAX_DOWNLOAD = 20 * 1024 * 1024
MAX_SEND = 49 * 1024 * 1024

ILOVEIMG_BASE = "https://api.ilovepdf.com/v1"
ILOVEIMG_HOST = "api.ilovepdf.com"
# iLoveIMG caps output dimensions; keep every iLoveIMG result
# within this per side.
ILOVEIMG_MAX_SIDE = 4000

ILOVEIMG_SETUP = (
    "This needs the free iLoveIMG API keys — 2,500 credits/month, "
    "no card. Create a free project at developer.iloveimg.com, "
    "then save TWO files in the bot's api/ folder:\n"
    "• api/iloveimg_key.txt — the SECRET key (just the key)\n"
    "• api/iloveimg_public.txt — the PUBLIC key (just the key)\n"
    "Then restart the bot."
)

# In-memory: short id -> {file_id, kind, name}. Menus expire with
# the bot restart; the bot says so instead of failing silently.
_PENDING: dict = {}
_PENDING_MAX = 100

IMG_OPS = {
    "up2": "Upscale 2x",
    "up4": "Upscale 4x",
    "rembg": "Remove background",
    "bgblur": "Background blur",
    "bgbight": "Background brighten",
    "bgdark": "Background darken",
    "bgbw": "Background B&W",
    "strip": "Strip metadata",
}

RES_PRESETS = ["512x512", "800x600", "1024x1024", "1920x1080",
               "50%", "25%"]


# ------------------------------------------------------------------
# iLoveIMG keys + JWT auth
# ------------------------------------------------------------------

def _read_key_token(filename: str) -> str:
    """Read a key file robustly: some Android editors save a UTF-8
    BOM, or the file ends up with a label/extra lines around the
    key — any of which silently breaks auth when the whole file
    is used verbatim. Strip a BOM, then take the longest key-like
    token. Returns '' if the file is missing/unreadable."""
    key_file = key_file_path(filename)
    if not key_file.exists():
        return ""
    try:
        text = key_file.read_text(encoding="utf-8-sig")
    except Exception:
        return ""
    tokens = [t for t in re.split(r"\s+", text) if t]
    keyish = [t for t in tokens
              if len(t) >= 20 and re.fullmatch(r"[A-Za-z0-9_.\-]+", t)]
    if keyish:
        return max(keyish, key=len)
    return tokens[0] if tokens else ""


def _iloveimg_key() -> str:
    key = os.getenv("ILOVEIMG_SECRET_KEY", "").strip()
    if key:
        return key
    return _read_key_token("iloveimg_key.txt")


def _iloveimg_public_key() -> str:
    key = os.getenv("ILOVEIMG_PUBLIC_KEY", "").strip()
    if key:
        return key
    return _read_key_token("iloveimg_public.txt")


def _key_status() -> str:
    """Short, value-free diagnosis of the key setup, for error
    messages. Never includes any key material."""
    secret = bool(_iloveimg_key())
    public = bool(_iloveimg_public_key())
    if secret and public:
        return "both keys found"
    if secret:
        return "secret key found, PUBLIC key missing (api/iloveimg_public.txt)"
    if public:
        return "public key found, SECRET key missing (api/iloveimg_key.txt)"
    return "no iLoveIMG keys found"


def _iloveimg_jwt(public_key: str, secret_key: str) -> str:
    """Build the iLoveAPI JWT (HS256) the official libraries use.
    Stdlib only — no PyJWT needed. Payload matches the official
    iloveimg-python library exactly: iss/aud = api.ilovepdf.com,
    jti = public key, 1h expiry with the library's 5400s clock
    skew allowance. Signed with the secret key."""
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
        "iss": ILOVEIMG_HOST,
        "aud": ILOVEIMG_HOST,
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


def _iloveimg_auth_headers() -> dict:
    """Auth headers for iLoveAPI. JWT (Bearer) when both keys are
    present — the reliable path. Falls back to X-Api-Key with just
    the secret key so a public-key-less setup still tries."""
    secret = _iloveimg_key()
    public = _iloveimg_public_key()
    if secret and public:
        return {"Authorization": "Bearer " + _iloveimg_jwt(public, secret),
                "Accept": "application/json"}
    return {"X-Api-Key": secret}


def _iloveimg_error(r) -> str:
    """Turn an iLoveIMG error response into a clear user message.
    Maps the raw API codes (e.g. Photo_invalid_dimensions) to
    plain language instead of leaking the code."""
    try:
        msg = r.json().get("message", "") or ""
    except ValueError:
        msg = ""
    if r.status_code == 402:
        return ("iLoveIMG credits ran out — the free plan gives "
                "2,500 credits a month.")
    if r.status_code == 429:
        return "iLoveIMG rate limit — wait a bit and try again."
    if r.status_code == 401:
        return ("iLoveIMG rejected the API keys (401). "
                f"({_key_status()}.) Check that api/iloveimg_key.txt "
                "holds the SECRET key and api/iloveimg_public.txt "
                "holds the PUBLIC key from the SAME project at "
                "developer.iloveimg.com, then try again.")
    low = msg.lower()
    if "invalid_dimensions" in low or "invalid dimension" in low:
        return ("iLoveIMG couldn't use that image's size — it was "
                "too big or too small for this tool. Try a smaller "
                "photo, or use /res to shrink it first.")
    return (f"iLoveIMG returned an error ({r.status_code}). "
            f"{msg}".strip())


def _prep_for_iloveimg(data: bytes, factor: int = 1) -> bytes:
    """Pre-scale an image so iLoveIMG accepts it. iLoveIMG rejects
    results over its size limit ("Photo_invalid_dimensions"), so
    for upscale the INPUT is shrunk until factor x input fits
    within ILOVEIMG_MAX_SIDE per side; for other tools the input
    itself is capped at that size. Returns JPEG bytes (or the
    original data if no scaling was needed)."""
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    w, h = img.size
    limit = ILOVEIMG_MAX_SIDE // max(1, factor)
    if max(w, h) <= limit:
        return data
    scale = limit / max(w, h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    small = img.convert("RGB").resize((nw, nh), Image.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _iloveimg_process(tool: str, data: bytes, filename: str,
                      extra: dict) -> bytes:
    """One iLoveIMG task: start -> upload -> process -> download.
    Returns the output file bytes. Raises RuntimeError with a
    clean, user-safe message on failure."""
    import requests
    headers = _iloveimg_auth_headers()
    try:
        r = requests.get(f"{ILOVEIMG_BASE}/start/{tool}",
                         headers=headers, timeout=30)
    except Exception as e:
        raise RuntimeError(
            "iLoveIMG didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 401:
        raise RuntimeError(_iloveimg_error(r))
    if r.status_code != 200:
        raise RuntimeError(
            f"iLoveIMG returned an error ({r.status_code}). Try again.")
    try:
        start = r.json()
        server, task = start["server"], start["task"]
    except (ValueError, KeyError) as e:
        raise RuntimeError(
            "iLoveIMG sent an unexpected reply. Try again.") from e
    try:
        r = requests.post(
            f"https://{server}/v1/upload",
            headers=headers, data={"task": task},
            files={"file": (filename, io.BytesIO(data))}, timeout=120)
        r.raise_for_status()
        server_filename = r.json()["server_filename"]
        body = {"task": task, "tool": tool,
                "files": [{"server_filename": server_filename,
                           "filename": filename}]}
        body.update(extra)
        r = requests.post(f"https://{server}/v1/process",
                          headers=headers, json=body, timeout=180)
        if r.status_code != 200:
            raise RuntimeError(_iloveimg_error(r))
        status = r.json().get("status", "")
        if status not in ("TaskSuccess", "TaskSuccessWithWarnings"):
            raise RuntimeError(
                f"iLoveIMG couldn't process that image ({status}).")
        r = requests.get(f"https://{server}/v1/download/{task}",
                         headers=headers, timeout=180)
        r.raise_for_status()
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"iLoveIMG failed: {e}") from e
    if len(r.content) > MAX_SEND:
        raise RuntimeError(
            "The result is over 50 MB — Telegram bots can't send "
            "files that big.")
    return r.content


# ------------------------------------------------------------------
# Image operations
# ------------------------------------------------------------------

def _mime_of(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "image/jpeg"


def _save(img, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, "JPEG", quality=92)
    elif fmt == "WEBP":
        img.save(buf, "WEBP", quality=92)
    elif fmt == "PNG":
        img.save(buf, "PNG")
    else:
        img.save(buf, fmt)
    return buf.getvalue()


def _upscale(data: bytes, factor: int):
    """Returns (bytes, format, note). AI upscale via iLoveIMG when
    the keys work; if iLoveIMG fails for ANY reason (bad keys, no
    credits, bad dimensions, network) it falls back to Pillow
    interpolation so the user still gets an upscaled image
    instead of an error. The note always says which path ran."""
    from PIL import Image
    ilove_err = ""
    if _iloveimg_key():
        try:
            # Pre-scale so factor x input fits iLoveIMG's limits.
            safe = _prep_for_iloveimg(data, factor=factor)
            out = _iloveimg_process("upscaleimage", safe, "image.png",
                                    {"multiplier": factor})
            fmt = Image.open(io.BytesIO(out)).format or "PNG"
            return out, fmt, f"AI upscale {factor}x (iLoveIMG)"
        except Exception as e:
            ilove_err = str(e)
    img = Image.open(io.BytesIO(data))
    fmt = img.format or "JPEG"
    w, h = img.size
    big = img.resize((w * factor, h * factor), Image.LANCZOS)
    if "401" in ilove_err or "rejected the API keys" in ilove_err:
        why = (f"iLoveIMG rejected the keys. ({_key_status()}.) "
               "Check iloveimg_key.txt (SECRET) + "
               "iloveimg_public.txt (PUBLIC) from the same project.")
    elif "size" in ilove_err.lower() or "dimension" in ilove_err.lower():
        why = "iLoveIMG couldn't use that image's size."
    elif ilove_err:
        why = "iLoveIMG didn't work this time."
    else:
        why = "Add the free iLoveIMG keys for AI quality."
    note = (f"Upscaled {factor}x (basic interpolation — {why})")
    return _save(big.convert("RGB") if fmt == "JPEG" else big, fmt), \
        fmt, note


def _remove_bg(data: bytes):
    """Background removal: iLoveIMG first, rembg (if installed) as
    a local fallback. Only raises if both fail — and the error
    names exactly what to check, INCLUDING the real iLoveIMG
    error (it used to be swallowed silently, so a failed
    remove-bg gave no clue why)."""
    ilove_err = None
    if _iloveimg_key():
        try:
            safe = _prep_for_iloveimg(data)
            out = _iloveimg_process("removebackgroundimage", safe,
                                    "image.png", {})
            return out, "PNG", "Background removed (iLoveIMG, transparent PNG)"
        except Exception as e:
            # Remember it — if rembg also fails, the user sees the
            # real reason instead of a generic "couldn't remove".
            ilove_err = str(e)
    # Local fallback — rembg is optional, may not be installed.
    try:
        import rembg
        from PIL import Image
        out = rembg.remove(Image.open(io.BytesIO(data)))
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue(), "PNG", \
            "Background removed (rembg, transparent PNG)"
    except ImportError:
        pass
    except Exception:
        pass
    if _iloveimg_key():
        detail = f" iLoveIMG said: {ilove_err}" if ilove_err else ""
        raise RuntimeError(
            "iLoveIMG couldn't remove the background."
            f"{detail} ({_key_status()}.) Check api/iloveimg_key.txt "
            "(SECRET) + api/iloveimg_public.txt (PUBLIC) from the "
            "same project — or install rembg for a free local "
            "remove-bg.")
    raise RuntimeError(ILOVEIMG_SETUP)


def _get_mask(data: bytes):
    """Background mask (PIL 'L', 255 = subject) via rembg or
    iLoveIMG remove-bg. Returns (mask, source) or (None, None)."""
    from PIL import Image
    try:
        import rembg
        out = rembg.remove(Image.open(io.BytesIO(data)))
        if out.mode == "RGBA":
            return out.split()[3], "rembg"
    except ImportError:
        pass
    except Exception:
        pass
    if _iloveimg_key():
        try:
            safe = _prep_for_iloveimg(data)
            png = _iloveimg_process("removebackgroundimage", safe,
                                    "image.png", {})
            rgba = Image.open(io.BytesIO(png))
            if rgba.mode == "RGBA":
                return rgba.split()[3], "iLoveIMG"
        except Exception:
            pass
    return None, None


# Background effects (mask-based only).
_BG_EFFECTS = {"bgblur", "bgbight", "bgdark", "bgbw"}


def _bg_effect(data: bytes, effect: str):
    """Returns (bytes, format, note). Mask-based Pillow composite
    when a mask engine exists; otherwise a clean error."""
    from PIL import Image, ImageEnhance, ImageFilter
    img = Image.open(io.BytesIO(data)).convert("RGB")
    mask, source = _get_mask(data)
    if mask is None:
        raise RuntimeError(
            "No background engine is set up. Add the free iLoveIMG "
            "keys (see /img help) or install rembg — background "
            "effects need a mask engine.")
    bg = img.copy()
    if effect == "bgblur":
        bg = bg.filter(ImageFilter.GaussianBlur(18))
    elif effect == "bgbight":
        bg = ImageEnhance.Brightness(bg).enhance(1.6)
    elif effect == "bgdark":
        bg = ImageEnhance.Brightness(bg).enhance(0.45)
    elif effect == "bgbw":
        bg = bg.convert("L").convert("RGB")
    mask = mask.filter(ImageFilter.GaussianBlur(2))
    out = Image.composite(img, bg, mask)
    label = {"bgblur": "Background blurred",
             "bgbight": "Background brightened",
             "bgdark": "Background darkened",
             "bgbw": "Background black & white"}[effect]
    return _save(out, "JPEG"), "JPEG", f"{label} ({source} mask)"


def _strip_metadata(data: bytes):
    """Returns (bytes, format, note)."""
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    fmt = img.format or "JPEG"
    removed = 0
    try:
        removed = len(img.getexif() or {})
    except Exception:
        removed = 0
    out = img.copy()
    buf = io.BytesIO()
    if fmt == "JPEG":
        out.save(buf, "JPEG", quality=95, exif=b"")
    elif fmt == "PNG":
        out.save(buf, "PNG")
    elif fmt == "WEBP":
        out.save(buf, "WEBP", quality=95)
    else:
        out.save(buf, fmt)
    if removed:
        note = f"Metadata stripped — removed {removed} EXIF tag(s)."
    else:
        note = "No EXIF metadata found — saved a clean copy."
    return buf.getvalue(), fmt, note


# ------------------------------------------------------------------
# Resize / compress (local, Pillow + ffmpeg — no API key needed)
# ------------------------------------------------------------------

def _parse_res_spec(text: str):
    """'800x600' -> (800, 600, None); '50%' -> (None, None, 50)."""
    m = re.fullmatch(r"(\d{2,5})x(\d{2,5})", text.strip().lower())
    if m:
        return int(m.group(1)), int(m.group(2)), None
    m = re.fullmatch(r"(\d{1,3})%", text.strip())
    if m and 1 <= int(m.group(1)) <= 100:
        return None, None, int(m.group(1))
    return None


def _resize_image(data: bytes, spec: str):
    """Returns (bytes, format, note, is_gif)."""
    from PIL import Image
    parsed = _parse_res_spec(spec)
    if not parsed:
        raise RuntimeError(
            "Bad size — use WIDTHxHEIGHT like 800x600, or a "
            "percentage like 50%.")
    w, h, pct = parsed
    img = Image.open(io.BytesIO(data))
    fmt = img.format or "JPEG"
    if fmt == "GIF" and getattr(img, "n_frames", 1) > 1:
        return _resize_gif(data, w, h, pct)
    if pct:
        w, h = max(1, img.width * pct // 100), max(1, img.height * pct // 100)
    if w > 4096 or h > 4096:
        raise RuntimeError("That size is too big — max 4096px per side.")
    out = img.resize((w, h), Image.LANCZOS)
    if fmt == "JPEG":
        out = out.convert("RGB")
    return _save(out, fmt), fmt, f"Resized to {w}×{h}", False


def _resize_gif(data: bytes, w, h, pct):
    from PIL import Image
    src = Image.open(io.BytesIO(data))
    if pct:
        w, h = max(1, src.width * pct // 100), max(1, src.height * pct // 100)
    if w > 4096 or h > 4096:
        raise RuntimeError("That size is too big — max 4096px per side.")
    frames, durations = [], []
    try:
        while True:
            frame = src.convert("RGBA").resize((w, h), Image.LANCZOS)
            frames.append(frame)
            durations.append(src.info.get("duration", 100))
            src.seek(src.tell() + 1)
    except EOFError:
        pass
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True,
                   append_images=frames[1:], duration=durations,
                   loop=src.info.get("loop", 0), optimize=True)
    return buf.getvalue(), "GIF", f"Resized GIF to {w}×{h}", True


def _video_dims(path: str):
    """Width/height from ffmpeg's own probe output."""
    ffmpeg = get_ffmpeg_path()
    r = subprocess.run([ffmpeg, "-i", path], capture_output=True,
                       text=True, timeout=30)
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", r.stderr)
    if not m:
        raise RuntimeError("Couldn't read that video's size.")
    return int(m.group(1)), int(m.group(2))


def _resize_video(data: bytes, spec: str, filename: str):
    """Returns (bytes, format, note, is_gif=False). Needs ffmpeg."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "Resizing animations needs ffmpeg, which the bot can't "
            "see on this phone. It works on Railway, where ffmpeg "
            "is installed.")
    parsed = _parse_res_spec(spec)
    if not parsed:
        raise RuntimeError(
            "Bad size — use WIDTHxHEIGHT like 800x600, or a "
            "percentage like 50%.")
    w, h, pct = parsed
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.mp4")
        dst = os.path.join(td, "out.mp4")
        with open(src, "wb") as f:
            f.write(data)
        if pct:
            vw, vh = _video_dims(src)
            w, h = max(2, vw * pct // 100), max(2, vh * pct // 100)
        if w > 4096 or h > 4096:
            raise RuntimeError("That size is too big — max 4096px per side.")
        r = subprocess.run(
            [ffmpeg, "-y", "-i", src, "-vf", f"scale={w}:{h}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "copy", dst],
            capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or not os.path.exists(dst):
            raise RuntimeError("ffmpeg couldn't resize that animation.")
        with open(dst, "rb") as f:
            out = f.read()
    if len(out) > MAX_SEND:
        raise RuntimeError(
            "The resized animation is over 50 MB — Telegram bots "
            "can't send files that big.")
    return out, "MP4", f"Resized animation to {w}×{h}", False


def _run_img_op(op: str, data: bytes):
    if op in ("up2", "up4"):
        return _upscale(data, 2 if op == "up2" else 4)
    if op == "rembg":
        return _remove_bg(data)
    if op in _BG_EFFECTS:
        return _bg_effect(data, op)
    if op == "strip":
        return _strip_metadata(data)
    raise RuntimeError("Unknown operation.")


def _run_res(spec: str, data: bytes, kind: str, filename: str):
    if kind == "anim":
        return _resize_video(data, spec, filename)
    return _resize_image(data, spec)


def _compress_to_kb(data: bytes, target_kb: int) -> bytes:
    """Compress image bytes to a JPEG of at most target_kb KB.
    Binary-searches JPEG quality (best quality that fits) at full
    size, then scales the image down and retries if even the lowest
    quality is too big. Returns the JPEG bytes (best effort — if
    nothing fits, the smallest output produced). Raises
    RuntimeError if Pillow is missing."""
    try:
        from PIL import Image
    except ImportError:
        raise RuntimeError(
            "Pillow is not installed, so I can't compress images.\n\n"
            "In Termux, run this in the Pyroid folder:\n"
            "pkg install python-pillow\n\n"
            "Then restart the bot."
        )
    img = Image.open(io.BytesIO(data))
    # JPEG has no alpha — composite transparency on white.
    if img.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        alpha = img.split()[-1] if img.mode in ("RGBA", "LA") else None
        bg.paste(img, mask=alpha)
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    target = target_kb * 1024
    scale = 1.0
    smallest = None
    while scale >= 0.05:
        w = max(1, int(img.width * scale))
        h = max(1, int(img.height * scale))
        work = img if scale == 1.0 else img.resize((w, h), Image.LANCZOS)
        lo, hi = 5, 95
        best = None
        while lo <= hi:
            mid = (lo + hi) // 2
            buf = io.BytesIO()
            work.save(buf, "JPEG", quality=mid)
            size = buf.tell()
            if smallest is None or size < len(smallest):
                smallest = buf.getvalue()
            if size <= target:
                best = buf.getvalue()
                lo = mid + 1  # try a higher quality that still fits
            else:
                hi = mid - 1
        if best is not None:
            return best
        scale *= 0.7
    return smallest


def _parse_resize_kb(text: str):
    """Parse /resize arg like '100', '100KB', '100kb', '100 kb'.
    Returns the KB int, or None. Clamped to 10..5000 KB."""
    if not text:
        return None
    m = re.match(r"^\s*(\d+)\s*(?:kb|k)?\s*$", text.strip(), re.I)
    if not m:
        return None
    kb = int(m.group(1))
    return max(10, min(5000, kb))


# ------------------------------------------------------------------
# Telegram handlers
# ------------------------------------------------------------------

def _store_pending(file_id: str, kind: str, name: str) -> str:
    pid = secrets.token_hex(4)
    if len(_PENDING) >= _PENDING_MAX:
        _PENDING.pop(next(iter(_PENDING)))
    _PENDING[pid] = {"file_id": file_id, "kind": kind, "name": name}
    return pid


def _replied_file(message):
    """Returns (file_id, kind, name) for the message replied to,
    or None. kind: photo | image | gif | anim."""
    rep = message.reply_to_message
    if not rep:
        return None
    if rep.photo:
        photo = rep.photo[-1]
        if photo.file_size and photo.file_size > MAX_DOWNLOAD:
            raise RuntimeError(
                "That image is over 20 MB — Telegram bots can't "
                "download files that big.")
        return photo.file_id, "photo", "photo.jpg"
    doc = rep.document
    if doc:
        mime = (doc.mime_type or "").lower()
        if doc.file_size and doc.file_size > MAX_DOWNLOAD:
            raise RuntimeError(
                "That file is over 20 MB — Telegram bots can't "
                "download files that big.")
        if mime == "image/gif":
            return doc.file_id, "gif", doc.file_name or "image.gif"
        if mime.startswith("image/"):
            return doc.file_id, "image", doc.file_name or "image.jpg"
    if rep.animation:
        anim = rep.animation
        if anim.file_size and anim.file_size > MAX_DOWNLOAD:
            raise RuntimeError(
                "That animation is over 20 MB — Telegram bots can't "
                "download files that big.")
        return anim.file_id, "anim", anim.file_name or "animation.mp4"
    if rep.sticker and not rep.sticker.is_animated:
        st = rep.sticker
        if st.file_size and st.file_size > MAX_DOWNLOAD:
            raise RuntimeError("That sticker is over 20 MB.")
        return st.file_id, "image", "sticker.webp"
    return None


async def _download_pending(context, entry) -> bytes:
    tg_file = await context.bot.get_file(entry["file_id"])
    data = await tg_file.download_as_bytearray()
    if len(data) > MAX_DOWNLOAD:
        raise RuntimeError(
            "That file is over 20 MB — Telegram bots can't download "
            "files that big.")
    return bytes(data)


async def _send_result(message, data: bytes, fmt: str, note: str,
                       filename: str = "result"):
    if len(data) > MAX_SEND:
        raise RuntimeError(
            "The result is over 50 MB — Telegram bots can't send "
            "files that big.")
    if fmt == "PNG":
        await message.reply_document(document=io.BytesIO(data),
                                     filename="result.png",
                                     caption=f"✅ {note}")
    elif fmt == "GIF":
        await message.reply_animation(animation=io.BytesIO(data),
                                      filename="result.gif",
                                      caption=f"✅ {note}")
    elif fmt == "MP4":
        await message.reply_animation(animation=io.BytesIO(data),
                                      filename="result.mp4",
                                      caption=f"✅ {note}")
    elif fmt == "WEBP":
        await message.reply_document(document=io.BytesIO(data),
                                     filename="result.webp",
                                     caption=f"✅ {note}")
    else:
        await message.reply_photo(photo=io.BytesIO(data),
                                  caption=f"✅ {note}")


def _img_menu(pid: str):
    kb = [
        [InlineKeyboardButton("⬆️ Upscale 2x", callback_data=f"img:up2:{pid}"),
         InlineKeyboardButton("⬆️ Upscale 4x", callback_data=f"img:up4:{pid}")],
        [InlineKeyboardButton("🪄 Remove BG", callback_data=f"img:rembg:{pid}")],
        [InlineKeyboardButton("🖼️ BG Blur", callback_data=f"img:bgblur:{pid}"),
         InlineKeyboardButton("☀️ BG Brighten", callback_data=f"img:bgbight:{pid}")],
        [InlineKeyboardButton("🌑 BG Darken", callback_data=f"img:bgdark:{pid}"),
         InlineKeyboardButton("⚫ BG B&W", callback_data=f"img:bgbw:{pid}")],
        [InlineKeyboardButton("🧹 Strip Metadata", callback_data=f"img:strip:{pid}")],
    ]
    return InlineKeyboardMarkup(kb)


def _res_menu(pid: str):
    rows = []
    for i in range(0, len(RES_PRESETS), 2):
        row = [InlineKeyboardButton(
            p, callback_data=f"res:{p}:{pid}") for p in RES_PRESETS[i:i + 2]]
        rows.append(row)
    return InlineKeyboardMarkup(rows)


async def img_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        found = _replied_file(update.message)
    except RuntimeError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if not found:
        await update.message.reply_text(
            "Reply to a photo or image with /img, then pick an "
            "operation.\n\n"
            "⬆️ Upscale 2x/4x — AI via iLoveIMG (free keys needed), "
            "otherwise basic interpolation.\n"
            "🪄 Remove BG — iLoveIMG, real transparency (free keys "
            "needed).\n"
            "🖼️ BG Blur / Brighten / Darken / B&W — background "
            "only, subject untouched.\n"
            "🧹 Strip Metadata — removes EXIF, works with no key."
        )
        return
    file_id, kind, name = found
    if kind in ("gif", "anim"):
        await update.message.reply_text(
            "That's an animation — /img works on still images. "
            "Use /res to resize it.")
        return
    pid = _store_pending(file_id, kind, name)
    await update.message.reply_text(
        "🖼️ Pick an operation:",
        reply_markup=_img_menu(pid))


async def res_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        found = _replied_file(update.message)
    except RuntimeError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if not found:
        await update.message.reply_text(
            "Reply to an image, GIF or animation with /res.\n\n"
            "Example: /res 800x600\n"
            "Example: /res 50%\n"
            "Or reply with /res alone and pick a preset."
        )
        return
    file_id, kind, name = found
    if context.args:
        spec = context.args[0]
        if not _parse_res_spec(spec):
            await update.message.reply_text(
                "Bad size — use WIDTHxHEIGHT like 800x600, or a "
                "percentage like 50%.")
            return
        status = await update.message.reply_text(f"⏳ Resizing to {spec}…")
        try:
            data = await _download_pending(context, {"file_id": file_id})
            out, fmt, note, _gif = await asyncio.to_thread(
                _run_res, spec, data, kind, name)
            await status.delete()
            await _send_result(update.message, out, fmt, note)
        except Exception as e:
            await status.edit_text(f"❌ {e}")
        return
    pid = _store_pending(file_id, kind, name)
    await update.message.reply_text(
        "📐 Pick a size (or send /res 800x600 for a custom size):",
        reply_markup=_res_menu(pid))


async def img_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = query.data.split(":")
    op, pid = parts[1], parts[2]
    entry = _PENDING.get(pid)
    if not entry:
        await query.answer("That image expired — reply to it again "
                           "with /img.", show_alert=True)
        return
    label = IMG_OPS.get(op, "Working")
    await query.answer(f"{label}…")
    await query.edit_message_text(f"⏳ {label}…")
    try:
        data = await _download_pending(context, entry)
        out, fmt, note = await asyncio.to_thread(_run_img_op, op, data)
        await _send_result(query.message, out, fmt, note)
        await query.edit_message_text(f"✅ {note}")
    except Exception as e:
        await query.edit_message_text(f"❌ {e}")


async def res_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = query.data.split(":")
    spec, pid = parts[1], parts[2]
    entry = _PENDING.get(pid)
    if not entry:
        await query.answer("That image expired — reply to it again "
                           "with /res.", show_alert=True)
        return
    await query.answer(f"Resizing to {spec}…")
    await query.edit_message_text(f"⏳ Resizing to {spec}…")
    try:
        data = await _download_pending(context, entry)
        out, fmt, note, _gif = await asyncio.to_thread(
            _run_res, spec, data, entry["kind"], entry["name"])
        await _send_result(query.message, out, fmt, note)
        await query.edit_message_text(f"✅ {note}")
    except Exception as e:
        await query.edit_message_text(f"❌ {e}")


async def resize_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Photo -> target KB. Reply to a photo (or send a photo with
    /resize as its caption): /resize 100 compresses it to ~100 KB.
    For forms that need a photo under 100 / 200 / 500 KB."""
    target_kb = _parse_resize_kb(context.args[0]) if context.args else None
    if target_kb is None:
        await update.message.reply_text(
            "📏 Resize Photo to KB\n\n"
            "Reply to a photo with /resize <KB> and I'll compress it "
            "to (at most) that size — perfect for forms.\n\n"
            "Example: /resize 100\n"
            "Example: /resize 200\n"
            "Example: /resize 500\n\n"
            "Or send a photo with /resize 100 as its caption.\n"
            "Sizes from 10 KB to 5000 KB."
        )
        return
    try:
        found = _replied_file(update.message)
    except RuntimeError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if not found and update.message.photo:
        photo = update.message.photo[-1]
        if photo.file_size and photo.file_size > MAX_DOWNLOAD:
            await update.message.reply_text(
                "❌ That image is over 20 MB — Telegram bots can't "
                "download files that big.")
            return
        found = (photo.file_id, "photo", "photo.jpg")
    if not found:
        await update.message.reply_text(
            "Reply to a photo with /resize <KB>.\n\n"
            "Example: /resize 100")
        return
    file_id, kind, name = found
    if kind in ("gif", "anim"):
        await update.message.reply_text(
            "❌ /resize works on still photos, not GIFs or animations.\n"
            "Use /res to resize those instead.")
        return
    status = await update.message.reply_text(
        f"⏳ Compressing to {target_kb} KB…")
    try:
        data = await _download_pending(context, {"file_id": file_id})
        orig_kb = len(data) / 1024
        out = await asyncio.to_thread(_compress_to_kb, data, target_kb)
        new_kb = len(out) / 1024
        await status.delete()
        note = (f"📏 {new_kb:.0f} KB (was {orig_kb:.0f} KB)"
                + (" — smallest I could make it" if new_kb > target_kb else ""))
        await _send_result(update.message, out, "JPEG", note)
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("img", img_cmd))
    app.add_handler(CommandHandler("res", res_cmd))
    app.add_handler(CommandHandler("resize", resize_cmd))
    app.add_handler(CallbackQueryHandler(img_callback, pattern=r"^img:"))
    app.add_handler(CallbackQueryHandler(res_callback, pattern=r"^res:"))
