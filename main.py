"""
Mars Ai Assistant 🔥 - Telegram Utilities Bot (English)
Modular version: main.py is the entry point only.
Each category lives in its own file under extensions/.

To add a new category, just drop a new file in extensions/ with a
register(app) function — main.py finds and loads it automatically.
No edit to main.py (or any other file) is needed.

Setup for testing:
  1. pip install -r requirements.txt
  2. Get a NEW token from @BotFather (do NOT reuse your downloader bot
     token - one token can only run one bot at a time)
  3. Paste it in the TOKEN line below, or create a token.txt file
     in this folder with just your token inside it, or set the
     TELEGRAM_BOT_TOKEN env var (for Railway etc.)
  4. Run: python main.py

WARNING: Testing only. Do NOT share this file with your token inside,
and do NOT push it to GitHub.
"""
import atexit
import importlib
import logging
import os
import pkgutil
import signal
import sys
import threading
import time
from pathlib import Path

from telegram import BotCommand
from telegram.ext import ApplicationBuilder
from telegram.request import HTTPXRequest

import extensions

# ---- Bot commands (the "/" list + Menu button) -----------------------
# This is what makes Telegram show the command list when a user types
# "/" and the Menu button in the bottom-left corner — exactly like
# the friend's Util Hub bot. Registered with Telegram on every
# startup via setMyCommands (post_init), so it survives restarts.
# Only real, user-facing commands are listed — /ping (diagnostic)
# and /mtstatus (owner-only) are deliberately left out. /tr, /asr
# and /vth are NOT here: the bot has no Translator, Transcriber or
# video-thumbnail-changer (Mars declined those), so they must not
# appear in the list.
BOT_COMMANDS = [
    BotCommand("start", "Start the bot"),
    BotCommand("help", "AI-powered help assistant"),
    BotCommand("id", "Show telegram id"),
    BotCommand("info", "Telegram information lookup"),
    BotCommand("settings", "Manage your preferences"),
    BotCommand("ai", "Chat with AI + web search"),
    BotCommand("aipro", "Ask the Pro AI model"),
    BotCommand("aistatus", "Check AI setup status"),
    BotCommand("aiclear", "Forget this chat's AI history"),
    BotCommand("song", "Download any music from youtube"),
    BotCommand("yt", "Download any video from youtube"),
    BotCommand("yth", "Download YouTube thumbnail"),
    BotCommand("ytag", "Extract YouTube video tags"),
    BotCommand("fake", "Generate a fake identity"),
    BotCommand("ocr", "Extract text from images"),
    BotCommand("tr", "Translate text"),
    BotCommand("pdf", "PDF tools"),
    BotCommand("scan", "Scan documents to PDF"),
    BotCommand("coupon", "Find store coupons"),
    BotCommand("p2p", "Binance P2P USDT rates"),
    BotCommand("swap", "Convert crypto at live rates"),
    BotCommand("mkt", "Crypto market overview"),
    BotCommand("price", "Crypto price ticker"),
    BotCommand("dmn", "Domain WHOIS lookup"),
    BotCommand("style", "Fancy text styles"),
    BotCommand("git", "Download GitHub repository"),
    BotCommand("github", "GitHub user & repo lookup"),
    BotCommand("ip", "IP address lookup"),
    BotCommand("px", "Proxy checker"),
    BotCommand("pron", "English pronunciation"),
    BotCommand("res", "Image & GIF resizer"),
    BotCommand("con", "Universal file converter"),
    BotCommand("convert", "Convert currency & units"),
    BotCommand("qr", "QR Code Generator"),
    BotCommand("q", "Quote Sticker Generator"),
    BotCommand("kang", "Kang stickers to your own pack"),
    BotCommand("pn", "Download Pinterest videos"),
    BotCommand("tik", "Download TikTok videos"),
    BotCommand("ig", "Download Instagram media"),
    BotCommand("tdl", "Download Threads videos"),
    BotCommand("de", "Encode & Decode text"),
    BotCommand("b64e", "Encode text to Base64"),
    BotCommand("b64d", "Decode Base64 text"),
    BotCommand("fb", "Download Facebook videos"),
    BotCommand("li", "Download LinkedIn videos and photos"),
    BotCommand("fbp", "Download Facebook profile photo"),
    BotCommand("time", "World time & calendar"),
    BotCommand("fdl", "File to link"),
    BotCommand("minfo", "Media information"),
    BotCommand("img", "Image toolkit"),
    BotCommand("mail", "Temporary email"),
    BotCommand("mails", "Manage mailboxes"),
    BotCommand("zakat", "Calculate your Zakat in Taka"),
    BotCommand("prayer", "Daily prayer times for any city"),
    BotCommand("weather", "Current weather & forecast for any city"),
    BotCommand("remind", "Set a reminder (voice or text)"),
    BotCommand("task", "Save a task"),
    BotCommand("tasks", "List your open tasks"),
    BotCommand("reminders", "List your upcoming reminders"),
    BotCommand("sports", "Live sports scores & fixtures"),
    BotCommand("live", "Live sports menu"),
    BotCommand("fun", "Jokes, facts, dice, 8-ball & more"),
    BotCommand("games", "Game deals, free games & Epic freebies"),
    BotCommand("space", "Live ISS, people in space & space facts"),
    BotCommand("gen", "Password, username, UUID & more generators"),
    BotCommand("mfs", "bKash, Nagad & Rocket cash-out fees"),
    BotCommand("bkash", "bKash cash-out fee calculator"),
    BotCommand("nagad", "Nagad cash-out fee calculator"),
    BotCommand("rocket", "Rocket cash-out fee calculator"),
    BotCommand("cashout", "Compare all cash-out routes"),
    BotCommand("dl", "Download any media from a link"),
    BotCommand("audio", "Download audio from a video"),
    BotCommand("thumb", "Get a video thumbnail"),
    BotCommand("x", "Download X (Twitter) videos"),
    BotCommand("short", "Shorten a URL"),
    BotCommand("ban", "Ban a user from the group"),
    BotCommand("kick", "Kick a user from the group"),
    BotCommand("mute", "Mute a user"),
    BotCommand("unmute", "Unmute a user"),
    BotCommand("warn", "Warn a user"),
    BotCommand("warns", "Show a user's warnings"),
    BotCommand("purge", "Delete messages in bulk"),
    BotCommand("pin", "Pin a message"),
    BotCommand("rules", "Show group rules"),
    BotCommand("save", "Save a note"),
    BotCommand("notes", "List saved notes"),
    BotCommand("filter", "Add a keyword filter"),
    BotCommand("lock", "Lock a content type"),
    BotCommand("setwelcome", "Set the welcome message"),
    BotCommand("setcaptcha", "Captcha for new members"),
    BotCommand("setflood", "Set antiflood limit"),
    BotCommand("addblacklist", "Blacklist a word"),
    BotCommand("report", "Report a message to admins"),
    BotCommand("afk", "Mark yourself away"),
    BotCommand("approve", "Approve a user"),
    BotCommand("newfed", "Create a federation"),
    BotCommand("fban", "Ban from the whole federation"),
    BotCommand("msettings", "Group management settings"),
    BotCommand("admins", "List group admins"),
    BotCommand("export", "Export group settings"),
]


