"""Voice -> Task -> Reminder (Groq free plan).

Flow (ChatGPT's top pick, Mars approved):
- Send a voice message: "Friday 8pm submit assignment" ->
  Whisper transcribes it -> one small AI call extracts the
  task + deadline -> the bot shows task + time -> tap Confirm
  -> reminder is set.
- /remind <when> <task> does the same from text.
- /task <text> saves a plain task (no reminder).
- /tasks lists your tasks, /reminders lists upcoming reminders.
- At the due time the bot sends the reminder with
  Done / Snooze 10m / Snooze 1h buttons.

Groq usage (quota-friendly):
- Whisper: whisper-large-v3-turbo has its OWN audio quota,
  separate from the text models.
- Extraction: one gpt-oss-20b call (simple structured
  extraction), 120b only as fallback. The chat AI is NOT
  touched — it stays frozen at 120b-first for accuracy.
- Buttons/slash commands run straight in code, so no extra
  Groq call is spent deciding what to do.

Storage & scheduling:
- Reminders live in reminders.json beside main.py, so they
  survive a restart. On startup, pending reminders are
  rescheduled; ones whose time passed while the bot was down
  are delivered at once as "missed".
- Scheduling is asyncio (no APScheduler installed), same as
  management.py's captcha timer.

Honest limit:
- A reminder only fires if the bot is running at the due
  time. If Termux is closed, it can't deliver — it will be
  sent as "missed" on the next startup.
"""
import asyncio
import html
import io
import json
import re
import secrets
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from extensions.ai import _groq_key, ask_groq_models

DH = ZoneInfo("Asia/Dhaka")
WHISPER_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
WHISPER_MODEL = "whisper-large-v3-turbo"
# Simple extraction: 20b first (quota-friendly), 120b fallback.
EXTRACT_MODELS = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
MAX_VOICE_MB = 25  # Groq Whisper file limit

_STATE_FILE = Path(__file__).resolve().parent.parent / "reminders.json"
MAX_ITEMS = 200
MAX_PENDING = 30

_APP = None  # set in register()
_TASKS = {}  # reminder id -> asyncio.Task

# id -> {"user_id","chat_id","text","due" (iso|None),"source"}
_PENDING: dict = {}


def _state():
    try:
        return json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"items": []}


def _save_state(state):
    try:
        _STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=1),
            encoding="utf-8")
    except Exception:
        pass


def _new_id() -> str:
    return secrets.token_hex(4)


def _parse_due(s):
    """Parse a due string — ISO ("2026-12-09T10:32:48+06:00",
    what _save_item stores) or "YYYY-MM-DD HH:MM" (what the AI
    returns) — into an aware datetime (Asia/Dhaka), or None."""
    if not s:
        return None
    s = str(s).strip()
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=DH)
    return dt.astimezone(DH)


def _fmt_due(dt):
    return dt.strftime("%a %d %b, %I:%M %p")


# ---- Groq Whisper (audio quota, separate from text) ----

def _transcribe(path: str, api_key: str) -> str:
    """Send an audio file to Groq Whisper; return the transcript."""
    with open(path, "rb") as f:
        files = {"file": (Path(path).name, f, "audio/ogg")}
        data = {"model": WHISPER_MODEL, "response_format": "json"}
        r = requests.post(
            WHISPER_URL, files=files, data=data,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"Whisper returned {r.status_code}: "
                           f"{r.text[:200]}")
    return (r.json() or {}).get("text", "").strip()


# ---- AI extraction (task + deadline) ----

