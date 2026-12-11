"""Shared download helpers for Mars Ai Assistant — rewritten from scratch.

Design (simple, phone-first):
- ONE good yt-dlp attempt per quality, not 5 re-downloads from scratch.
  Re-downloading a 16 MB video 5 times on a 0.00 MB/s connection is
  what made every /yt time out. One attempt, with retries *inside*
  yt-dlp (per-fragment retries), is faster and more reliable.
- Video is separate video-only + audio-only streams on YouTube now.
  They must be merged. MP4 merging needs a *working* ffmpeg.
  WebM merging is done natively by yt-dlp, no ffmpeg needed.
  So: ffmpeg that actually runs -> MP4, otherwise -> WebM.
- If video truly fails, YouTube falls back to AUDIO (never a thumbnail).
- No ANSI colour codes are ever sent to Telegram (yt-dlp errors carry
  them; they are stripped here).
- No paid APIs, no cookies, no logins.
"""
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def key_file_path(filename: str) -> Path:
    """Resolve a secret/key file. API keys live in the api/ folder
    (e.g. api/groq_key.txt) to keep the project root clean. This
    checks api/<filename> FIRST, then falls back to <filename> in
    the project root — so keys left in the root still work, and
    nothing breaks while the files are being moved. Returns the
    path to use."""
    base = Path(__file__).resolve().parent.parent
    api_path = base / "api" / filename
    if api_path.exists():
        return api_path
    return base / filename


def github_token():
    """GitHub Personal Access Token, if the user set one up.

    Reads the GITHUB_TOKEN env var first, then api/github_key.txt
    (project-root github_key.txt also works via key_file_path).
    A token is optional but strongly recommended: without one GitHub
    allows only 60 API requests/hour per IP, and on a mobile carrier
    that IP is shared with thousands of people, so it is exhausted
    constantly. With a free token (no scopes needed for public data)
    the limit is 5,000/hour. Returns the token string or None.
    Never log the value."""
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    try:
        p = key_file_path("github_key.txt")
        if p.exists():
            tok = p.read_text(encoding="utf-8").strip()
            if tok:
                return tok
    except Exception:
        pass
    return None


def github_headers():
    """Headers for GitHub API calls: a User-Agent plus an
    Authorization header when a token is set up (see
    github_token())."""
    headers = {"User-Agent": "MarsAI-Bot",
               "Accept": "application/vnd.github+json"}
    tok = github_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def github_rate_limit_message(resp):
    """Friendly text for a GitHub 403 rate-limit response, or None
    if this 403 is not a rate limit. Uses the X-RateLimit-Reset
    header to say when it clears, and tells the user how to fix it
    for good (a free token in api/github_key.txt)."""
    try:
        data = resp.json()
    except Exception:
        data = {}
    msg = str(data.get("message", ""))
    if "rate limit" not in msg.lower():
        return None
    import time as _time
    reset = resp.headers.get("X-RateLimit-Reset")
    when = ""
    if reset:
        try:
            mins = max(1, int((int(reset) - int(_time.time())) / 60))
            when = f" It resets in about {mins} min."
        except Exception:
            pass
    authed = " (with a token)" if github_token() else ""
    return (
        "❌ GitHub's API rate limit is hit for this connection."
        f"{when} GitHub only allows 60 requests/hour per IP without"
        " a key, and a mobile network shares one IP between many"
        " people — so it runs out fast.\n\n"
        "Fix it for good (free, 1 minute, no scopes needed):\n"
        "1. github.com → Settings → Developer settings → "
        "Personal access tokens → Tokens (classic) → Generate new token\n"
        "2. Name it anything, tick NO scopes, Generate\n"
        "3. Paste the token (starts ghp_) into api/github_key.txt "
        "in the bot folder and restart\n"
        f"That raises the limit to 5,000/hour{authed}."
    )

# (chat_id, user_id) keys with an active photo-collection session
# (Pdf / Scanner). media.py skips its photo-details reply while
# one is open, so collecting pages doesn't spam file details.
COLLECTING: set = set()


def set_collecting(key, value: bool):
    if value:
        COLLECTING.add(key)
    else:
        COLLECTING.discard(key)


def is_collecting(key) -> bool:
    return key in COLLECTING


