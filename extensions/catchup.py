"""Group summary (/summary) — "what did I miss?"

The Bot API cannot fetch chat history, so this extension COLLECTS
messages as they arrive and summarizes them on demand with Groq.

Collector: a passive MessageHandler in group 1 (filters.ChatType.GROUPS
+ TEXT/Caption). It records group text messages and media captions,
skips commands, and NEVER raises ApplicationHandlerStop — it is a
pure observer. Group 1 is deliberate: if management (group 0) stops
or deletes a message, group 1 never runs, so deleted messages are
never recorded.

Storage: catchup.json beside main.py (same pattern as reminders.json).
{str(chat_id): {"messages": [...], "summary": {...} | None}}
Each message: {"id", "user", "text" (max 300 chars), "time" (ISO)}.
Only the last 200 messages per chat are kept.

/summary: in a group with >= 5 stored messages, returns a Groq
summary ("What was discussed" + "Decisions made") plus links to the
3-5 key messages. The summary is CACHED per message list — a second
/summary with no new messages returns the cache and uses 0 Groq
calls; a new message invalidates it. The summarizer uses the frozen
Groq setup (ask_groq_models + GROQ_MODELS from extensions.ai);
this file never touches ai.py.

/summary is handler-only — BOT_COMMANDS is at Telegram's 100 limit,
so it is not listed; it is discovered via the menu. /catchup is kept
as a hidden alias for the same command.
"""

import asyncio
import html
import json
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram.ext import CommandHandler, MessageHandler, filters

from extensions.ai import GROQ_MODELS, ask_groq_models
from extensions.common import key_file_path

_STATE_FILE = Path(__file__).resolve().parent.parent / "catchup.json"

MAX_MESSAGES = 200   # messages stored per chat
MAX_TEXT = 300       # chars stored per message
MIN_MESSAGES = 5     # need at least this many to summarize
PROMPT_BUDGET = 12000  # max total message-text chars sent to Groq
KEY_SNIPPET = 60     # chars shown per key message

_DHAKA = ZoneInfo("Asia/Dhaka")

SUMMARIZER_INSTRUCTION = (
    "You are a group-chat summarizer. Summarize ONLY what is in the "
    "messages below — do not invent, guess, or add anything not present "
    "in them.\n"
    "Write in the same language as the messages (Bangla if the messages "
    "are mostly Bangla, English if mostly English).\n"
    "Use exactly two sections, with plain text and • bullets "
    "(no Markdown, no bold/italic markup):\n"
    "What was discussed\n"
    "Decisions made (short bullets; if there are no clear decisions, "
    "write 'No clear decisions')\n"
    "End with a LAST line exactly in this format:\n"
    "KEY MESSAGES: <comma-separated numbers of the 3-5 most important "
    "messages, e.g. 12, 45, 78>"
)

_KEY_RE = re.compile(r"KEY MESSAGES:\s*([0-9,\s]+)", re.IGNORECASE)


def _load_store() -> dict:
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_store(store: dict) -> None:
    try:
        _STATE_FILE.write_text(
            json.dumps(store, ensure_ascii=False, indent=1),
            encoding="utf-8")
    except Exception:
        pass


_STORE: dict = _load_store()


def _chat_data(chat_id: int) -> dict:
    """Get (creating if needed) the store entry for a chat."""
    key = str(chat_id)
    entry = _STORE.get(key)
    if not isinstance(entry, dict):
        entry = {"messages": [], "summary": None}
        _STORE[key] = entry
    if not isinstance(entry.get("messages"), list):
        entry["messages"] = []
    return entry


def _get_groq_key():
    """Groq key from env, else api/groq_key.txt (or root fallback).
    Returns None when not set up."""
    key = (os.getenv("GROQ_API_KEY") or "").strip()
    if key:
        return key
    try:
        key = key_file_path("groq_key.txt").read_text(
            encoding="utf-8").strip()
    except Exception:
        key = ""
    return key or None


def _hhmm(iso_time: str) -> str:
    """ISO timestamp -> HH:MM in Asia/Dhaka (for the prompt)."""
    try:
        dt = datetime.fromisoformat(iso_time)
        return dt.astimezone(_DHAKA).strftime("%H:%M")
    except Exception:
        return "??:??"


def _build_prompt(messages):
    """Numbered message list for the model. Messages are numbered by
    their 1-based position in the stored list, so KEY MESSAGES numbers
    map straight back to stored messages. Total message text is capped
    at PROMPT_BUDGET chars, dropping the oldest first."""
    # Walk newest -> oldest until the budget is spent, then reverse.
    budget = PROMPT_BUDGET
    chosen = []
    for idx in range(len(messages) - 1, -1, -1):
        text = messages[idx].get("text", "")
        if chosen and budget - len(text) < 0:
            break
        budget -= len(text)
        chosen.append(idx)
    chosen.reverse()
    lines = [
        "Here are the recent messages from a group chat, numbered by "
        "their position in the list. Summarize them.\n"
    ]
    for idx in chosen:
        m = messages[idx]
        lines.append(
            f"[{idx + 1}] {m.get('user', '?')} "
            f"({_hhmm(m.get('time', ''))}): {m.get('text', '')}")
    return "\n".join(lines)