async def _post_init(app):
    """Register the bot's command list with Telegram on startup.
    This is what shows the Menu button and the "/" command list.
    A failure here must not kill the bot — it just logs a warning."""
    try:
        await app.bot.set_my_commands(BOT_COMMANDS)
        logger.info("Registered %d bot commands with Telegram", len(BOT_COMMANDS))
    except Exception:
        logger.exception("Failed to register bot commands (Menu button may be missing)")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# >>> PASTE YOUR NEW BOT TOKEN HERE FOR TESTING <<<
# Or create a file named api/token.txt (keys live in the api/ folder
# to keep the root clean) with just your token inside it — then you
# never need to paste it again after updates. A token.txt in the
# project root still works as a fallback. Or, for hosting (Railway
# etc.), set TELEGRAM_BOT_TOKEN as an env variable.
TOKEN = "PASTE_YOUR_BOT_TOKEN_HERE"
if TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE":
    TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or TOKEN
    _token_file = Path(__file__).parent / "api" / "token.txt"
    if not _token_file.exists():
        _token_file = Path(__file__).parent / "token.txt"
    if TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE" and _token_file.exists():
        TOKEN = _token_file.read_text(encoding="utf-8").strip()


LOADED_EXTENSIONS = []
FAILED_EXTENSIONS = []


