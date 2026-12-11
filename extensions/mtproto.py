"""Optional MTProto helper (Telethon) for the flags the Bot API
doesn't expose: Premium, Verified, Scam, Fake — plus a reliable
Data Center straight from the profile photo's dc_id.

The friend's bot is Telethon-based, which is exactly how it knows
those flags. This mirrors that method, but only when the owner
sets it up:

1. Create an app at https://my.telegram.org/apps (free, 2 min)
   -> api_id + api_hash.
2. Save them in api/telegram_api.txt (two lines:
   api_id on line 1, api_hash on line 2) — or set
   TELEGRAM_API_ID / TELEGRAM_API_HASH env vars.
3. pip install telethon, restart the bot.

Without that, fetch_user_flags() returns None and /info falls
back to Bot API values (Verified/Scam/Fake show "—"). The same
setup powers resolve_user(), which /info and /id use to look up
ANY public @username — the Bot API's getChat() only resolves
people who already talked to the bot, so without MTProto a
stranger's @username can't be found at all.

The Telethon client logs in AS THE BOT using the same bot token
(main.py's token.txt / TELEGRAM_BOT_TOKEN). Its session is saved
in telethon.session in the bot folder — never share that file,
it is a login. Both files are gitignored.

Two things that commonly break the setup, both handled here:
- Resolving a user by bare numeric ID fails on a fresh MTProto
  session (the entity isn't cached). So fetch_user_flags() tries
  the @username first (ResolveUsername works for any public
  user), then the numeric ID.
- The credentials file is searched in the working directory AND
  in the project root, so it is found even if the bot was started
  from a different folder.

/mtstatus (owner only) reports the setup state and the last
error, so a broken setup can be diagnosed instead of failing
silently. It never shows the api_hash or the bot token.
"""
import asyncio
import os

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

OWNER_ID = 5371579102

_client = None
_lock = None
_LAST_ERROR = "not tried yet"


def _find_file(name):
    """Look for a file in the working directory, then the project
    root (the folder above extensions/). Checks the api/ folder
    first in each location (api/<name>), then <name> itself, so
    keys moved to api/ are found and keys left in the root still
    work."""
    for base in (os.getcwd(),
                 os.path.dirname(os.path.dirname(
                     os.path.abspath(__file__)))):
        for candidate in (os.path.join(base, "api", name),
                          os.path.join(base, name)):
            if os.path.isfile(candidate):
                return candidate
    return None


def _api_credentials():
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if api_id and api_hash:
        try:
            return int(api_id), api_hash
        except ValueError:
            return None, None
    path = _find_file("telegram_api.txt")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                lines = [l.strip() for l in f if l.strip()]
            if len(lines) >= 2:
                return int(lines[0]), lines[1]
        except Exception:
            pass
    return None, None


def _bot_token():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if token:
        return token
    path = _find_file("token.txt")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return None
    return None


def _telethon_installed():
    try:
        import telethon  # noqa: F401
        return True
    except Exception:
        return False


def available():
    """True when Telethon is installed and credentials exist."""
    if not _telethon_installed():
        return False
    api_id, api_hash = _api_credentials()
    return bool(api_id and api_hash and _bot_token())


def status_text():
    """One-line-per-fact setup report for /mtstatus."""
    global _LAST_ERROR
    lines = []
    lines.append(f"Telethon installed: "
                 f"{'Yes' if _telethon_installed() else 'No'}")
    api_id, api_hash = _api_credentials()
    lines.append(f"Credentials found: "
                 f"{'Yes' if api_id and api_hash else 'No'}")
    if api_id:
        lines.append(f"api_id: {api_id}")
    lines.append(f"Bot token found: "
                 f"{'Yes' if _bot_token() else 'No'}")
    lines.append(f"Client connected: "
                 f"{'Yes' if _client is not None else 'No'}")
    lines.append(f"Last error: {_LAST_ERROR}")
    return "\n".join(lines)