EXTRACT_SYSTEM = (
    "You extract a task and its deadline from a message. The user "
    "speaks English, Banglish (Bangla in Latin letters), or Bangla "
    "script. Reply with ONLY a JSON object, no other text:\n"
    '{"task": "<the thing to do, in the user\'s language>", '
    '"due": "YYYY-MM-DD HH:MM" or null}\n'
    "Rules:\n"
    "- \"due\" is in Asia/Dhaka time, 24-hour format.\n"
    "- Resolve relative dates from the current time given. "
    "\"tomorrow\" = next day, \"Friday\" = the coming Friday, "
    "\"kal\" = tomorrow, \"raat 9ta\" = 21:00, \"shokal\" = morning, "
    "\"porer soptaho\" = next week, etc.\n"
    "- If the time is in the past, assume the NEXT occurrence.\n"
    "- If no time or deadline is mentioned, \"due\" is null.\n"
    "- Keep \"task\" short and clear, in the user's language.\n"
    "- If the message is not a task at all, both are null."
)


def _extract_task_time(text: str, api_key: str):
    """Return (task or None, due datetime or None)."""
    now = datetime.now(DH)
    prompt = (
        f"Current time in Dhaka: {now.strftime('%Y-%m-%d %H:%M')} "
        f"({now.strftime('%A')}).\n"
        f"Message: \"{text}\""
    )
    answer, _model = ask_groq_models(
        prompt, EXTRACT_MODELS, api_key,
        system_instruction=EXTRACT_SYSTEM)
    m = re.search(r"\{.*\}", answer, re.DOTALL)
    if not m:
        return text.strip() or None, None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return text.strip() or None, None
    task = (obj.get("task") or "").strip() or None
    due = _parse_due(obj.get("due"))
    if due is not None and due <= now:
        # Nudge into the future (AI was told to, but be safe).
        due = due + timedelta(days=1)
    return task, due


# ---- Scheduler ----
# NOTE (2026-12-09): asyncio.create_task() did NOT fire on the
# phone — a reminder set for 10:50 AM never arrived even though
# the bot was running. Root cause not proven, but PTB's own
# Application.create_task() is the supported way to spawn
# background work (it tracks the task and routes errors to
# process_error), so use that. Plus a sweep: every incoming
# message also delivers any overdue reminders, so even if a
# background task is ever lost, the next message the user sends
# delivers it.
# NOTE 2 (2026-12-09, startup crash): _reschedule_all() must
# NEVER run from register() — register() is called synchronously
# by main.py before run_polling(), with no event loop, so
# creating any task there raises "RuntimeError: no running event
# loop". load_extensions() doesn't guard register(), so that
# kills the whole bot at startup whenever reminders.json holds
# a pending item (verified in VM with the missed 10:50 item:
# register() raised and 0 handlers were added). Rescheduling
# now happens in post_init (loop running) + the sweep re-arms
# future reminders on every message. _schedule() is also
# guarded so a scheduling failure can never crash a handler.

def _log(msg):
    print(f"[reminders] {msg}", flush=True)


def _create_task(coro):
    """Schedule a coroutine the PTB way. Falls back to plain
    asyncio if the app isn't available (tests)."""
    if _APP is not None:
        return _APP.create_task(coro)
    return asyncio.create_task(coro)


def _schedule(item):
    """Create the background task that delivers this reminder.

    Only ever call this from async code (a handler, post_init, or
    the sweep) — creating a task needs a running event loop.
    A failure here must never crash the caller: the item stays
    saved, and the sweep delivers it once it is overdue.
    """
    rid = item["id"]
    old = _TASKS.pop(rid, None)
    if old is not None:
        old.cancel()
    if item.get("done") or item.get("fired"):
        return
    due = _parse_due(item.get("due"))
    if due is None:
        return
    now = datetime.now(DH)
    delay = max(0.0, (due - now).total_seconds())
    _log(f"schedule {rid} '{item['text'][:30]}' in {delay:.0f}s "
         f"(due {_fmt_due(due)})")
    try:
        _TASKS[rid] = _create_task(_wait_and_deliver(item, delay))
    except RuntimeError as e:
        # No running event loop (e.g. called at import/register
        # time). The sweep will deliver this once it is overdue.
        _log(f"schedule FAILED for {rid} ({e}) — sweep will cover it")


