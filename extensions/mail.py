"""Mail category: temporary email via Mail.tm, plus a Cloudflare
custom-domain provider option.

    /mail                -> random temp address (Mail.tm)
    /mail username       -> username@<domain>
    /mail username:pass  -> same with your own password. If that
                            address already exists on Mail.tm and
                            the password is right, the bot adopts it.
    /mails               -> all your mailboxes as buttons
    /mails a@b.com       -> open that mailbox directly
    /settings            -> switch provider, see limits

First /mail asks which provider to use. Mail.tm is fully working
(free API, no key). Custom domain (Cloudflare) needs the owner's
own Cloudflare setup — a Worker or Email Routing rule that the bot
can't create by itself — so picking it explains what is needed
instead of faking it.

Private chat only. Daily limit: 5 new mailboxes per user per day,
max 10 mailboxes per user. If a mailbox is claimed by someone
else, /mails <address> offers to request read access from its
owner (approve/deny buttons in the owner's chat).
"""
import asyncio
import html
import re
import secrets
import string
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
)

BASE = "https://api.mail.tm"
DAILY_LIMIT = 5
MAX_BOXES = 10

# mailbox id (8 hex) -> dict(provider, address, password, account_id,
#   token, owner_id, readers set, created)
MAILBOXES = {}
ADDR_TO_ID = {}
USER_PROVIDER = {}          # user_id -> "mailtm" | "custom"
USER_CREATED = {}           # user_id -> [timestamps of creations]
_DOMAINS_CACHE = {"at": 0.0, "domains": []}

USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}$")


def _requests():
    import requests
    return requests


def _api(method, path, token=None, json=None, timeout=20):
    r = _requests()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = r.request(method, BASE + path, headers=headers,
                     json=json, timeout=timeout)
    return resp


def _api_err(resp):
    try:
        data = resp.json()
        return data.get("detail") or data.get("message") or data.get(
            "hydra:description") or f"HTTP {resp.status_code}"
    except Exception:
        return f"HTTP {resp.status_code}"


async def _get_domains():
    """Active Mail.tm domains, cached 10 minutes."""
    now = time.time()
    if _DOMAINS_CACHE["domains"] and now - _DOMAINS_CACHE["at"] < 600:
        return _DOMAINS_CACHE["domains"]
    resp = await asyncio.to_thread(_api, "GET", "/domains")
    if resp.status_code != 200:
        raise RuntimeError(f"Mail.tm error: {_api_err(resp)}")
    domains = [d["domain"] for d in resp.json().get("hydra:member", [])
               if d.get("isActive")]
    if not domains:
        raise RuntimeError("Mail.tm has no active domains right now.")
    _DOMAINS_CACHE.update(at=now, domains=domains)
    return domains


async def _create_account(address, password):
    resp = await asyncio.to_thread(
        _api, "POST", "/accounts",
        json={"address": address, "password": password})
    if resp.status_code == 201:
        return resp.json()["id"]
    raise RuntimeError(_api_err(resp))


async def _get_token(address, password):
    resp = await asyncio.to_thread(
        _api, "POST", "/token",
        json={"address": address, "password": password})
    if resp.status_code != 200:
        raise RuntimeError(_api_err(resp))
    return resp.json()["token"]


async def _list_messages(box):
    """(messages, token) — re-logs in once on 401."""
    for attempt in range(2):
        resp = await asyncio.to_thread(
            _api, "GET", "/messages", token=box["token"])
        if resp.status_code == 401 and attempt == 0:
            box["token"] = await _get_token(box["address"],
                                            box["password"])
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"Mail.tm error: {_api_err(resp)}")
        return resp.json().get("hydra:member", []), box["token"]
    raise RuntimeError("Mail.tm login failed.")


async def _get_message(box, msg_id):
    for attempt in range(2):
        resp = await asyncio.to_thread(
            _api, "GET", f"/messages/{msg_id}", token=box["token"])
        if resp.status_code == 401 and attempt == 0:
            box["token"] = await _get_token(box["address"],
                                            box["password"])
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"Mail.tm error: {_api_err(resp)}")
        return resp.json()
    raise RuntimeError("Mail.tm login failed.")


async def _delete_message(box, msg_id):
    resp = await asyncio.to_thread(
        _api, "DELETE", f"/messages/{msg_id}", token=box["token"])
    return resp.status_code in (200, 204)