def _parent_pid(pid):
    """Parent PID of `pid` via /proc, or None if it can't be read."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
        # comm sits in parens and may contain spaces; ppid is the
        # 2nd field after the closing paren.
        return int(data.rsplit(")", 1)[1].split()[1])
    except Exception:
        return None


def _is_orphan(pid):
    """True if the process was reparented to init — its terminal /
    Termux session is gone, so it should have died with it."""
    return _parent_pid(pid) == 1


def _acquire_lock():
    """Single-instance lock: one token can only run one bot at a
    time, and two processes polling with the same token fight
    over updates — one gets them, the other gets 409 Conflict
    and goes silent. That looks exactly like "it worked once,
    then /kang stopped responding". If another bot process is
    already running, refuse to start and say so plainly.
    A stale lock (crashed/killed bot) is removed automatically.
    An orphaned bot (its Termux/VSCodroid session is gone) is
    stopped and taken over, so a restart after closing the app
    just works instead of demanding a manual pkill.
    """
    lock = Path(__file__).parent / "bot.lock"
    if lock.exists():
        try:
            pid = int(lock.read_text().strip())
        except Exception:
            pid = None
        if pid:
            alive = False
            try:
                os.kill(pid, 0)
                alive = True
            except Exception:
                alive = False
            if alive:
                # Make sure it is really our bot, not a reused PID.
                try:
                    cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
                    is_ours = b"main.py" in cmd
                except Exception:
                    is_ours = True
                if is_ours:
                    if _is_orphan(pid):
                        print(f"🧹 Old bot (PID {pid}) is orphaned — its "
                              f"Termux/VSCodroid session is gone. "
                              f"Stopping it and taking over...")
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except Exception:
                            pass
                        for _ in range(20):  # up to 2s to exit cleanly
                            try:
                                os.kill(pid, 0)
                            except Exception:
                                break
                            time.sleep(0.1)
                        else:
                            try:
                                os.kill(pid, signal.SIGKILL)
                            except Exception:
                                pass
                    else:
                        print(f"❌ Another bot is already running (PID {pid}).")
                        print("   Stop it first (Ctrl+C in its Termux window),")
                        print("   or kill it with:  pkill -f 'python main.py'")
                        print("   Then start this one again. Only ONE bot")
                        print("   can run with this token at a time.")
                        raise SystemExit(1)
        try:
            lock.unlink()
        except Exception:
            pass
    try:
        lock.write_text(str(os.getpid()))
    except Exception:
        pass
    atexit.register(lambda: lock.unlink(missing_ok=True))


def _watch_parent():
    """Exit when our parent (the shell/terminal) dies, so closing
    Termux/VSCodroid kills the bot instead of leaving an orphan
    behind that blocks the next start. Also exits if we were
    started already-orphaned (parent is init). Runs in a daemon
    thread; it never touches the bot's event loop."""
    parent = os.getppid()
    while True:
        time.sleep(5)
        ppid = os.getppid()
        if ppid != parent or ppid == 1:
            # Reparented (or already orphaned) — our terminal is gone.
            try:
                (Path(__file__).parent / "bot.lock").unlink(missing_ok=True)
            except Exception:
                pass
            os._exit(0)