# Pillow can't be pip-installed in VSCodroid: PyPI has no Android
# wheel for Pillow 13.0.0 (checked the file list — zero "android"
# entries) and VSCodroid's own 3.14 wheel index doesn't carry it
# either, so pip falls back to building from source and fails
# with no C compiler. The working route is Termux, which ships
# prebuilt python-pillow. Error paths point here instead of
# showing a raw "No module named 'PIL'".
PIL_MISSING_MSG = (
    "❌ Pillow isn't installed, and pip can't build it here — "
    "there's no prebuilt Pillow wheel for this Python, and "
    "building from source needs a C compiler.\n\n"
    "Fastest fix: run the bot from Termux (edit in VSCodroid, "
    "run in Termux):\n"
    "pkg install python python-pillow python-numpy ffmpeg\n"
    "pip install python-telegram-bot requests yt-dlp "
    "\"qrcode[pil]\" pypdf telethon\n"
    "cd /storage/emulated/0/Pyroid && python main.py\n\n"
    "Tip: /kang on a sticker (not a photo) works right now — "
    "no Pillow needed for that 🙂")


def pil_missing_error(exc) -> bool:
    return isinstance(exc, ImportError) and "PIL" in str(exc)


URL_RE = re.compile(r"https?://[^\s]+")
MAX_SIZE_MB = 50
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

COMMON_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "socket_timeout": 30,
    "retries": 10,
    "fragment_retries": 10,
    "extractor_retries": 3,
    "concurrent_fragment_downloads": 3,
    "nocheckcertificate": True,
    "geo_bypass": True,
    "http_headers": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    },
}

# YouTube's JS challenge needs a JS runtime. Only enable node if it
# actually exists — VSCodroid ships node v24, a plain phone may not.
if shutil.which("node"):
    COMMON_OPTS["js_runtimes"] = {"node": {}}


def clean_error(exc):
    """Strip ANSI colour codes from a yt-dlp error for Telegram."""
    return ANSI_RE.sub("", str(exc)).strip()


def _requests():
    try:
        import requests
        return requests
    except ImportError as e:
        raise RuntimeError("requests is not installed — run: pip install -r requirements.txt") from e


def _yt_dlp():
    try:
        import yt_dlp
        return yt_dlp
    except ImportError as e:
        raise RuntimeError("yt-dlp is not installed — run: pip install -r requirements.txt") from e


def _ffmpeg_works(path):
    """True only if the binary actually runs. An x86_64 ffmpeg binary
    sitting on an ARM phone exists as a file but fails to execute —
    returning it makes every MP4 merge fail."""
    if not path:
        return False
    try:
        r = subprocess.run([path, "-version"], capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def get_ffmpeg_path():
    """ffmpeg that actually runs on this machine, or None.

    Checks, in order:
    1. system ffmpeg on PATH
    2. a file named `ffmpeg` in the project folder (next to main.py)
       — this is the phone fix: download a static ARM64 ffmpeg build
       and put the `ffmpeg` file in the Pyroid folder, restart the bot
    3. the imageio-ffmpeg pip package (often x86_64, unusable on ARM)
    Only a binary that actually runs `ffmpeg -version` is returned."""
    from pathlib import Path

    p = shutil.which("ffmpeg")
    if p and _ffmpeg_works(p):
        return p
    root = Path(__file__).resolve().parent.parent
    candidates = [
        root / "ffmpeg",            # a file named ffmpeg in Pyroid/
        root / "ffmpeg" / "ffmpeg",  # extracted static build: Pyroid/ffmpeg/ffmpeg
        Path.cwd() / "ffmpeg",
        Path.cwd() / "ffmpeg" / "ffmpeg",
        # Termux's ffmpeg, if Termux is installed (Android PIE build)
        Path("/data/data/com.termux/files/usr/bin/ffmpeg"),
    ]
    # Also any extracted folder like ffmpeg-7.1.1-arm64-static/ffmpeg
    candidates.extend(sorted(root.glob("ffmpeg*/ffmpeg")))
    candidates.extend(sorted(Path.cwd().glob("ffmpeg*/ffmpeg")))
    for candidate in candidates:
        if not candidate.is_file():
            continue
        # Files downloaded on Android often lose the execute bit —
        # without it the binary can't run and looks "not installed".
        # The bot runs as the same user, so it can fix that itself.
        if not os.access(candidate, os.X_OK):
            try:
                os.chmod(candidate, 0o755)
            except Exception:
                pass
        if _ffmpeg_works(str(candidate)):
            return str(candidate)
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if _ffmpeg_works(p):
            return p
    except Exception:
        pass
    return None


def _is_login_url(url: str) -> bool:
    """True if a (resolved) URL is a Facebook/Instagram login page —
    i.e. the link redirected to a login wall, so the content needs
    an account to view."""
    low = (url or "").lower()
    if "facebook.com" not in low and "instagram.com" not in low:
        return False
    return ("login.php" in low or "/login" in low or "login/?" in low)


def resolve_url(url: str) -> str:
    try:
        r = _requests().get(url, allow_redirects=True, timeout=15,
                            headers=COMMON_OPTS["http_headers"])
        return r.url or url
    except Exception:
        return url


def get_info(url: str):
    url = resolve_url(url)
    ydl_opts = {**COMMON_OPTS, "skip_download": True}
    with _yt_dlp().YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


def search_youtube_url(query: str) -> str:
    ydl_opts = {**COMMON_OPTS, "skip_download": True, "noplaylist": True}
    with _yt_dlp().YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=False)
        entries = info.get("entries") or []
        if not entries:
            raise ValueError("No results found on YouTube.")
        return entries[0].get("webpage_url") or entries[0].get("url")