async def _wait_and_deliver(item, delay):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        _log(f"cancelled {item['id']}")
        return
    await _deliver(item, missed=False)


async def _deliver(item, missed=False):
    """Send the reminder message; mark it fired (only after a
    successful send, so a failed send can be retried by the
    sweep)."""
    if _APP is None:
        _log("deliver: no app")
        return
    rid = item["id"]
    state = _state()
    cur = next((x for x in state["items"] if x["id"] == rid), None)
    if cur is None:
        _log(f"deliver: {rid} not in state")
        return
    if cur.get("done") or cur.get("fired"):
        _log(f"deliver: {rid} already done/fired")
        return
    head = ("⏰ <b>Missed reminder</b> — this was due while the bot "
            "was off." if missed else "⏰ <b>Reminder</b>")
    text = (f"{head}\n\n{html.escape(item['text'])}\n\n"
            f"<i>Due {_fmt_due(_parse_due(item['due']))}</i>")
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Done", callback_data=f"rem:done:{rid}"),
        InlineKeyboardButton("😴 Snooze 10m",
                             callback_data=f"rem:snooze:{rid}"),
        InlineKeyboardButton("😴 Snooze 1h",
                             callback_data=f"rem:snooze1h:{rid}"),
    ]])
    try:
        await _APP.bot.send_message(
            chat_id=item["chat_id"], text=text,
            parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        _log(f"deliver: send failed for {rid}: {e}")
        return
    cur["fired"] = True
    _save_state(state)
    item["fired"] = True
    _log(f"delivered {rid} '{item['text'][:30]}'")


async def _sweep_overdue():
    """Deliver any reminder whose time has passed and hasn't
    fired. Runs on every incoming message, so a lost background
    task can't silently swallow a reminder."""
    state = _state()
    now = datetime.now(DH)
    for item in list(state["items"]):
        if item.get("done") or item.get("fired") or not item.get("due"):
            continue
        due = _parse_due(item.get("due"))
        if due is not None and due <= now:
            _log(f"sweep: delivering overdue {item['id']}")
            await _deliver(item, missed=False)


def _reschedule_all():
    """On startup (from post_init, where a loop IS running):
    reschedule pending reminders; deliver missed ones at once.
    Never call this synchronously from register() — creating a
    task with no running event loop raises RuntimeError, and
    register() is called by main.py's load_extensions() BEFORE
    run_polling(), so that crash would kill the whole bot at
    startup (nothing would load, polling would never start).
    One bad item must never kill the rest either."""
    state = _state()
    now = datetime.now(DH)
    for item in state["items"]:
        if item.get("done") or item.get("fired") or not item.get("due"):
            continue
        due = _parse_due(item.get("due"))
        if due is None:
            continue
        try:
            if due <= now:
                _create_task(_deliver(item, missed=True))
            else:
                _schedule(item)
        except RuntimeError as e:
            _log(f"reschedule FAILED for {item['id']} ({e}) — "
                 "sweep will cover it")


def _ensure_scheduled():
    """Re-arm any pending future reminder that has no live task
    (e.g. the bot restarted, or a task was lost mid-run). Called
    from the sweep, which always runs inside a handler — a loop
    IS running there, so creating tasks is safe."""
    state = _state()
    for item in state["items"]:
        if item.get("done") or item.get("fired") or not item.get("due"):
            continue
        due = _parse_due(item.get("due"))
        if due is None or due <= datetime.now(DH):
            continue
        task = _TASKS.get(item["id"])
        if task is None or task.done():
            _schedule(item)


# ---- Pending confirm flow ----

def _store_pending(user_id, chat_id, text, due, source) -> str:
    if len(_PENDING) >= MAX_PENDING:
        _PENDING.pop(next(iter(_PENDING)))
    pid = _new_id()
    _PENDING[pid] = {
        "user_id": user_id, "chat_id": chat_id, "text": text,
        "due": due.isoformat() if due else None, "source": source}
    return pid


def _confirm_text(text, due):
    t = f"📝 <b>Task:</b> {html.escape(text)}"
    if due:
        t += f"\n⏰ <b>When:</b> {_fmt_due(due)}"
    else:
        t += ("\n⏰ <b>When:</b> <i>No time found</i>\n"
              "Tap 💾 Save to keep it as a task, or /remind to set a time.")
    return t


def _confirm_keyboard(pid, has_due):
    rows = []
    if has_due:
        rows.append([InlineKeyboardButton(
            "✅ Confirm & Set Reminder",
            callback_data=f"rem:confirm:{pid}")])
    rows.append([InlineKeyboardButton(
        "💾 Save as Task", callback_data=f"rem:save:{pid}")])
    rows.append([InlineKeyboardButton(
        "❌ Cancel", callback_data=f"rem:cancel:{pid}")])
    return InlineKeyboardMarkup(rows)


def _save_item(user_id, chat_id, text, due, source):
    state = _state()
    if len(state["items"]) >= MAX_ITEMS:
        state["items"] = state["items"][-(MAX_ITEMS - 1):]
    item = {
        "id": _new_id(), "user_id": user_id, "chat_id": chat_id,
        "text": text, "due": due.isoformat() if due else None,
        "created": datetime.now(DH).isoformat(),
        "done": False, "fired": False, "snoozed": 0, "source": source}
    state["items"].append(item)
    _save_state(state)
    return item


# ---- Handlers ----

async def voice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    voice = msg.voice
    if voice is None:
        return
    api_key = _groq_key()
    if not api_key:
        await msg.reply_text(
            "❌ Voice reminders need a Groq key.\n\n"
            "Get one free at https://console.groq.com/keys and save it "
            "in api/groq_key.txt (just the key, nothing else), "
            "then restart the bot.")
        return
    size = getattr(voice, "file_size", 0) or 0
    if size > MAX_VOICE_MB * 1024 * 1024:
        await msg.reply_text(
            f"❌ That audio is over {MAX_VOICE_MB} MB — Groq Whisper "
            "won't take it. Send a shorter voice note.")
        return
    status = await msg.reply_text("🎙️ Listening...")
    tmp = None
    try:
        f = await voice.get_file()
        suffix = ".ogg"
        with tempfile.NamedTemporaryFile(
                suffix=suffix, delete=False) as tf:
            tmp = tf.name
        await f.download_to_drive(tmp)
        try:
            text = await asyncio.to_thread(_transcribe, tmp, api_key)
        except RuntimeError as e:
            # Groq may reject the container; convert with ffmpeg
            # and retry once (Termux has ffmpeg).
            import shutil
            import subprocess
            if not shutil.which("ffmpeg"):
                raise
            mp3 = tmp + ".mp3"
            # Blocking ffmpeg (up to 60s) — run off the event loop
            # or the whole bot freezes while it converts.
            await asyncio.to_thread(
                subprocess.run,
                ["ffmpeg", "-y", "-i", tmp, "-codec:a", "libmp3lame",
                 "-q:a", "4", mp3],
                capture_output=True, timeout=60, check=True)
            text = await asyncio.to_thread(_transcribe, mp3, api_key)
            try:
                Path(mp3).unlink(missing_ok=True)
            except Exception:
                pass
        if not text:
            await status.edit_text(
                "❌ I couldn't hear anything in that voice note. "
                "Try again, a bit louder.")
            return
        task, due = await asyncio.to_thread(
            _extract_task_time, text, api_key)
        if not task:
            await status.edit_text(
                f"🎙️ I heard: <i>{html.escape(text)}</i>\n\n"
                "That doesn't sound like a task. Try a voice note like "
                "\"Friday 8pm submit assignment\".",
                parse_mode="HTML")
            return
        pid = _store_pending(
            update.effective_user.id, update.effective_chat.id,
            task, due, "voice")
        await status.edit_text(
            f"🎙️ I heard: <i>{html.escape(text)}</i>\n\n"
            + _confirm_text(task, due),
            parse_mode="HTML",
            reply_markup=_confirm_keyboard(pid, due is not None))
    except Exception as e:
        await status.edit_text(f"❌ Voice reminder failed: {e}")
    finally:
        if tmp:
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:
                pass


async def remind_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /remind <when> <task>\n"
            "Example: /remind tomorrow 9pm study CPC\n"
            "Example: /remind friday 8pm submit assignment\n\n"
            "Or just send a voice note — I'll figure out the task "
            "and time from it.")
        return
    api_key = _groq_key()
    if not api_key:
        await update.message.reply_text(
            "❌ Reminders need a Groq key to read the time.\n\n"
            "Get one free at https://console.groq.com/keys and save it "
            "in api/groq_key.txt, then restart the bot.")
        return
    raw = " ".join(context.args).strip()
    status = await update.message.reply_text("⏰ Reading the time...")
    try:
        task, due = await asyncio.to_thread(
            _extract_task_time, raw, api_key)
    except Exception as e:
        await status.edit_text(f"❌ Couldn't read that: {e}")
        return
    if not task:
        await status.edit_text(
            "❌ That doesn't sound like a task. Try:\n"
            "/remind tomorrow 9pm study CPC")
        return
    pid = _store_pending(
        update.effective_user.id, update.effective_chat.id,
        task, due, "text")
    await status.edit_text(
        _confirm_text(task, due), parse_mode="HTML",
        reply_markup=_confirm_keyboard(pid, due is not None))