async def ping_cmd(update, context):
    """Diagnostic: /ping replies in Telegram with what actually loaded.
    If a command is silent, /ping shows whether its extension loaded.
    Also reports whether ffmpeg was found — without it, YouTube
    video can't be merged and /yt can only send audio."""
    from telegram.ext import ContextTypes as _CT  # noqa: F401  (type hint only)
    loaded = ", ".join(LOADED_EXTENSIONS) or "none"
    failed = ", ".join(FAILED_EXTENSIONS) or "none"
    try:
        from extensions.common import get_ffmpeg_path
        ffmpeg = get_ffmpeg_path()
    except Exception:
        ffmpeg = None
    ffmpeg_line = f"ffmpeg: {ffmpeg}" if ffmpeg else "ffmpeg: NOT FOUND (video will fall back to audio)"
    await update.message.reply_text(
        f"🏓 Pong! Bot is alive.\n\nLoaded: {loaded}\nFailed: {failed}\n{ffmpeg_line}\n\n"
        "If an extension is in Failed, run in VSCodroid:\n"
        "pip install -r requirements.txt\nthen restart with: python main.py"
    )


def load_extensions(app):
    """Auto-discover extensions/*.py and register each one that has
    a register(app) function. Modules without register() (e.g.
    common.py) are skipped automatically.

    Order is safe by design: menu first, downloaders LAST (its
    plain-text MessageHandler must not shadow commands), everything
    else alphabetically in between.
    """
    global LOADED_EXTENSIONS, FAILED_EXTENSIONS
    LOADED_EXTENSIONS = []
    FAILED_EXTENSIONS = []
    modules = {}
    for info in pkgutil.iter_modules(extensions.__path__):
        name = info.name
        try:
            mod = importlib.import_module(f"extensions.{name}")
        except Exception:
            logger.exception("Failed to import extensions.%s", name)
            FAILED_EXTENSIONS.append(name)
            continue
        register = getattr(mod, "register", None)
        if callable(register):
            modules[name] = mod

    order = []
    if "menu" in modules:
        order.append("menu")
    order.extend(sorted(n for n in modules if n not in ("menu", "downloaders")))
    if "downloaders" in modules:
        order.append("downloaders")

    for name in order:
        modules[name].register(app)
        logger.info("Loaded extension: %s", name)
    LOADED_EXTENSIONS = order
    # /ping is registered here (not in an extension) so it works
    # even if every other extension fails to load.
    from telegram.ext import CommandHandler
    app.add_handler(CommandHandler("ping", ping_cmd))
    print(f"✅ Loaded extensions: {', '.join(order) or 'none'}")
    if FAILED_EXTENSIONS:
        print(f"⚠️ FAILED extensions (not loaded): {', '.join(FAILED_EXTENSIONS)}")
        print("   Fix: pip install -r requirements.txt, then restart: python main.py")
    return order


async def _on_error(update, context):
    """Log handler errors instead of dumping raw tracebacks."""
    logger.exception("Handler error: %s", context.error)


def main():
    if not TOKEN or TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE":
        raise SystemExit("BOT TOKEN is not set!\nPaste your token in the TOKEN line at the top of main.py")
    # Long timeouts: on a 0.3 MB/s phone connection, uploading a 3-4 MB
    # audio file to Telegram takes ~15s. python-telegram-bot's defaults
    # (5s read/write) time out long before that.
    request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=30.0,
        read_timeout=300.0,
        write_timeout=300.0,
        pool_timeout=60.0,
    )
    app = ApplicationBuilder().token(TOKEN).request(request).post_init(_post_init).build()
    app.add_error_handler(_on_error)
    load_extensions(app)

    _acquire_lock()
    threading.Thread(target=_watch_parent, daemon=True).start()
    try:
        from extensions import sticker as _sticker
        _sver = f"Sticker v{_sticker.VERSION}"
    except Exception:
        _sver = "Sticker version unknown"
    print(f"🤖 Mars Ai Assistant 🔥 is running... Ctrl+C to stop")
    print(f"   {_sver} | {len(LOADED_EXTENSIONS)} extensions loaded")
    if FAILED_EXTENSIONS:
        print(f"   ⚠️ Failed: {', '.join(FAILED_EXTENSIONS)}")
    app.run_polling()


if __name__ == "__main__":
    main()