async def _delete_account(box):
    resp = await asyncio.to_thread(
        _api, "DELETE", f"/accounts/{box['account_id']}",
        token=box["token"])
    return resp.status_code in (200, 204)


def _private(update):
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        return False
    return True


def _user_boxes(user_id):
    return [(mid, b) for mid, b in MAILBOXES.items()
            if b["owner_id"] == user_id or user_id in b["readers"]]


def _daily_left(user_id):
    now = time.time()
    stamps = [t for t in USER_CREATED.get(user_id, [])
              if now - t < 86400]
    USER_CREATED[user_id] = stamps
    return DAILY_LIMIT - len(stamps)


def _fmt_date(iso):
    if not iso:
        return "—"
    return iso.replace("T", " ")[:16]


def _strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def _provider_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📧 Mail.tm (free, works now)",
                              callback_data="mail:provider:mailtm")],
        [InlineKeyboardButton("🌐 Custom domain (Cloudflare)",
                              callback_data="mail:provider:custom")],
    ])


def _boxes_kb(user_id):
    rows = []
    for mid, b in _user_boxes(user_id):
        rows.append([InlineKeyboardButton(
            f"📧 {b['address']}", callback_data=f"mail:open:{mid}")])
    return InlineKeyboardMarkup(rows) if rows else None


async def _send_boxes(update, user_id, intro):
    kb = _boxes_kb(user_id)
    if kb is None:
        await update.message.reply_text(
            "You have no mailboxes yet. Create one with /mail 🙂")
        return
    await update.message.reply_text(intro, reply_markup=kb)


def _inbox_kb(mid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh",
                              callback_data=f"mail:open:{mid}")],
        [InlineKeyboardButton("🗑 Delete mailbox",
                              callback_data=f"mail:del:{mid}")],
        [InlineKeyboardButton("« All mailboxes",
                              callback_data="mail:list")],
    ])


async def _show_inbox(target, box, mid):
    """target is a Message (reply) or a CallbackQuery message (edit)."""
    try:
        messages, _ = await _list_messages(box)
    except Exception as e:
        text = f"❌ Couldn't open inbox: {e}"
        if hasattr(target, "edit_text"):
            await target.edit_text(text)
        else:
            await target.reply_text(text)
        return
    lines = [f"📥 <b>{html.escape(box['address'])}</b>",
             f"{len(messages)} message(s)"]
    kb_rows = []
    for m in messages[:10]:
        sender = (m.get("from") or {}).get("address", "?")
        subject = m.get("subject") or "(no subject)"
        seen = "📩" if m.get("seen") else "✉️"
        lines.append(f"{seen} {html.escape(sender)} — "
                     f"{html.escape(subject)[:60]}")
        kb_rows.append([InlineKeyboardButton(
            f"{seen} {subject[:40]}",
            callback_data=f"mail:msg:{mid}:{m['id']}")])
    kb_rows += [[InlineKeyboardButton(
        "🔄 Refresh", callback_data=f"mail:open:{mid}")],
        [InlineKeyboardButton(
            "🗑 Delete mailbox", callback_data=f"mail:del:{mid}")],
        [InlineKeyboardButton(
            "« All mailboxes", callback_data="mail:list")]]
    text = "\n".join(lines)
    if hasattr(target, "edit_text"):
        try:
            await target.edit_text(text, parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(kb_rows))
        except Exception:
            await target.reply_text(text, parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup(kb_rows))
    else:
        await target.reply_text(text, parse_mode="HTML",
                                reply_markup=InlineKeyboardMarkup(kb_rows))