def _find_downloaded_file(workdir: str, info, audio_only: bool, ffmpeg_path):
    """yt-dlp sometimes writes a different extension than
    prepare_filename() predicts. Return the actual largest file
    in the workdir, or the predicted path if it exists."""
    try:
        from pathlib import Path
        files = [p for p in Path(workdir).iterdir()
                 if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".json")]
        if files:
            return str(max(files, key=lambda p: p.stat().st_size))
    except Exception:
        pass
    return None


def _download_once(url: str, fmt: str, workdir: str, audio_only: bool, ffmpeg_path,
                   audio_format: str = "mp3"):
    """One yt-dlp download attempt. Returns (filepath, title).

    audio_format: "mp3" (default, 192k) or "flac" (lossless).
    FLAC is only a container here — a YouTube source is lossy, so
    the FLAC file is bigger but sounds the same. True lossless
    needs a lossless source.
    """
    ydl_opts = {
        **COMMON_OPTS,
        "format": fmt,
        "outtmpl": os.path.join(workdir, "%(title)s.%(ext)s"),
    }
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
        ydl_opts["merge_output_format"] = "mp4"
    if audio_only:
        if ffmpeg_path:
            pp = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": audio_format,
            }
            if audio_format == "mp3":
                pp["preferredquality"] = "192"
            # FLAC is lossless — no quality/bitrate setting applies.
            ydl_opts["postprocessors"] = [pp]
        else:
            # No ffmpeg: keep the original audio format (m4a/opus),
            # do not try to convert to MP3 and fail.
            ydl_opts["format"] = "bestaudio/best"
    with _yt_dlp().YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = info.get("title", "video")
        found = _find_downloaded_file(workdir, info, audio_only, ffmpeg_path)
        if found and os.path.exists(found):
            return found, title
        # Fallback to the predicted name.
        filepath = ydl.prepare_filename(info)
        if audio_only and ffmpeg_path:
            from pathlib import Path
            filepath = str(Path(filepath).with_suffix(f".{audio_format}"))
        if os.path.exists(filepath):
            return filepath, title
        raise FileNotFoundError(f"Download finished but no file was found for: {title}")