async def _ensure_client():
    global _client, _lock, _LAST_ERROR
    if _client is not None:
        return _client
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _client is not None:
            return _client
        if not _telethon_installed():
            _LAST_ERROR = ("Telethon is not installed in the bot's "
                           "Python — run: .venv/bin/pip install telethon")
            return None
        try:
            from telethon import TelegramClient
        except Exception as e:
            _LAST_ERROR = f"Telethon import failed: {e}"
            return None
        api_id, api_hash = _api_credentials()
        token = _bot_token()
        if not api_id or not api_hash:
            _LAST_ERROR = ("api/telegram_api.txt not found or invalid — "
                           "it needs two lines: api_id, then api_hash")
            return None
        if not token:
            _LAST_ERROR = "Bot token not found (token.txt / env)"
            return None
        try:
            client = TelegramClient("telethon", api_id, api_hash)
            await asyncio.wait_for(
                client.start(bot_token=token), timeout=30)
            _client = client
            _LAST_ERROR = "none"
        except Exception as e:
            _LAST_ERROR = f"MTProto login failed: {e}"
            return None
        # Warm the entity cache so numeric-ID lookups work for
        # users/chats the bot already knows. Best effort only.
        try:
            await asyncio.wait_for(
                _client.get_dialogs(limit=100), timeout=20)
        except Exception:
            pass
        return _client


async def resolve_user(target, username=None):
    """Resolve a user by @username or numeric ID via MTProto.

    This is the ONLY way the bot can look up a stranger: the Bot
    API's getChat() only works for users who already talked to
    the bot (or share a group with it), but MTProto's
    ResolveUsername works for ANY public @username, and a numeric
    ID resolves once the entity is known. Returns a dict with
    id, first_name, last_name, username, premium, verified, bot,
    scam, fake, lang, dc — or None when MTProto isn't set up or
    the user can't be resolved.
    """
    global _LAST_ERROR
    client = await _ensure_client()
    if client is None:
        return None
    attempts = []
    if username:
        attempts.append(username.lstrip("@"))
    attempts.append(target)
    entity = None
    last_exc = None
    for attempt in attempts:
        try:
            entity = await asyncio.wait_for(
                client.get_entity(attempt), timeout=20)
            break
        except Exception as e:
            last_exc = e
            continue
    if entity is None:
        _LAST_ERROR = (f"Could not resolve user {target!r}: "
                       f"{last_exc}")
        return None
    if not hasattr(entity, "premium"):
        _LAST_ERROR = f"Resolved {target!r}, but it is not a user"
        return None
    dc = None
    photo = getattr(entity, "photo", None)
    if photo is not None:
        dc = getattr(photo, "dc_id", None)
        if dc is not None and not 1 <= dc <= 5:
            dc = None
    return {
        "id": getattr(entity, "id", None),
        "first_name": getattr(entity, "first_name", "") or "",
        "last_name": getattr(entity, "last_name", "") or "",
        "username": getattr(entity, "username", None),
        "premium": bool(getattr(entity, "premium", False)),
        "verified": bool(getattr(entity, "verified", False)),
        "bot": bool(getattr(entity, "bot", False)),
        "scam": bool(getattr(entity, "scam", False)),
        "fake": bool(getattr(entity, "fake", False)),
        "lang": getattr(entity, "lang_code", None),
        "dc": dc,
    }


async def fetch_user_flags(target, username=None):
    """Flags for a user via MTProto.

    target: user id (int) or @username. username (without @) is
    tried first when given — resolving a bare numeric ID fails on
    a fresh session because the entity isn't cached, while
    username resolution works for any public user.

    Returns dict(premium, verified, bot, scam, fake, lang, dc)
    or None when MTProto isn't set up or the lookup fails.
    """
    resolved = await resolve_user(target, username=username)
    if resolved is None:
        return None
    return {
        "premium": resolved["premium"],
        "verified": resolved["verified"],
        "bot": resolved["bot"],
        "scam": resolved["scam"],
        "fake": resolved["fake"],
        "lang": resolved["lang"],
        "dc": resolved["dc"],
    }


async def mtstatus_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.message.reply_text(
            "That command is for the bot owner 🙂")
        return
    await update.message.reply_text(
        "🔌 <b>MTProto status</b>\n\n" + status_text(),
        parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("mtstatus", mtstatus_cmd))