async def mail_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _private(update):
        await update.message.reply_text(
            "📧 Mail works in private chat only — open the bot and "
            "try /mail there 🙂")
        return
    user_id = update.effective_user.id
    provider = USER_PROVIDER.get(user_id)
    if provider == "custom":
        await update.message.reply_text(
            "🌐 Custom domain isn't set up yet — it needs your own "
            "Cloudflare Email Routing or a Worker on your domain. "
            "Send me your domain when you're ready and I'll wire it "
            "up. For now, tap Mail.tm below to use temp mail.")
        return
    if provider is None:
        await update.message.reply_text(
            "📧 Choose your mail service:\n\n"
            "• <b>Mail.tm</b> — free temp mail, works right now.\n"
            "• <b>Custom domain</b> — your own domain via Cloudflare "
            "(needs setup on your Cloudflare account).",
            parse_mode="HTML", reply_markup=_provider_kb())
        return
    args = context.args
    username = password = None
    if args:
        raw = args[0]
        if ":" in raw:
            username, password = raw.split(":", 1)
        else:
            username = raw
        if not USER_RE.match(username or ""):
            await update.message.reply_text(
                "❌ Bad username — use letters, numbers, dots, "
                "underscores, max 64 characters.")
            return
        if password and len(password) < 4:
            await update.message.reply_text(
                "❌ Password must be at least 4 characters.")
            return
    if _daily_left(user_id) <= 0:
        await update.message.reply_text(
            "⏳ Daily limit reached — you can create 5 mailboxes per "
            "day. Try again tomorrow 🙂")
        return
    if len(_user_boxes(user_id)) >= MAX_BOXES:
        await update.message.reply_text(
            f"📦 You already have {MAX_BOXES} mailboxes — delete one "
            "with /mails first 🙂")
        return
    status = await update.message.reply_text("⏳ Creating your mailbox...")
    try:
        domains = await _get_domains()
    except Exception as e:
        await status.edit_text(f"❌ {e}")
        return
    if username is None:
        username = "".join(secrets.choice(
            string.ascii_lowercase + string.digits) for _ in range(10))
        domain = secrets.choice(domains)
    else:
        domain = domains[0]
    address = f"{username}@{domain}".lower()
    if password is None:
        password = "".join(secrets.choice(
            string.ascii_letters + string.digits) for _ in range(12))
    existing = ADDR_TO_ID.get(address)
    if existing and MAILBOXES[existing]["owner_id"] == user_id:
        await status.edit_text(
            f"You already have <code>{html.escape(address)}</code> 🙂",
            parse_mode="HTML")
        return
    try:
        account_id = await _create_account(address, password)
    except RuntimeError as e:
        err = str(e)
        # Address exists on Mail.tm: adopt it if the password is right.
        if ("already exists" in err or "is already used" in err
                or "taken" in err) and args:
            try:
                token = await _get_token(address, password)
            except Exception:
                token = None
            if token:
                mid = secrets.token_hex(4)
                MAILBOXES[mid] = {
                    "provider": "mailtm", "address": address,
                    "password": password, "account_id": "adopted",
                    "token": token, "owner_id": user_id,
                    "readers": set(), "created": time.time()}
                ADDR_TO_ID[address] = mid
                await status.edit_text(
                    f"✅ Adopted <code>{html.escape(address)}</code> — "
                    "it was already yours on Mail.tm 🙂",
                    parse_mode="HTML")
                return
        await status.edit_text(
            f"❌ Couldn't create that mailbox: {html.escape(err)}\n"
            "The name may be taken — try another 🙂")
        return
    try:
        token = await _get_token(address, password)
    except Exception as e:
        await status.edit_text(
            f"❌ Created the address but login failed: {e}")
        return
    mid = secrets.token_hex(4)
    MAILBOXES[mid] = {
        "provider": "mailtm", "address": address, "password": password,
        "account_id": account_id, "token": token, "owner_id": user_id,
        "readers": set(), "created": time.time()}
    ADDR_TO_ID[address] = mid
    USER_CREATED.setdefault(user_id, []).append(time.time())
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 Open inbox",
                              callback_data=f"mail:open:{mid}")],
        [InlineKeyboardButton("🗑 Delete mailbox",
                              callback_data=f"mail:del:{mid}")]])
    await status.edit_text(
        f"✅ Your temp mailbox is ready:\n\n"
        f"📧 <code>{html.escape(address)}</code>\n"
        f"🔑 Password: <code>{html.escape(password)}</code>\n\n"
        "Save the password — it logs you in on mail.tm too.\n"
        f"Daily limit: {_daily_left(user_id)}/{DAILY_LIMIT} left.",
        parse_mode="HTML", reply_markup=kb)


async def mails_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _private(update):
        await update.message.reply_text(
            "📧 Mail works in private chat only — open the bot and "
            "try /mails there 🙂")
        return
    user_id = update.effective_user.id
    if context.args:
        address = context.args[0].lower()
        mid = ADDR_TO_ID.get(address)
        if mid is None or mid not in MAILBOXES:
            await update.message.reply_text(
                f"No mailbox <code>{html.escape(address)}</code> here — "
                "create it with /mail 🙂", parse_mode="HTML")
            return
        box = MAILBOXES[mid]
        if box["owner_id"] == user_id or user_id in box["readers"]:
            await _show_inbox(update.message, box, mid)
            return
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(
            "🙏 Request read access",
            callback_data=f"mail:req:{mid}")]])
        await update.message.reply_text(
            f"🔒 <code>{html.escape(address)}</code> is claimed by "
            "someone else. You can request read access from its "
            "owner.", parse_mode="HTML", reply_markup=kb)
        return
    await _send_boxes(update, user_id, "📧 Your mailboxes:")