def _og_image_from_page(url: str):
    """Fetch a page and pull its og:image (photo) + og:description
    (the post caption). Returns (image_url, caption) or (None, '').
    For Facebook, also tries the mobile hosts (m / mbasic), which
    are lighter and sometimes served where www is login-walled.
    Mobile hosts are fetched with a mobile User-Agent — a desktop
    UA on a mobile host is an easy bot tell for Facebook."""
    mobile_ua = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36")
    urls = [(url, COMMON_OPTS["http_headers"])]
    if "facebook.com" in url.lower():
        for host in ("m.facebook.com", "mbasic.facebook.com"):
            mob = re.sub(r"https?://(?:www\.|m\.|mbasic\.)?facebook\.com",
                         f"https://{host}", url, count=1, flags=re.I)
            urls.append((mob, {**COMMON_OPTS["http_headers"],
                               "User-Agent": mobile_ua}))
    for u, headers in urls:
        try:
            r = _requests().get(u, timeout=20, headers=headers)
            if r.status_code != 200 or not r.text:
                continue
            m = re.search(r'property="og:image"\s+content="([^"]+)"', r.text)
            if not m:
                continue
            img = m.group(1).replace("&amp;", "&")
            cap = ""
            md = re.search(r'property="og:description"\s+content="([^"]+)"', r.text)
            if md:
                import html as _html
                cap = _html.unescape(md.group(1).replace("&amp;", "&")).strip()
            return img, cap
        except Exception as e:
            logger.warning("og:image fetch failed for %s: %s", u, clean_error(e))
            continue
    return None, ""


def download_image_fallback(url: str, workdir: str = ""):
    """For image-only links (Facebook image post, Pinterest image pin,
    Instagram image post) with no video format: download the image
    (and its caption) instead of failing.

    Tries, in order:
    1. yt-dlp's thumbnail (works for some image posts).
    2. The page's og:image (the photo) + og:description (the caption).
    The caption is returned as the title, so Telegram shows it.

    NOTE: yt-dlp's extract_info FAILS on Facebook image posts
    ("No video found"), so step 1 must never block step 2 — a
    get_info failure is swallowed and the og:image fetch still runs.
    """
    candidates = []  # (image_url, caption)
    try:
        info = get_info(url)
        if info.get("thumbnail"):
            candidates.append((info["thumbnail"], info.get("title") or ""))
        for t in info.get("thumbnails") or []:
            if isinstance(t, dict) and t.get("url"):
                candidates.append((t["url"], info.get("title") or ""))
        entries = info.get("entries") or []
        if entries and isinstance(entries[0], dict) and entries[0].get("thumbnail"):
            candidates.append((entries[0]["thumbnail"],
                               entries[0].get("title") or info.get("title") or ""))
    except Exception as e:
        # Expected for Facebook image posts (yt-dlp only does video).
        # Fall through to the og:image fetch below.
        logger.warning("Image fallback: get_info failed (%s), trying og:image", clean_error(e))
    if not candidates:
        img, cap = _og_image_from_page(url)
        if img:
            candidates.append((img, cap))
    if not candidates:
        raise ValueError("No video or image found at this link.")
    img_url, title = candidates[-1]
    ext = ".jpg"
    if ".png" in img_url.lower():
        ext = ".png"
    elif ".webp" in img_url.lower():
        ext = ".webp"
    elif ".gif" in img_url.lower():
        ext = ".gif"
    filepath = os.path.join(workdir, f"image{ext}")
    r = _requests().get(img_url, timeout=30, headers=COMMON_OPTS["http_headers"])
    r.raise_for_status()
    with open(filepath, "wb") as f:
        f.write(r.content)
    # title is the caption (og:description / yt-dlp title) — the
    # caller sends it as the Telegram caption.
    return filepath, title or "image"