async def task_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /task <text>\nExample: /task buy Constitutional Law book")
        return
    text = " ".join(context.args).strip()
    item = _save_item(
        update.effective_user.id, update.effective_chat.id,
        text, None, "text")
    await update.message.reply_text(
        f"💾 Task saved:\n{html.escape(text)}\n\n"
        "See them with /tasks. Set a time with /remind.",
        parse_mode="HTML")


async def tasks_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    items = [x for x in _state()["items"]
             if x.get("user_id") == uid and not x.get("done")]
    if not items:
        await update.message.reply_text(
            "📝 No open tasks.\n\nSend a voice note or use /remind "
            "or /task to add one.")
        return
    lines = ["📝 <b>Your tasks</b>", ""]
    rows = []
    for x in items[-15:]:
        due = _parse_due(x.get("due"))
        when = f" — {_fmt_due(due)}" if due else ""
        lines.append(f"• {html.escape(x['text'])}{when}")
        rows.append([InlineKeyboardButton(
            f"✅ Done: {x['text'][:30]}",
            callback_data=f"rem:done:{x['id']}")])
    await update.message.reply_text(
        "\n".join(lines), parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(rows) if rows else None)


async def reminders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    now = datetime.now(DH)
    items = [x for x in _state()["items"]
             if x.get("user_id") == uid and not x.get("done")
             and x.get("due")]
    items = [x for x in items if _parse_due(x.get("due")) is not None]
    if not items:
        await update.message.reply_text(
            "⏰ No upcoming reminders.\n\n"
            "Send a voice note or use /remind to set one.")
        return
    items.sort(key=lambda x: x["due"])
    lines = ["⏰ <b>Your reminders</b>", ""]
    rows = []
    for x in items[:15]:
        due = _parse_due(x["due"])
        tag = " (missed)" if due <= now and not x.get("fired") else ""
        lines.append(f"• {html.escape(x['text'])} — {_fmt_due(due)}{tag}")
        rows.append([InlineKeyboardButton(
            f"✅ Done: {x['text'][:30]}",
            callback_data=f"rem:done:{x['id']}")])
    await update.message.reply_text(
        "\n".join(lines), parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(rows) if rows else None)