def _parse_key_messages(reply: str, count: int):
    """Split the model's reply into (summary_body, key_numbers).
    The KEY MESSAGES line is removed from the body. Numbers are
    1-indexed into the stored message list; out-of-range numbers
    are dropped."""
    m = _KEY_RE.search(reply)
    keys = []
    body = reply
    if m:
        body = _KEY_RE.sub("", reply).strip()
        for part in m.group(1).replace(",", " ").split():
            try:
                n = int(part)
            except ValueError:
                continue
            if 1 <= n <= count and n not in keys:
                keys.append(n)
        keys = keys[:5]
    return body, keys


def _render_output(messages, body, keys, chat_id, cached: bool) -> str:
    """Build the final HTML reply: header + summary + key messages
    + footer (cached = 0 Groq calls, fresh = 1)."""
    n = len(messages)
    out = [f"🔥 <b>Summary — last {n} messages</b>\n\n"]
    out.append(html.escape(body.strip()))
    if keys:
        out.append("\n\n📌 <b>Key messages</b>")
        is_super = str(chat_id).startswith("-100")
        for num in keys:
            m = messages[num - 1]
            snippet = (m.get("text", "") or "")[:KEY_SNIPPET]
            if len(m.get("text", "")) > KEY_SNIPPET:
                snippet += "…"
            name = html.escape(m.get("user", "?"))
            snippet = html.escape(snippet)
            if is_super:
                link = (f"https://t.me/c/{str(chat_id)[4:]}/"
                        f"{m.get('id')}")
                out.append(f"\n• <a href=\"{link}\">{name}</a>: {snippet}")
            else:
                out.append(f"\n• <b>{name}</b>: {snippet}")
    if cached:
        out.append("\n\n<i>📌 Cached summary · 0 Groq calls</i>")
    else:
        out.append("\n\n<i>✨ Fresh summary · 1 Groq call</i>")
    return "".join(out)


async def _collect(update, context):
    """Passive group-message collector (group 1). Records the message
    and returns — NEVER raises ApplicationHandlerStop, so management,
    AI direct chat and downloaders still process the message."""
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    user = msg.from_user
    if user and user.is_bot:
        return
    text = msg.text or msg.caption
    if not text:
        return
    if text.startswith("/"):
        return  # commands are not conversation
    entry = _chat_data(chat.id)
    entry["messages"].append({
        "id": msg.message_id,
        "user": user.first_name if user else "?",
        "text": text[:MAX_TEXT],
        "time": msg.date.isoformat() if msg.date else "",
    })
    entry["messages"] = entry["messages"][-MAX_MESSAGES:]
    _save_store(_STORE)


async def summary_cmd(update, context):
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    if chat.type == "private":
        await msg.reply_text(
            "❌ /summary works in groups — add me to a group and I'll "
            "keep track of the conversation, so you can catch up on "
            "what you missed anytime. 👥")
        return
    entry = _chat_data(chat.id)
    messages = entry.get("messages", [])
    if len(messages) < MIN_MESSAGES:
        await msg.reply_text(
            "Not enough messages yet — I need a few more to catch you "
            f"up. ({len(messages)}/{MIN_MESSAGES} so far — keep "
            "chatting and try again in a bit. 💬)")
        return
    cached = entry.get("summary")
    if (isinstance(cached, dict)
            and cached.get("count") == len(messages)
            and cached.get("last_id") == messages[-1].get("id")):
        await msg.reply_text(
            _render_output(messages, cached.get("body", ""),
                           cached.get("keys", []), chat.id, cached=True),
            parse_mode="HTML", disable_web_page_preview=True)
        return
    api_key = _get_groq_key()
    if not api_key:
        await msg.reply_text(
            "❌ Groq key isn't set up yet, so I can't summarize. "
            "Add the key to api/groq_key.txt and try again.")
        return
    await msg.reply_text("🔥 Catching up on the conversation… ⏳")
    try:
        answer, _model = await asyncio.to_thread(
            ask_groq_models, _build_prompt(messages), GROQ_MODELS,
            api_key, system_instruction=SUMMARIZER_INSTRUCTION)
    except Exception:
        await msg.reply_text(
            "❌ Couldn't summarize right now — Groq returned an error. "
            "Try again in a bit.")
        return
    if not (answer or "").strip():
        await msg.reply_text(
            "❌ Got an empty summary from Groq. Try again in a bit.")
        return
    body, keys = _parse_key_messages(answer, len(messages))
    entry["summary"] = {
        "body": body,
        "keys": keys,
        "count": len(messages),
        "last_id": messages[-1].get("id"),
    }
    _save_store(_STORE)
    await msg.reply_text(
        _render_output(messages, body, keys, chat.id, cached=False),
        parse_mode="HTML", disable_web_page_preview=True)


def register(app):
    app.add_handler(CommandHandler("summary", summary_cmd))
    app.add_handler(CommandHandler("catchup", summary_cmd))  # hidden alias
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & (filters.TEXT | filters.Caption()),
        _collect), group=1)