def _download_pinterest_image(url: str, workdir: str = ""):
    """Download a Pinterest IMAGE pin directly (no yt-dlp).

    yt-dlp only handles Pinterest *videos* — an image pin fails
    with "No video formats found!". Most pins are images, so this
    fetches the pin's image from Pinterest's own widgets API
    (pidgets), which returns the image URLs as JSON.

    Returns (filepath, title) on success, or None to let the
    normal yt-dlp path try (video pins, API down, unknown link).
    """
    import html as _html
    low = (url or "").lower()
    if "pinterest." not in low and "pin.it" not in low and "i.pinimg.com" not in low:
        return None
    try:
        resolved = resolve_url(url)
    except Exception:
        resolved = url
    low = resolved.lower()
    # Direct image link (i.pinimg.com/...) — just download it.
    if "i.pinimg.com" in low:
        img_url = resolved
        title = "Pinterest image"
        r = _requests().get(img_url, timeout=30, headers=COMMON_OPTS["http_headers"])
        r.raise_for_status()
        ext = ".jpg"
        if ".png" in img_url.lower():
            ext = ".png"
        elif ".webp" in img_url.lower():
            ext = ".webp"
        elif ".gif" in img_url.lower():
            ext = ".gif"
        filepath = os.path.join(workdir, f"pinterest{ext}")
        with open(filepath, "wb") as f:
            f.write(r.content)
        return filepath, title
    m = re.search(r"pinterest\.[a-z.]+/pin/(\d+)", low)
    if not m:
        return None
    pin_id = m.group(1)
    try:
        r = _requests().get(
            f"https://widgets.pinterest.com/v3/pidgets/pins/info/?pin_ids={pin_id}",
            timeout=15, headers=COMMON_OPTS["http_headers"])
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        logger.warning("Pinterest pidgets lookup failed: %s", clean_error(e))
        return None
    pins = data.get("data") or []
    if not pins or not isinstance(pins[0], dict):
        return None
    pin = pins[0]
    # Video pins must fall through to yt-dlp. is_video is the main
    # flag, but it is missing/false for some video pins (the bot
    # sent one as a still picture) — a non-empty `videos` field or
    # type == "video" also means video.
    if pin.get("is_video") or pin.get("videos") or pin.get("type") == "video":
        return None  # a video pin — yt-dlp handles those
    images = pin.get("images") or {}
    if not images:
        return None
    # Largest available: original first, then 736x, 564x, else widest.
    best_url = None
    for key in ("orig", "736x", "564x"):
        cand = images.get(key) or {}
        if cand.get("url"):
            best_url = cand["url"]
            break
    if not best_url:
        best = None
        for cand in images.values():
            if isinstance(cand, dict) and cand.get("url"):
                if best is None or (cand.get("width") or 0) > (best.get("width") or 0):
                    best = cand
        best_url = (best or {}).get("url")
    if not best_url:
        return None
    title = _html.unescape(pin.get("title") or pin.get("description") or "Pinterest image")
    title = re.sub(r"\s+", " ", title).strip()[:200] or "Pinterest image"
    ext = ".jpg"
    if ".png" in best_url.lower():
        ext = ".png"
    elif ".webp" in best_url.lower():
        ext = ".webp"
    elif ".gif" in best_url.lower():
        ext = ".gif"
    filepath = os.path.join(workdir, f"pinterest{ext}")
    r = _requests().get(best_url, timeout=30, headers=COMMON_OPTS["http_headers"])
    r.raise_for_status()
    with open(filepath, "wb") as f:
        f.write(r.content)
    return filepath, title