async def rem_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    if len(parts) < 3:
        return
    action, rid = parts[1], parts[2]
    try:
        await q.answer()
    except Exception:
        pass

    if action in ("confirm", "save", "cancel"):
        pend = _PENDING.get(rid)
        if not pend:
            try:
                await q.answer("This one expired — send it again.")
            except Exception:
                pass
            return
        if action == "cancel":
            _PENDING.pop(rid, None)
            try:
                await q.edit_message_text("❌ Cancelled.")
            except Exception:
                pass
            return
        due = _parse_due(pend.get("due")) if action == "confirm" else None
        item = _save_item(
            pend["user_id"], pend["chat_id"], pend["text"], due,
            pend["source"])
        _PENDING.pop(rid, None)
        if due:
            _schedule(item)
            msg = (f"✅ Reminder set!\n\n"
                   f"📝 {html.escape(item['text'])}\n"
                   f"⏰ {_fmt_due(due)}\n\n"
                   f"<i>I'll remind you here. (It only fires if the "
                   f"bot is running at that time.)</i>")
        else:
            msg = (f"💾 Task saved:\n{html.escape(item['text'])}\n\n"
                   f"Set a time with /remind, or see /tasks.")
        try:
            await q.edit_message_text(msg, parse_mode="HTML")
        except Exception:
            pass
        return

    # done / snooze act on a saved item.
    state = _state()
    item = next((x for x in state["items"] if x["id"] == rid), None)
    if not item:
        try:
            await q.answer("That reminder is gone.")
        except Exception:
            pass
        return
    if action == "done":
        item["done"] = True
        _save_state(state)
        old = _TASKS.pop(rid, None)
        if old is not None:
            old.cancel()
        try:
            await q.edit_message_text(
                f"✅ Done: {html.escape(item['text'])}", parse_mode="HTML")
        except Exception:
            pass
        return
    if action in ("snooze", "snooze1h"):
        mins = 10 if action == "snooze" else 60
        new_due = datetime.now(DH) + timedelta(minutes=mins)
        item["due"] = new_due.isoformat()
        item["fired"] = False
        item["snoozed"] = item.get("snoozed", 0) + 1
        _save_state(state)
        _schedule(item)
        try:
            await q.edit_message_text(
                f"😴 Snoozed {mins}m: {html.escape(item['text'])}\n"
                f"⏰ New time: {_fmt_due(new_due)}",
                parse_mode="HTML")
        except Exception:
            pass