def _hub_kb():
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📧 Mail", callback_data="mail:settings")],
        [InlineKeyboardButton("🎭 Sticker packs",
                              callback_data="stk:packs")],
    ])


def _mail_settings_text(user_id: int) -> str:
    provider = USER_PROVIDER.get(user_id, "not chosen yet")
    provider = {"mailtm": "Mail.tm", "custom": "Custom domain "
                "(Cloudflare, not set up)"}.get(provider, provider)
    return (f"⚙️ <b>Settings — Mail</b>\n\n"
            f"Mail provider: <b>{provider}</b>\n"
            f"Mailboxes: {len(_user_boxes(user_id))}\n"
            f"Mailboxes you can create today: "
            f"{_daily_left(user_id)}/{DAILY_LIMIT}\n\n"
            "Tap a provider to switch:")


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _private(update):
        await update.message.reply_text(
            "⚙️ Settings work in private chat only 🙂")
        return
    await update.message.reply_text(
        "⚙️ <b>Settings</b>\n\nPick a section:",
        parse_mode="HTML", reply_markup=_hub_kb())


async def mail_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user_id = q.from_user.id
    parts = q.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        if action == "hub":
            await q.answer()
            await q.edit_message_text(
                "⚙️ <b>Settings</b>\n\nPick a section:",
                parse_mode="HTML", reply_markup=_hub_kb())
            return
        if action == "settings":
            await q.answer()
            await q.edit_message_text(
                _mail_settings_text(user_id),
                parse_mode="HTML", reply_markup=_provider_kb())
            return
        if action == "provider":
            choice = parts[2]
            if choice == "custom":
                await q.answer()
                await q.edit_message_text(
                    "🌐 <b>Custom domain (Cloudflare)</b>\n\n"
                    "To receive mail on your own domain the bot "
                    "needs one of these on your Cloudflare account:\n\n"
                    "1️⃣ <b>Email Routing</b> — in the Cloudflare "
                    "dashboard, route your domain's mail to a Mail.tm "
                    "inbox the bot owns (easiest, no code).\n"
                    "2️⃣ <b>Worker</b> — a small Worker that catches "
                    "mail and stores it for the bot to read.\n\n"
                    "I can't set either up from inside Telegram — "
                    "they live on your Cloudflare account. Send me "
                    "your domain when you're ready and I'll walk you "
                    "through it. Mail.tm stays selected for now 🙂",
                    parse_mode="HTML", reply_markup=_provider_kb())
                return
            USER_PROVIDER[user_id] = "mailtm"
            await q.answer("Mail.tm selected ✅")
            await q.edit_message_text(
                "✅ Mail provider: <b>Mail.tm</b>\n\n"
                "Use /mail to create your first temp address 🙂",
                parse_mode="HTML")
            return
        if action == "list":
            await q.answer()
            kb = _boxes_kb(user_id)
            if kb is None:
                await q.edit_message_text(
                    "You have no mailboxes yet. Create one with /mail 🙂")
            else:
                await q.edit_message_text("📧 Your mailboxes:",
                                          reply_markup=kb)
            return
        mid = parts[2] if len(parts) > 2 else None
        box = MAILBOXES.get(mid) if mid else None
        if box is None:
            await q.answer("That mailbox is gone 🙂", show_alert=True)
            return
        if action == "open":
            if box["owner_id"] != user_id and user_id not in box["readers"]:
                await q.answer("Not your mailbox 🔒", show_alert=True)
                return
            await q.answer()
            await _show_inbox(q.message, box, mid)
            return
        if action == "msg":
            if box["owner_id"] != user_id and user_id not in box["readers"]:
                await q.answer("Not your mailbox 🔒", show_alert=True)
                return
            msg_id = parts[3]
            await q.answer()
            try:
                m = await _get_message(box, msg_id)
            except Exception as e:
                await q.edit_message_text(f"❌ Couldn't open it: {e}")
                return
            sender = (m.get("from") or {}).get("address", "?")
            subject = m.get("subject") or "(no subject)"
            body = m.get("text") or _strip_html(
                " ".join(m.get("html") or []))
            atts = m.get("attachments") or []
            text = (f"✉️ <b>{html.escape(subject)}</b>\n"
                    f"From: {html.escape(sender)}\n"
                    f"Date: {_fmt_date(m.get('createdAt'))}\n\n"
                    f"{html.escape(body[:3000])}")
            if atts:
                text += "\n\n📎 " + ", ".join(
                    f"{a.get('filename', '?')} "
                    f"({a.get('size', 0) // 1024} KB)"
                    for a in atts)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "« Back to inbox",
                    callback_data=f"mail:open:{mid}")],
                [InlineKeyboardButton(
                    "🗑 Delete message",
                    callback_data=f"mail:delmsg:{mid}:{msg_id}")]])
            await q.edit_message_text(text, parse_mode="HTML",
                                      reply_markup=kb)
            return
        if action == "delmsg":
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can delete 🙂",
                               show_alert=True)
                return
            msg_id = parts[3]
            await _delete_message(box, msg_id)
            await q.answer("Deleted 🗑")
            await _show_inbox(q.message, box, mid)
            return
        if action == "del":
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can delete 🙂",
                               show_alert=True)
                return
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ Yes, delete it",
                    callback_data=f"mail:delok:{mid}")],
                [InlineKeyboardButton(
                    "❌ Cancel", callback_data=f"mail:open:{mid}")]])
            await q.answer()
            await q.edit_message_text(
                f"Delete <code>{html.escape(box['address'])}</code>?\n"
                "This deletes it from Mail.tm forever.",
                parse_mode="HTML", reply_markup=kb)
            return
        if action == "delok":
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can delete 🙂",
                               show_alert=True)
                return
            await _delete_account(box)
            MAILBOXES.pop(mid, None)
            ADDR_TO_ID.pop(box["address"], None)
            await q.answer("Mailbox deleted 🗑")
            await q.edit_message_text("Mailbox deleted 🗑")
            return
        if action == "req":
            owner_id = box["owner_id"]
            if owner_id == user_id:
                await q.answer("It's already yours 🙂")
                return
            req_name = q.from_user.first_name or "Someone"
            req_user = f"@{q.from_user.username}" if q.from_user.username else str(user_id)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ Allow read access",
                    callback_data=f"mail:acc:{mid}:{user_id}")],
                [InlineKeyboardButton(
                    "❌ Deny",
                    callback_data=f"mail:deny:{mid}:{user_id}")]])
            try:
                await context.bot.send_message(
                    owner_id,
                    f"🙏 <b>{html.escape(req_name)}</b> ({req_user}) "
                    "wants read access to your mailbox "
                    f"<code>{html.escape(box['address'])}</code>.",
                    parse_mode="HTML", reply_markup=kb)
                await q.answer("Request sent to the owner ✅")
                await q.edit_message_text(
                    "✅ Read-access request sent to the owner.")
            except Exception:
                await q.answer(
                    "Couldn't reach the owner — they may have blocked "
                    "the bot.", show_alert=True)
            return
        if action in ("acc", "deny"):
            req_id = int(parts[3])
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can decide 🙂",
                               show_alert=True)
                return
            if action == "acc":
                box["readers"].add(req_id)
                await q.answer("Access granted ✅")
                await q.edit_message_text(
                    f"✅ You gave read access to "
                    f"<code>{html.escape(box['address'])}</code>.")
                try:
                    await context.bot.send_message(
                        req_id, "✅ Read access granted — open it with "
                        f"/mails {html.escape(box['address'])}")
                except Exception:
                    pass
            else:
                await q.answer("Denied")
                await q.edit_message_text(
                    "❌ You denied the read-access request.")
                try:
                    await context.bot.send_message(
                        req_id, "❌ Your read-access request for "
                        f"<code>{html.escape(box['address'])}</code> "
                        "was denied.")
                except Exception:
                    pass
            return
    except Exception as e:
        try:
            await q.answer(f"Error: {e}", show_alert=True)
        except Exception:
            pass


def register(app):
    app.add_handler(CommandHandler("mail", mail_cmd))
    app.add_handler(CommandHandler("mails", mails_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CallbackQueryHandler(mail_callback, pattern="^mail:"))