def download_media(url: str, audio_only: bool = False, workdir: str = "", max_height: int = 720,
                   audio_format: str = "mp3"):
    """Download a link (or a YouTube search term).

    audio_format: "mp3" (default) or "flac" for audio_only.
    Returns (filepath, title, audio_fallback):
    - audio_fallback is True only when a video was requested but every
      video attempt failed and the audio was sent instead.
    - Raises the cleaned, real error if nothing works.
    """
    if not URL_RE.search(url):
        url = search_youtube_url(url)
    original_url = url
    url = resolve_url(url)
    is_youtube = "youtu" in url.lower()
    ffmpeg_path = get_ffmpeg_path()

    # Login wall: the link redirected to Facebook/Instagram's login
    # page, so the content needs an account to view. Stories almost
    # always need login (friends-only, gone in 24h). yt-dlp would
    # fail with a confusing "Unsupported URL: ...login.php..." —
    # catch it here instead. First try the image fallback on the
    # ORIGINAL link (a public share link sometimes still serves
    # og:image); if that fails, raise a clear login error.
    if _is_login_url(url):
        try:
            filepath, title = download_image_fallback(original_url, workdir)
            return filepath, title, False
        except Exception:
            pass
        # The login URL carries the original story URL in its `next`
        # param, URL-encoded (%2Fstories%2F) — check both forms.
        low_orig = original_url.lower()
        low_res = url.lower()
        is_story = ("/stories/" in low_orig or "/stories/" in low_res
                    or "%2fstories%2f" in low_orig or "%2fstories%2f" in low_res)
        raise ValueError(
            "This Facebook " + ("story" if is_story else "link") +
            " needs a login to view." +
            (" Stories are usually friends-only and disappear after 24 hours,"
             " so the bot can't open them without a Facebook login." if is_story else "") +
            " The bot does not use Facebook logins or cookies."
            " Send a public post, photo or reel link instead."
        )

    # Pinterest: do NOT grab the image first. The pidgets image
    # lookup cannot reliably tell a video pin from an image pin
    # (is_video is missing/false for some video pins), so it kept
    # sending video pins as still pictures. yt-dlp handles Pinterest
    # videos, so the video attempts below run first; if they all
    # fail (image pin — "No video formats found"), the pidgets
    # image fallback runs after the attempts, before the generic
    # og:image fallback.

    if audio_only:
        filepath, title = _download_once(url, "bestaudio/best", workdir, True, ffmpeg_path,
                                         audio_format=audio_format)
        return filepath, title, False

    # Format attempts, chosen by what this machine can actually do.
    # yt-dlp NEEDS ffmpeg to merge separate video+audio streams —
    # WebM does NOT merge natively, that was a wrong assumption.
    # So with no working ffmpeg, only single-file formats work
    # (YouTube itags 22/18/17: video+audio in one file, no merge).
    # [vcodec!=none][acodec!=none] forces a single file with both.
    if ffmpeg_path:
        attempts = [
            f"bestvideo[height<={max_height}]+bestaudio/best[height<={max_height}]/best",
            "bestvideo[height<=360]+bestaudio/best[height<=360]/worst",
        ]
    else:
        attempts = [
            f"best[height<={max_height}][vcodec!=none][acodec!=none]/"
            f"best[height<=360][vcodec!=none][acodec!=none]/worst",
        ]

    last_error = None
    for fmt in attempts:
        try:
            filepath, title = _download_once(url, fmt, workdir, False, ffmpeg_path)
            if os.path.exists(filepath) and os.path.getsize(filepath) > MAX_SIZE_MB * 1024 * 1024:
                try:
                    os.remove(filepath)
                except Exception:
                    pass
                last_error = ValueError(f"File is over {MAX_SIZE_MB} MB at this quality.")
                continue
            return filepath, title, False
        except Exception as e:
            last_error = e
            logger.warning("Download attempt failed (format=%s): %s", fmt, clean_error(e))
            # Clean the workdir so a partial file from a failed
            # attempt is not mistaken for the next attempt's result.
            try:
                for name in os.listdir(workdir):
                    if name.endswith(".part"):
                        os.remove(os.path.join(workdir, name))
            except Exception:
                pass
            continue

    # Video failed everywhere. YouTube: send the audio instead.
    if is_youtube:
        try:
            filepath, title = _download_once(url, "bestaudio/best", workdir, True, ffmpeg_path)
            return filepath, title, True
        except Exception as e:
            logger.warning("Audio fallback failed: %s", clean_error(e))

    # Pinterest image pins: yt-dlp only does videos, so an image
    # pin fails the video attempts above with "No video formats
    # found". Grab the image via the pidgets API (full resolution).
    # Video pins return None here (is_video / videos / type check),
    # so a video never silently becomes a still picture.
    if "pinterest." in url.lower() or "pin.it" in url.lower() or "i.pinimg.com" in url.lower():
        got = _download_pinterest_image(original_url, workdir)
        if got:
            return got[0], got[1], False

    # Non-YouTube image-only links only: thumbnail/photo fallback.
    # Call it directly — get_info FAILS on Facebook image posts
    # ("No video found"), and a pre-check here would skip the
    # fallback entirely. download_image_fallback handles a
    # get_info failure itself and still tries og:image.
    if not is_youtube:
        try:
            filepath, title = download_image_fallback(url, workdir)
            return filepath, title, False
        except Exception as e:
            logger.warning("Image fallback failed: %s", clean_error(e))

    # Facebook image post where the fallback also failed: Facebook
    # is serving a login page for this post (no og:image to fetch),
    # so say so plainly instead of re-raising yt-dlp's confusing
    # "No video found ... use --cookies..." dump.
    if ("facebook" in (url or "").lower() and last_error
            and "no video found" in clean_error(last_error).lower()):
        raise ValueError(
            "This Facebook post is showing a login page — Facebook "
            "requires a login to view it, so the bot can't get the "
            "photo. The bot does not use Facebook logins or cookies. "
            "Send a public post, photo or reel link instead."
        )

    raise last_error if last_error else RuntimeError("Download failed.")