async def sweep_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Safety net: every incoming message also delivers any
    overdue reminder, so a lost background task can't silently
    swallow one. Never consumes the message."""
    try:
        _ensure_scheduled()
        await _sweep_overdue()
    except Exception as e:
        _log(f"sweep error: {e}")


def register(app):
    global _APP
    _APP = app
    # Rescheduling MUST wait for post_init: register() runs
    # synchronously from main.py before run_polling(), when there
    # is no event loop yet. Creating tasks here raises
    # "RuntimeError: no running event loop" — and since
    # load_extensions() doesn't guard register(), that would
    # crash the whole bot at startup whenever reminders.json
    # holds a pending item (exactly Mars's state right now: the
    # missed 10:50 AM reminder). So wrap post_init instead: it
    # runs inside run_polling with a loop, after the previous
    # post_init (setMyCommands) has run.
    prev_post_init = getattr(app, "post_init", None)

    async def _post_init_with_reminders(application):
        if prev_post_init is not None:
            await prev_post_init(application)
        try:
            _reschedule_all()
        except Exception as e:
            _log(f"post_init reschedule error: {e}")

    app.post_init = _post_init_with_reminders
    app.add_handler(MessageHandler(
        filters.VOICE, voice_handler), group=0)
    app.add_handler(CommandHandler("remind", remind_cmd))
    app.add_handler(CommandHandler("task", task_cmd))
    app.add_handler(CommandHandler("tasks", tasks_cmd))
    app.add_handler(CommandHandler("reminders", reminders_cmd))
    app.add_handler(CallbackQueryHandler(
        rem_callback, pattern="^rem:"))
    # Sweep: runs on every message, delivers overdue reminders.
    app.add_handler(MessageHandler(filters.ALL, sweep_handler),
                    group=1)
