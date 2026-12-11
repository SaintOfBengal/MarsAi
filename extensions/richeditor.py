"""Rich Message Editor — compose a richly formatted Telegram message and send it.

Local only: no API keys, no network calls, no external services.

Command: /rich [text] — opens the editor, optionally with starting text.
How it works: the message is a list of segments. Each plain-text message
you send while the editor is open becomes a new segment (one line). The
style buttons toggle a style on the LAST segment; Link attaches a URL to
the last segment; Send posts the rendered message to the chat.

Callbacks: rich:*
"""

import html

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# (chat_id, user_id) -> {"segments": [...], "awaiting_url": bool,
#                        "editor_msg_id": int | None}
# A segment is {"text": str, "styles": set[str], "url": str | None}.
SESSIONS = {}

_STYLE_ACTIONS = {
    "rich:bold": "bold",
    "rich:italic": "italic",
    "rich:underline": "underline",
    "rich:strike": "strike",
    "rich:code": "code",
    "rich:spoiler": "spoiler",
}


# ---------- rendering ----------

def _normalize_url(url):
    url = (url or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _render_segment(seg):
    """Render one segment to HTML. Styles innermost-first, link outermost."""
    text = html.escape(seg["text"])
    styles = seg["styles"]
    if "spoiler" in styles:
        text = f"<tg-spoiler>{text}</tg-spoiler>"
    if "code" in styles:
        text = f"<code>{text}</code>"
    if "strike" in styles:
        text = f"<s>{text}</s>"
    if "underline" in styles:
        text = f"<u>{text}</u>"
    if "italic" in styles:
        text = f"<i>{text}</i>"
    if "bold" in styles:
        text = f"<b>{text}</b>"
    if seg.get("url"):
        url = html.escape(_normalize_url(seg["url"]), quote=True)
        text = f'<a href="{url}">{text}</a>'
    return text


def _render(segments):
    # One segment per line: each text message you send becomes its own line.
    return "\n".join(_render_segment(s) for s in segments)


# ---------- editor UI ----------

def _editor_kb(session):
    segs = session["segments"]
    last_styles = segs[-1]["styles"] if segs else set()

    def lbl(key, label):
        return ("✓ " if key in last_styles else "") + label

    return InlineKeyboardMarkup([
        [InlineKeyboardButton(lbl("bold", "Bold"), callback_data="rich:bold"),
         InlineKeyboardButton(lbl("italic", "Italic"), callback_data="rich:italic"),
         InlineKeyboardButton(lbl("underline", "Underline"),
                              callback_data="rich:underline")],
        [InlineKeyboardButton(lbl("strike", "Strike"), callback_data="rich:strike"),
         InlineKeyboardButton(lbl("code", "Code"), callback_data="rich:code"),
         InlineKeyboardButton(lbl("spoiler", "Spoiler"), callback_data="rich:spoiler")],
        [InlineKeyboardButton("🔗 Link", callback_data="rich:link"),
         InlineKeyboardButton("📤 Send", callback_data="rich:send")],
        [InlineKeyboardButton("🗑 Clear", callback_data="rich:clear"),
         InlineKeyboardButton("❌ Close", callback_data="rich:close")],
    ])


def _editor_text(session, note=""):
    if session["segments"]:
        body = _render(session["segments"])
        text = f"✏️ <b>Rich Message Editor</b>\n\n{body}"
    else:
        text = ("✏️ <b>Rich Message Editor</b>\n\n"
                "<i>Send text to add it as a new line, then style the last "
                "line with the buttons below.</i>")
    if session.get("awaiting_url"):
        text += "\n\n🔗 <i>Send the URL for the last line.</i>"
    if note:
        text += f"\n\n{note}"
    return text


async def _safe_edit(query, text, reply_markup=None):
    """Edit the editor message from a callback.

    CallbackQuery has edit_message_text (NOT edit_text — that exists only
    on Message). Returns False if the edit failed.
    """
    try:
        await query.edit_message_text(text, reply_markup=reply_markup,
                                      parse_mode="HTML",
                                      disable_web_page_preview=True)
        return True
    except Exception:
        return False


async def _refresh_editor(context, chat_id, session):
    """Re-render the editor message after a text was collected."""
    msg_id = session.get("editor_msg_id")
    if not msg_id:
        return
    try:
        await context.bot.edit_message_text(
            _editor_text(session), chat_id=chat_id, message_id=msg_id,
            reply_markup=_editor_kb(session), parse_mode="HTML",
            disable_web_page_preview=True)
    except Exception:
        pass


# ---------- text collector ----------

class _RichSessionFilter(filters.MessageFilter):
    """Matches only plain text from a user with an active editor session."""

    def filter(self, message):
        if not message or not message.text:
            return False
        if message.text.startswith("/"):
            return False
        user = message.from_user
        if not user:
            return False
        return (message.chat.id, user.id) in SESSIONS


async def _collect_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    key = (msg.chat.id, msg.from_user.id)
    session = SESSIONS.get(key)
    if session is None:
        return
    text = msg.text
    if session.get("awaiting_url"):
        session["awaiting_url"] = False
        if session["segments"]:
            session["segments"][-1]["url"] = text.strip()
    else:
        session["segments"].append(
            {"text": text, "styles": set(), "url": None})
    await _refresh_editor(context, key[0], session)
    # Consume the text: it must never reach downloaders or AI direct chat.
    raise ApplicationHandlerStop


# ---------- command ----------

async def rich_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    key = (chat_id, user_id)
    session = SESSIONS.get(key)
    if session is None:
        session = {"segments": [], "awaiting_url": False,
                   "editor_msg_id": None}
        SESSIONS[key] = session
    if context.args:
        session["segments"].append(
            {"text": " ".join(context.args), "styles": set(), "url": None})
        session["awaiting_url"] = False
    # Reuse the existing editor message if there is one.
    if session.get("editor_msg_id"):
        try:
            await context.bot.edit_message_text(
                _editor_text(session), chat_id=chat_id,
                message_id=session["editor_msg_id"],
                reply_markup=_editor_kb(session), parse_mode="HTML",
                disable_web_page_preview=True)
            return
        except Exception:
            pass
    msg = await update.message.reply_text(
        _editor_text(session), reply_markup=_editor_kb(session),
        parse_mode="HTML", disable_web_page_preview=True)
    session["editor_msg_id"] = msg.message_id


# ---------- callbacks ----------

async def rich_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        pass
    data = query.data or ""
    if not query.message:
        return
    key = (query.message.chat.id, query.from_user.id)
    session = SESSIONS.get(key)
    if session is None:
        try:
            await query.edit_message_text(
                "❌ This editor is closed. Send /rich to open a new one.",
                parse_mode="HTML")
        except Exception:
            pass
        return
    try:
        if data in _STYLE_ACTIONS:
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Add some text first, then style it."),
                    _editor_kb(session))
                return
            style = _STYLE_ACTIONS[data]
            styles = session["segments"][-1]["styles"]
            if style in styles:
                styles.discard(style)
            else:
                styles.add(style)
            session["awaiting_url"] = False
            await _safe_edit(query, _editor_text(session), _editor_kb(session))
        elif data == "rich:link":
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Add some text first, then add a link."),
                    _editor_kb(session))
                return
            session["awaiting_url"] = True
            await _safe_edit(query, _editor_text(session), _editor_kb(session))
        elif data == "rich:send":
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Nothing to send yet — add some text first."),
                    _editor_kb(session))
                return
            rendered = _render(session["segments"])
            try:
                await context.bot.send_message(
                    chat_id=key[0], text=rendered, parse_mode="HTML",
                    disable_web_page_preview=True)
                note = "✅ Sent ✓"
            except Exception as exc:
                note = f"❌ Couldn't send: {html.escape(str(exc))}"
            await _safe_edit(query, _editor_text(session, note),
                             _editor_kb(session))
        elif data == "rich:clear":
            session["segments"] = []
            session["awaiting_url"] = False
            await _safe_edit(query, _editor_text(session, "🗑 Cleared."),
                             _editor_kb(session))
        elif data == "rich:close":
            SESSIONS.pop(key, None)
            try:
                await query.edit_message_text(
                    "✏️ Editor closed. Send /rich to open a new one.",
                    parse_mode="HTML")
            except Exception:
                pass
    except Exception:
        # Last resort: make sure the user sees something.
        try:
            await context.bot.send_message(
                chat_id=key[0],
                text="❌ Something went wrong. Send /rich to open a new editor.",
                parse_mode="HTML")
        except Exception:
            pass


def register(app):
    app.add_handler(CommandHandler("rich", rich_cmd))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _RichSessionFilter(),
        _collect_text), group=0)
    app.add_handler(CallbackQueryHandler(rich_callback, pattern="^rich:"))
