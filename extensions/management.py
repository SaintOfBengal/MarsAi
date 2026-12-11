"""Management category: group management like Rose (@MissRose_bot).

One extension with the core Rose feature set, all group-only:

Moderation — /ban /unban /kick /mute /unmute /tmute /tban /kickme
  /promote /demote /admins
Warnings — /warn /unwarn /warns /rmwarn /setwarnlimit /setwarnmode
Clean — /purge /del
Pins — /pin /unpin /unpinall
Rules — /rules /setrules /clearrules
Notes — /save /get /clear /notes /clearall + #note
Filters — /filter /stop /filters /stopall
Locks — /lock /unlock /locks /locktypes
Welcome — /setwelcome /setgoodbye /welcome /goodbye
  /resetwelcome /resetgoodbye (+ new-member welcome & goodbye)
Captcha — /setcaptcha (button verify: new members are muted until
  they tap "I'm not a robot", kicked if they don't in time)
Antiflood — /setflood /setfloodmode
Blacklist — /addblacklist /rmblacklist /blacklist /unblacklistall
  /setblacklistmode
Reports — /report (alerts the group admins)
AFK — /afk
Approval — /approve /unapprove /approved (approved users bypass
  locks, flood and blacklist)
Federations — /newfed /delfed /joinfed /leavefed /fban /unfban
  /fedinfo /fedlist (a shared ban list across the groups that join
  the same fed — works within this bot's chats)
Backup — /export /import (group settings as a JSON file)
Settings — /msettings (group settings summary)
Logging — /setlog /unsetlog (moderation actions to a channel)

Setup: add the bot to a group and promote it to admin. It needs
Delete messages (purge, locks, blacklist, antiflood), Ban users
(ban/kick/mute/warn/captcha kick) and Pin messages (pin) to do its
job. Without admin rights it can only show info, not moderate.

Storage: management_state.json beside main.py (rules, notes,
filters, locks, warns, feds, AFK, ...). Flood counters live only
in memory and reset on restart. The bot is the only store — there
is no central Rose server, so federations only cover groups where
THIS bot is installed.

Not included (Rose has them, this file doesn't): multi-language
(/setlang — English only), /connect (manage a group from PM),
antiraid, forum topics, and the full fed-admin hierarchy. The
core moderation is all here.
"""
import asyncio
import json
import re
import time
from pathlib import Path

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, Update,
)
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import (
    ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)

_STATE_FILE = Path(__file__).resolve().parent.parent / "management_state.json"

# ---------------------------------------------------------------- state

_STATE = {"chats": {}, "feds": {}, "afk": {}}


def _load_state():
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _STATE.update(data)
    except (OSError, ValueError):
        pass


def _save_state():
    try:
        _STATE_FILE.write_text(
            json.dumps(_STATE, ensure_ascii=False, indent=1),
            encoding="utf-8")
    except OSError:
        pass


def _chat_defaults():
    return {
        "rules": "",
        "welcome": {"enabled": True, "text": ""},
        "goodbye": {"enabled": True, "text": ""},
        "notes": {}, "filters": {}, "locks": {},
        "flood": {"limit": 0, "mode": "mute"},
        "blacklist": {"words": [], "mode": "delete"},
        "warn_limit": 3, "warn_mode": "ban",
        "warns": {}, "approved": [],
        "captcha": {"enabled": False, "kick_time": 300},
        "report": True, "log_channel": None, "fed_id": None,
    }


def _chat(cid):
    cid = str(cid)
    chats = _STATE.setdefault("chats", {})
    if cid not in chats:
        chats[cid] = _chat_defaults()
    # Fill in any keys added by newer versions.
    for k, v in _chat_defaults().items():
        chats[cid].setdefault(k, v)
    return chats[cid]


_load_state()

# ------------------------------------------------------------ helpers

_ADMIN_CACHE = {}  # chat_id -> (timestamp, {admin user ids})
_ADMIN_TTL = 300  # 5 minutes


async def _admin_ids(context, chat_id):
    """Admin + creator user ids in this chat (cached 5 min)."""
    now = time.time()
    cached = _ADMIN_CACHE.get(chat_id)
    if cached and now - cached[0] < _ADMIN_TTL:
        return cached[1]
    try:
        members = await context.bot.get_chat_administrators(chat_id)
        ids = {m.user.id for m in members}
    except (BadRequest, Forbidden):
        ids = set()
    _ADMIN_CACHE[chat_id] = (now, ids)
    return ids


async def _is_admin(update, context, user_id=None):
    """True if the user is an admin/creator of this chat."""
    user_id = user_id if user_id is not None else update.effective_user.id
    return user_id in await _admin_ids(context, update.effective_chat.id)


async def _bot_member(context, chat_id):
    try:
        return await context.bot.get_chat_member(chat_id, context.bot.id)
    except (BadRequest, Forbidden):
        return None


def _bot_can(member, attr):
    return bool(member and getattr(member, attr, False))


async def _require_admin(update, context):
    """Reply an error unless the sender is a group admin. True if ok."""
    if update.effective_chat.type == ChatType.PRIVATE:
        await update.message.reply_text(
            "This command only works in a group.")
        return False
    if not await _is_admin(update, context):
        await update.message.reply_text(
            "Only group admins can use this command.")
        return False
    return True


async def _get_target(update, context):
    """The user a moderation command acts on. Reply > @username / id
    argument. Returns (User, None) or (None, error text)."""
    msg = update.message
    if msg.reply_to_message and msg.reply_to_message.from_user:
        return msg.reply_to_message.from_user, None
    if not context.args:
        return None, ("Reply to the user's message, or give a username "
                      "(@user) or user ID.")
    raw = context.args[0].lstrip("@")
    try:
        member = await context.bot.get_chat_member(
            update.effective_chat.id, int(raw) if raw.isdigit() else raw)
        return member.user, None
    except (BadRequest, Forbidden):
        return None, ("Couldn't find that user in this group. Reply to "
                      "one of their messages instead.")


def _mention(user):
    name = (user.full_name or "user").replace("<", "").replace(">", "")
    return f'<a href="tg://user?id={user.id}">{name}</a>'


_DURATION_RE = re.compile(r"^(\d+)([mhdw])$")
_DURATION_UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def _parse_duration(s):
    """'5m'/'2h'/'1d'/'1w' (or a bare number = minutes) -> seconds.
    None when invalid. Capped at 366 days (Telegram's max)."""
    if not s:
        return None
    s = s.strip().lower()
    if s.isdigit():
        return min(int(s) * 60, 366 * 86400)
    m = _DURATION_RE.match(s)
    if not m:
        return None
    return min(int(m.group(1)) * _DURATION_UNITS[m.group(2)], 366 * 86400)


def _fmt_duration(seconds):
    if seconds % 604800 == 0:
        return f"{seconds // 604800}w"
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    return f"{seconds // 60}m"


def _reason_text(context, start=1):
    return " ".join(context.args[start:]).strip()


async def _log(context, chat_id, text):
    """Send a moderation action to the group's log channel, if set."""
    ch = _STATE.get("chats", {}).get(str(chat_id), {})
    log_id = ch.get("log_channel")
    if not log_id:
        return
    try:
        await context.bot.send_message(
            log_id, text, parse_mode=ParseMode.HTML,
            disable_web_page_preview=True)
    except (BadRequest, Forbidden):
        pass


def _html(text):
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _group_only(update):
    return update.effective_chat.type != ChatType.PRIVATE

# -------------------------------------------------------- moderation


async def _act_on_member(update, context, action, action_name):
    """Shared flow for ban/kick/mute: resolve target, check the bot
    can do it, check the target isn't an admin or the bot, act, log."""
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id == context.bot.id:
        await update.message.reply_text("I can't do that to myself.")
        return
    if await _is_admin(update, context, target.id):
        await update.message.reply_text(
            "I can't do that to a group admin.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_restrict_members"):
        await update.message.reply_text(
            "I need the 'Ban users' admin right to do that. "
            "Promote me to admin with that permission first.")
        return
    reason = _reason_text(context, 1)
    try:
        await action(update, context, target, reason)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't do that: {e}")
        return
    who = _mention(update.effective_user)
    tgt = _mention(target)
    extra = f"\nReason: {_html(reason)}" if reason else ""
    await update.message.reply_html(
        f"{action_name} {_html(target.full_name)} ({tgt}) by {who}.{extra}")
    await _log(context, update.effective_chat.id,
               f"#{action_name.strip().lower().replace(' ', '_')} "
               f"{_html(target.full_name)} ({target.id}) by "
               f"{_html(update.effective_user.full_name)}"
               f"{extra}")


async def _do_ban(update, context, target, reason, until=None):
    await context.bot.ban_chat_member(
        update.effective_chat.id, target.id, until_date=until,
        revoke_messages=False)


async def ban_cmd(update, context):
    await _act_on_member(update, context, _do_ban, "🔨 Banned")


async def _do_unban(update, context, target, reason):
    await context.bot.unban_chat_member(
        update.effective_chat.id, target.id, only_if_banned=True)


async def unban_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    try:
        await context.bot.unban_chat_member(
            update.effective_chat.id, target.id, only_if_banned=True)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't unban: {e}")
        return
    await update.message.reply_html(
        f"✅ Unbanned {_mention(target)}.")


async def _do_kick(update, context, target, reason):
    await context.bot.ban_chat_member(
        update.effective_chat.id, target.id, revoke_messages=False)
    await context.bot.unban_chat_member(
        update.effective_chat.id, target.id)


async def kick_cmd(update, context):
    await _act_on_member(update, context, _do_kick, "👢 Kicked")


async def _do_mute(update, context, target, reason, until=None):
    from telegram import ChatPermissions
    await context.bot.restrict_chat_member(
        update.effective_chat.id, target.id,
        ChatPermissions(can_send_messages=False),
        until_date=until)


async def mute_cmd(update, context):
    await _act_on_member(update, context,
                         lambda u, c, t, r: _do_mute(u, c, t, r), "🔇 Muted")


async def unmute_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    from telegram import ChatPermissions
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, target.id,
            ChatPermissions(can_send_messages=True,
                            can_send_media_messages=True,
                            can_send_other_messages=True,
                            can_add_web_page_previews=True))
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't unmute: {e}")
        return
    await update.message.reply_html(f"🔊 Unmuted {_mention(target)}.")


async def tmute_cmd(update, context):
    if not context.args or len(context.args) < 1:
        await update.message.reply_text(
            "Usage: /tmute <time> (reply to a user)\n"
            "Example: /tmute 30m — time like 5m, 2h, 1d, 1w.")
        return
    # /tmute 30m can be a reply (target = replied user) or
    # /tmute @user 30m — the duration is the LAST arg in that case.
    dur = _parse_duration(context.args[-1])
    if dur is None:
        await update.message.reply_text(
            "Give a time like 5m, 2h, 1d or 1w.\nExample: /tmute 30m")
        return
    # Temporarily drop the duration arg so _get_target sees the user.
    saved = context.args
    context.args = saved[:-1] if len(saved) > 1 else saved
    try:
        await _act_on_member(
            update, context,
            lambda u, c, t, r: _do_mute(u, c, t, r,
                                       until=int(time.time()) + dur),
            f"🔇 Muted for {_fmt_duration(dur)}")
    finally:
        context.args = saved


async def tban_cmd(update, context):
    if not context.args:
        await update.message.reply_text(
            "Usage: /tban <time> (reply to a user)\n"
            "Example: /tban 1d — time like 5m, 2h, 1d, 1w.")
        return
    dur = _parse_duration(context.args[-1])
    if dur is None:
        await update.message.reply_text(
            "Give a time like 5m, 2h, 1d or 1w.\nExample: /tban 1d")
        return
    saved = context.args
    context.args = saved[:-1] if len(saved) > 1 else saved
    try:
        await _act_on_member(
            update, context,
            lambda u, c, t, r: _do_ban(u, c, t, r,
                                      until=int(time.time()) + dur),
            f"🔨 Banned for {_fmt_duration(dur)}")
    finally:
        context.args = saved


async def kickme_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    user = update.effective_user
    if await _is_admin(update, context):
        await update.message.reply_text("Admins can't kick themselves.")
        return
    try:
        await context.bot.ban_chat_member(
            update.effective_chat.id, user.id, revoke_messages=False)
        await context.bot.unban_chat_member(
            update.effective_chat.id, user.id)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ {e}")
        return
    await update.message.reply_text("👋 Bye! You can rejoin with the invite link.")


async def promote_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_promote_members"):
        await update.message.reply_text(
            "I need the 'Add new admins' right to promote.")
        return
    try:
        await context.bot.promote_chat_member(
            update.effective_chat.id, target.id,
            can_change_info=True, can_delete_messages=True,
            can_invite_users=True, can_restrict_members=True,
            can_pin_messages=True, can_manage_chat=True)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't promote: {e}")
        return
    _ADMIN_CACHE.pop(update.effective_chat.id, None)
    await update.message.reply_html(f"⬆️ Promoted {_mention(target)} to admin.")


async def demote_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_promote_members"):
        await update.message.reply_text(
            "I need the 'Add new admins' right to demote.")
        return
    try:
        await context.bot.promote_chat_member(
            update.effective_chat.id, target.id,
            can_change_info=False, can_delete_messages=False,
            can_invite_users=False, can_restrict_members=False,
            can_pin_messages=False, can_manage_chat=False)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't demote: {e}")
        return
    _ADMIN_CACHE.pop(update.effective_chat.id, None)
    await update.message.reply_html(f"⬇️ Demoted {_mention(target)}.")


async def admins_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    try:
        members = await context.bot.get_chat_administrators(
            update.effective_chat.id)
    except (BadRequest, Forbidden):
        await update.message.reply_text("I can't read the admin list.")
        return
    lines = ["👮 <b>Admins</b>\n"]
    for m in members:
        tag = "👑" if m.status == ChatMemberStatus.OWNER else "🛡"
        name = _html(m.user.full_name)
        lines.append(f"{tag} {_mention(m.user)} ({name})")
    await update.message.reply_html("\n".join(lines))


# ------------------------------------------------------------ warnings


def _warn_action_text(mode):
    return {"ban": "banned", "kick": "kicked", "mute": "muted"}.get(mode, "banned")


async def _apply_warn_action(update, context, target, mode):
    chat_id = update.effective_chat.id
    member = await _bot_member(context, chat_id)
    if not _bot_can(member, "can_restrict_members"):
        return " (couldn't apply the warn action — I need the 'Ban users' admin right)"
    try:
        if mode == "kick":
            await context.bot.ban_chat_member(chat_id, target.id)
            await context.bot.unban_chat_member(chat_id, target.id)
        elif mode == "mute":
            from telegram import ChatPermissions
            await context.bot.restrict_chat_member(
                chat_id, target.id,
                ChatPermissions(can_send_messages=False))
        else:
            await context.bot.ban_chat_member(chat_id, target.id)
    except (BadRequest, Forbidden) as e:
        return f" (warn action failed: {e})"
    return ""


async def warn_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id == context.bot.id:
        await update.message.reply_text("I can't warn myself.")
        return
    if await _is_admin(update, context, target.id):
        await update.message.reply_text("I can't warn a group admin.")
        return
    ch = _chat(update.effective_chat.id)
    reason = _reason_text(context, 1) or "No reason given"
    entry = ch["warns"].setdefault(str(target.id), {"count": 0, "reasons": []})
    entry["count"] += 1
    entry["reasons"].append(reason)
    limit = ch["warn_limit"]
    mode = ch["warn_mode"]
    _save_state()
    count = entry["count"]
    if count >= limit:
        ch["warns"].pop(str(target.id), None)
        _save_state()
        extra = await _apply_warn_action(update, context, target, mode)
        await update.message.reply_html(
            f"⚠️ {_mention(target)} reached {limit} warnings and was "
            f"{_warn_action_text(mode)}.{extra}")
        await _log(context, update.effective_chat.id,
                   f"#warnlimit {_html(target.full_name)} ({target.id}) "
                   f"reached {limit} warns → {_warn_action_text(mode)}")
        return
    await update.message.reply_html(
        f"⚠️ Warned {_mention(target)} ({count}/{limit}).\n"
        f"Reason: {_html(reason)}")


async def unwarn_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    entry = ch["warns"].get(str(target.id))
    if not entry or entry["count"] <= 0:
        await update.message.reply_html(
            f"{_mention(target)} has no warnings.")
        return
    entry["count"] -= 1
    if entry["reasons"]:
        entry["reasons"].pop()
    if entry["count"] == 0:
        ch["warns"].pop(str(target.id), None)
    _save_state()
    await update.message.reply_html(
        f"✅ Removed one warning from {_mention(target)} "
        f"({entry['count']}/{ch['warn_limit']}).")


async def warns_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    target, err = await _get_target(update, context)
    if err:
        target = update.effective_user
    ch = _chat(update.effective_chat.id)
    entry = ch["warns"].get(str(target.id))
    if not entry:
        await update.message.reply_html(
            f"{_mention(target)} has no warnings.")
        return
    lines = [f"⚠️ {_mention(target)} — {entry['count']}/{ch['warn_limit']} warnings:"]
    for i, r in enumerate(entry["reasons"], 1):
        lines.append(f"{i}. {_html(r)}")
    await update.message.reply_html("\n".join(lines))


async def rmwarn_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    if ch["warns"].pop(str(target.id), None) is None:
        await update.message.reply_html(
            f"{_mention(target)} has no warnings.")
        return
    _save_state()
    await update.message.reply_html(
        f"✅ Cleared all warnings for {_mention(target)}.")


async def setwarnlimit_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text(
            "Usage: /setwarnlimit <number>\nExample: /setwarnlimit 3")
        return
    ch = _chat(update.effective_chat.id)
    ch["warn_limit"] = max(1, min(20, int(context.args[0])))
    _save_state()
    await update.message.reply_text(
        f"Warn limit set to {ch['warn_limit']} — a user hitting it gets "
        f"{_warn_action_text(ch['warn_mode'])}.")


async def setwarnmode_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("ban", "kick", "mute"):
        await update.message.reply_text(
            "Usage: /setwarnmode <ban|kick|mute>\n"
            "What happens when a user hits the warn limit.")
        return
    ch = _chat(update.effective_chat.id)
    ch["warn_mode"] = context.args[0].lower()
    _save_state()
    await update.message.reply_text(
        f"Warn action set to {_warn_action_text(ch['warn_mode'])}.")


# ------------------------------------------------------------ clean / pin


async def purge_cmd(update, context):
    if not await _require_admin(update, context):
        return
    msg = update.message
    if not msg.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /purge to delete everything from "
            "that message up to this one.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_delete_messages"):
        await update.message.reply_text(
            "I need the 'Delete messages' admin right to purge.")
        return
    start = msg.reply_to_message.message_id
    end = msg.message_id
    if end - start > 100:
        await update.message.reply_text(
            "That's more than 100 messages — reply to a closer one.")
        return
    deleted = 0
    for mid in range(start, end + 1):
        try:
            await context.bot.delete_message(update.effective_chat.id, mid)
            deleted += 1
        except (BadRequest, Forbidden):
            pass
    note = await update.message.reply_text(
        f"🧹 Purged {deleted} message(s).")
    await asyncio.sleep(3)
    try:
        await note.delete()
    except (BadRequest, Forbidden):
        pass


async def del_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /del to delete it.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_delete_messages"):
        await update.message.reply_text(
            "I need the 'Delete messages' admin right.")
        return
    try:
        await update.message.reply_to_message.delete()
        await update.message.delete()
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ {e}")


async def pin_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /pin to pin it.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_pin_messages"):
        await update.message.reply_text(
            "I need the 'Pin messages' admin right.")
        return
    try:
        await update.message.reply_to_message.pin(
            disable_notification=len(context.args) > 0
            and context.args[0].lower() == "silent")
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't pin: {e}")
        return
    await update.message.reply_text("📌 Pinned.")


async def unpin_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /unpin to unpin it.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_pin_messages"):
        await update.message.reply_text(
            "I need the 'Pin messages' admin right.")
        return
    try:
        await update.message.reply_to_message.unpin()
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't unpin: {e}")
        return
    await update.message.reply_text("📌 Unpinned.")


async def unpinall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_pin_messages"):
        await update.message.reply_text(
            "I need the 'Pin messages' admin right.")
        return
    try:
        await context.bot.unpin_all_chat_messages(update.effective_chat.id)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ {e}")
        return
    await update.message.reply_text("📌 Unpinned all messages.")

# ------------------------------------------------------------ rules


async def rules_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    rules = _chat(update.effective_chat.id)["rules"]
    if not rules:
        await update.message.reply_text(
            "No rules set for this group yet.\n"
            "Admins can set them with /setrules <text>.")
        return
    await update.message.reply_html(
        f"📜 <b>Rules — {_html(update.effective_chat.title or 'this group')}</b>\n\n"
        f"{_html(rules)}")


async def setrules_cmd(update, context):
    if not await _require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setrules <text>\nOr reply to a message with /setrules.")
        return
    ch = _chat(update.effective_chat.id)
    ch["rules"] = text[:4000]
    _save_state()
    await update.message.reply_text("📜 Rules updated.")


async def clearrules_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["rules"] = ""
    _save_state()
    await update.message.reply_text("📜 Rules cleared.")


# ------------------------------------------------------------ notes


def _note_text(update, context, start=1):
    if update.message.reply_to_message and update.message.reply_to_message.text:
        return update.message.reply_to_message.text
    return " ".join(context.args[start:]).strip()


async def save_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /save <name> <text>\nOr reply to a message with /save <name>.")
        return
    name = context.args[0].lower()
    text = _note_text(update, context, 1)
    if not text:
        await update.message.reply_text("Give the note some text.")
        return
    ch = _chat(update.effective_chat.id)
    ch["notes"][name] = {"text": text[:4000]}
    _save_state()
    await update.message.reply_text(f"📝 Saved note #{name}.")


async def get_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /get <name>")
        return
    name = context.args[0].lower().lstrip("#")
    note = _chat(update.effective_chat.id)["notes"].get(name)
    if not note:
        await update.message.reply_text(f"No note named #{name}.")
        return
    await update.message.reply_html(_html(note["text"]))


async def clear_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /clear <name>")
        return
    name = context.args[0].lower().lstrip("#")
    ch = _chat(update.effective_chat.id)
    if ch["notes"].pop(name, None) is None:
        await update.message.reply_text(f"No note named #{name}.")
        return
    _save_state()
    await update.message.reply_text(f"🗑 Deleted note #{name}.")


async def notes_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    notes = _chat(update.effective_chat.id)["notes"]
    if not notes:
        await update.message.reply_text(
            "No notes saved yet. Admins save one with /save <name> <text>.")
        return
    lines = ["📝 <b>Notes</b>\n"]
    for name in sorted(notes):
        lines.append(f"• #{_html(name)}")
    lines.append("\nUse /get &lt;name&gt; or send #name.")
    await update.message.reply_html("\n".join(lines))


async def clearall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    n = len(ch["notes"])
    ch["notes"] = {}
    _save_state()
    await update.message.reply_text(f"🗑 Deleted all {n} note(s).")


async def hashtag_note(update, context):
    """#name in a group message pulls up the note."""
    msg = update.message
    if not msg or not msg.text or not _group_only(update):
        return
    text = msg.text.strip()
    if not text.startswith("#") or " " in text:
        return
    name = text[1:].lower()
    if not name:
        return
    note = _chat(update.effective_chat.id)["notes"].get(name)
    if note:
        await msg.reply_html(_html(note["text"]))


# ------------------------------------------------------------ filters


async def filter_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if len(context.args) < 2 and not update.message.reply_to_message:
        await update.message.reply_text(
            "Usage: /filter <keyword> <reply text>\n"
            "Or reply to a message with /filter <keyword>.")
        return
    keyword = context.args[0].lower()
    text = _note_text(update, context, 1)
    if not text:
        await update.message.reply_text("Give the filter a reply.")
        return
    ch = _chat(update.effective_chat.id)
    ch["filters"][keyword] = text[:4000]
    _save_state()
    await update.message.reply_text(
        f"🔎 Filter added: when someone says \"{keyword}\", I'll reply with that.")


async def stop_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /stop <keyword>")
        return
    keyword = context.args[0].lower()
    ch = _chat(update.effective_chat.id)
    if ch["filters"].pop(keyword, None) is None:
        await update.message.reply_text(f"No filter for \"{keyword}\".")
        return
    _save_state()
    await update.message.reply_text(f"🗑 Removed filter \"{keyword}\".")


async def filters_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    flt = _chat(update.effective_chat.id)["filters"]
    if not flt:
        await update.message.reply_text(
            "No filters set. Admins add one with /filter <keyword> <reply>.")
        return
    lines = ["🔎 <b>Filters</b>\n"]
    for k in sorted(flt):
        lines.append(f"• {_html(k)}")
    await update.message.reply_html("\n".join(lines))


async def stopall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    n = len(ch["filters"])
    ch["filters"] = {}
    _save_state()
    await update.message.reply_text(f"🗑 Removed all {n} filter(s).")


async def filter_trigger(update, context):
    """A message containing a filter keyword gets the filter reply."""
    msg = update.message
    if not msg or not msg.text or not _group_only(update):
        return
    if msg.text.startswith("/"):
        return
    flt = _chat(update.effective_chat.id)["filters"]
    if not flt:
        return
    text = msg.text.lower()
    for keyword, reply in flt.items():
        if keyword in text:
            await msg.reply_html(_html(reply))
            return

# ------------------------------------------------------------ locks

LOCK_TYPES = {
    "sticker": "Stickers", "photo": "Photos", "video": "Videos",
    "audio": "Audio", "voice": "Voice messages", "document": "Documents",
    "url": "Links / URLs", "forward": "Forwarded messages",
    "contact": "Contacts", "location": "Locations",
    "game": "Games", "gif": "GIFs / animations",
    "video_note": "Video notes", "poll": "Polls",
    "rtl": "RTL text", "bot": "Bots joining",
    "all": "All messages",
}

# Which message attribute each lock watches.
_LOCK_CHECK = {
    "sticker": lambda m: bool(m.sticker),
    "photo": lambda m: bool(m.photo),
    "video": lambda m: bool(m.video),
    "audio": lambda m: bool(m.audio),
    "voice": lambda m: bool(m.voice),
    "document": lambda m: bool(m.document),
    "url": lambda m: bool(m.entities and any(
        e.type in ("url", "text_link") for e in m.entities)),
    "forward": lambda m: bool(m.forward_date),
    "contact": lambda m: bool(m.contact),
    "location": lambda m: bool(m.location),
    "game": lambda m: bool(m.game),
    "gif": lambda m: bool(m.animation),
    "video_note": lambda m: bool(m.video_note),
    "poll": lambda m: bool(m.poll),
    "rtl": lambda m: bool(m.text and m.text.startswith("\u202e")),
    "bot": lambda m: bool(m.new_chat_members and any(
        u.is_bot for u in m.new_chat_members)),
    "all": lambda m: True,
}


async def lock_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in LOCK_TYPES:
        await update.message.reply_text(
            "Usage: /lock <type>\nSee /locktypes for all types.")
        return
    kind = context.args[0].lower()
    ch = _chat(update.effective_chat.id)
    ch["locks"][kind] = True
    _save_state()
    await update.message.reply_text(
        f"🔒 Locked {LOCK_TYPES[kind]} — I'll delete those messages.")


async def unlock_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in LOCK_TYPES:
        await update.message.reply_text(
            "Usage: /unlock <type>\nSee /locktypes for all types.")
        return
    kind = context.args[0].lower()
    ch = _chat(update.effective_chat.id)
    if ch["locks"].pop(kind, None) is None:
        await update.message.reply_text(
            f"{LOCK_TYPES[kind]} wasn't locked.")
        return
    _save_state()
    await update.message.reply_text(f"🔓 Unlocked {LOCK_TYPES[kind]}.")


async def locks_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    locks = _chat(update.effective_chat.id)["locks"]
    lines = ["🔒 <b>Locks</b>\n"]
    for kind, label in LOCK_TYPES.items():
        state = "🔒" if locks.get(kind) else "🔓"
        lines.append(f"{state} {label}")
    await update.message.reply_html("\n".join(lines))


async def locktypes_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    lines = ["🔒 <b>Lock types</b> — /lock &lt;type&gt;\n"]
    for kind, label in LOCK_TYPES.items():
        lines.append(f"• <code>{kind}</code> — {label}")
    await update.message.reply_html("\n".join(lines))


async def lock_check(update, context):
    """Delete a message that breaks a lock. True when it deleted."""
    msg = update.message
    if not msg or not _group_only(update):
        return False
    # Admins and approved users bypass locks.
    if await _is_admin(update, context):
        return False
    ch = _chat(update.effective_chat.id)
    if str(update.effective_user.id) in ch["approved"]:
        return False
    locks = ch["locks"]
    if not locks:
        return False
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_delete_messages"):
        return False
    for kind in locks:
        check = _LOCK_CHECK.get(kind)
        if check and check(msg):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                return False
            return True
    return False


# ------------------------------------------------------------ welcome / goodbye

_WELCOME_DEFAULT = (
    "👋 Hey {first}, welcome to {chatname}!\n"
    "Please read the rules with /rules and enjoy your stay. 🌹")


def _fill_placeholders(text, user, chat):
    count = 0
    try:
        count = 0
    except Exception:
        pass
    return (text.replace("{first}", user.first_name or "friend")
                .replace("{last}", user.last_name or "")
                .replace("{fullname}", user.full_name or "friend")
                .replace("{username}", ("@" + user.username) if user.username else user.first_name or "friend")
                .replace("{id}", str(user.id))
                .replace("{chatname}", chat.title or "this group")
                .replace("{mention}", _mention(user)))


async def setwelcome_cmd(update, context):
    if not await _require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setwelcome <text>\n"
            "Placeholders: {first} {last} {fullname} {username} {id} "
            "{chatname} {mention}\nOr reply to a message with /setwelcome.")
        return
    ch = _chat(update.effective_chat.id)
    ch["welcome"]["text"] = text[:4000]
    ch["welcome"]["enabled"] = True
    _save_state()
    await update.message.reply_text("👋 Welcome message set and enabled.")


async def setgoodbye_cmd(update, context):
    if not await _require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setgoodbye <text>\n"
            "Placeholders: {first} {last} {fullname} {username} {id} "
            "{chatname} {mention}\nOr reply to a message with /setgoodbye.")
        return
    ch = _chat(update.effective_chat.id)
    ch["goodbye"]["text"] = text[:4000]
    ch["goodbye"]["enabled"] = True
    _save_state()
    await update.message.reply_text("👋 Goodbye message set and enabled.")


async def welcome_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    text = ch["welcome"]["text"] or _WELCOME_DEFAULT
    await update.message.reply_html(
        _html(_fill_placeholders(text, update.effective_user,
                                 update.effective_chat)))


async def goodbye_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    text = ch["goodbye"]["text"] or "👋 Goodbye {first}, hope to see you again!"
    await update.message.reply_html(
        _html(_fill_placeholders(text, update.effective_user,
                                 update.effective_chat)))


async def resetwelcome_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["welcome"] = {"enabled": True, "text": ""}
    _save_state()
    await update.message.reply_text("👋 Welcome reset to the default.")


async def resetgoodbye_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["goodbye"] = {"enabled": True, "text": ""}
    _save_state()
    await update.message.reply_text("👋 Goodbye reset to the default.")


async def new_member_handler(update, context):
    """Welcome new members (+ captcha if enabled)."""
    msg = update.message
    if not msg or not msg.new_chat_members:
        return
    ch = _chat(update.effective_chat.id)
    for user in msg.new_chat_members:
        if user.id == context.bot.id:
            await msg.reply_text(
                "🌹 Thanks for adding me! Make me an admin (Delete "
                "messages + Ban users + Pin messages) and I'll manage "
                "this group. Admins: see /msettings for the setup.")
            continue
        # Captcha first: restrict until they tap the button.
        if ch["captcha"]["enabled"]:
            member = await _bot_member(context, update.effective_chat.id)
            if _bot_can(member, "can_restrict_members"):
                from telegram import ChatPermissions
                try:
                    await context.bot.restrict_chat_member(
                        update.effective_chat.id, user.id,
                        ChatPermissions(can_send_messages=False))
                except (BadRequest, Forbidden):
                    pass
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "🤖 I'm not a robot",
                        callback_data=f"mg:captcha:{user.id}")]])
                await msg.reply_html(
                    f"👋 Welcome {_mention(user)}! Tap the button below "
                    f"within {_fmt_duration(ch['captcha']['kick_time'])} "
                    f"to prove you're human and start chatting.",
                    reply_markup=kb)
                # Kick timer (best effort — lost if the bot restarts).
                # Use Application.create_task, NOT asyncio.create_task:
                # plain asyncio tasks did NOT fire under run_polling()
                # on the phone (same bug that broke reminders).
                context.application.create_task(_captcha_kick_timer(
                    context, update.effective_chat.id, user.id,
                    ch["captcha"]["kick_time"]))
                continue
        if ch["welcome"]["enabled"]:
            text = ch["welcome"]["text"] or _WELCOME_DEFAULT
            await msg.reply_html(
                _html(_fill_placeholders(text, user, update.effective_chat)))


async def _captcha_kick_timer(context, chat_id, user_id, seconds):
    await asyncio.sleep(seconds)
    # Still restricted? (i.e. never tapped the button) -> kick.
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        if member.status == ChatMemberStatus.RESTRICTED and not member.can_send_messages:
            await context.bot.ban_chat_member(chat_id, user_id)
            await context.bot.unban_chat_member(chat_id, user_id)
            await context.bot.send_message(
                chat_id,
                f"⏰ <a href=\"tg://user?id={user_id}\">A new member</a> "
                f"didn't complete the captcha in time and was removed.",
                parse_mode=ParseMode.HTML)
    except (BadRequest, Forbidden):
        pass


async def captcha_callback(update, context):
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) != 3 or parts[1] != "captcha":
        return
    user_id = int(parts[2])
    if q.from_user.id != user_id:
        await q.answer("That's not your button.", show_alert=True)
        return
    from telegram import ChatPermissions
    try:
        await context.bot.restrict_chat_member(
            q.message.chat.id, user_id,
            ChatPermissions(can_send_messages=True,
                            can_send_media_messages=True,
                            can_send_other_messages=True,
                            can_add_web_page_previews=True))
    except (BadRequest, Forbidden):
        await q.answer("Couldn't unmute you — ask an admin.", show_alert=True)
        return
    await q.answer("Verified! Welcome to the group. 🌹")
    try:
        await q.edit_message_text(
            f"✅ {_mention(q.from_user)} verified — welcome to the group! 🌹",
            parse_mode=ParseMode.HTML)
    except (BadRequest, Forbidden):
        pass


async def left_member_handler(update, context):
    msg = update.message
    if not msg or not msg.left_chat_member:
        return
    user = msg.left_chat_member
    if user.id == context.bot.id:
        return
    ch = _chat(update.effective_chat.id)
    if not ch["goodbye"]["enabled"]:
        return
    text = ch["goodbye"]["text"] or "👋 Goodbye {first}, hope to see you again!"
    await msg.reply_html(
        _html(_fill_placeholders(text, user, update.effective_chat)))


async def setcaptcha_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        ch = _chat(update.effective_chat.id)
        await update.message.reply_text(
            f"Captcha is currently {'ON' if ch['captcha']['enabled'] else 'OFF'}.\n\n"
            "Usage: /setcaptcha <on|off> [kick time]\n"
            "Example: /setcaptcha on 5m — new members must tap the "
            "button within 5m or they're removed.\n"
            "Note: welcome must be on for captcha to show.")
        return
    ch = _chat(update.effective_chat.id)
    ch["captcha"]["enabled"] = context.args[0].lower() == "on"
    if len(context.args) > 1:
        secs = _parse_duration(context.args[1])
        if secs:
            ch["captcha"]["kick_time"] = secs
    _save_state()
    await update.message.reply_text(
        f"Captcha {'enabled' if ch['captcha']['enabled'] else 'disabled'}"
        f" (kick after {_fmt_duration(ch['captcha']['kick_time'])}).")


# ------------------------------------------------------------ antiflood

_FLOOD = {}  # (chat_id, user_id) -> [timestamps]


async def setflood_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        ch = _chat(update.effective_chat.id)
        await update.message.reply_text(
            f"Antiflood is currently {'ON' if ch['flood']['limit'] else 'OFF'}"
            f" (limit {ch['flood']['limit']} msgs/10s, action: {ch['flood']['mode']}).\n\n"
            "Usage: /setflood <number> (0 = off)\nExample: /setflood 5")
        return
    ch = _chat(update.effective_chat.id)
    ch["flood"]["limit"] = max(0, min(50, int(context.args[0])))
    _save_state()
    if ch["flood"]["limit"]:
        await update.message.reply_text(
            f"Antiflood on: more than {ch['flood']['limit']} messages in "
            f"10 seconds → {ch['flood']['mode']}.")
    else:
        await update.message.reply_text("Antiflood off.")


async def setfloodmode_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("ban", "kick", "mute", "delete"):
        await update.message.reply_text(
            "Usage: /setfloodmode <ban|kick|mute|delete>\n"
            "What happens when someone floods.")
        return
    ch = _chat(update.effective_chat.id)
    ch["flood"]["mode"] = context.args[0].lower()
    _save_state()
    await update.message.reply_text(
        f"Flood action set to {ch['flood']['mode']}.")


async def flood_check(update, context):
    """True when this message is flooding (action already taken)."""
    msg = update.message
    if not msg or not msg.text or not _group_only(update):
        return False
    if await _is_admin(update, context):
        return False
    ch = _chat(update.effective_chat.id)
    limit = ch["flood"]["limit"]
    if not limit:
        return False
    if str(update.effective_user.id) in ch["approved"]:
        return False
    key = (update.effective_chat.id, update.effective_user.id)
    now = time.time()
    stamps = [t for t in _FLOOD.get(key, []) if now - t < 10]
    stamps.append(now)
    _FLOOD[key] = stamps
    if len(stamps) <= limit:
        return False
    _FLOOD.pop(key, None)
    mode = ch["flood"]["mode"]
    member = await _bot_member(context, update.effective_chat.id)
    user = update.effective_user
    if mode == "delete":
        if _bot_can(member, "can_delete_messages"):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                pass
        return True
    if not _bot_can(member, "can_restrict_members"):
        return False
    try:
        if mode == "kick":
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            await context.bot.unban_chat_member(update.effective_chat.id, user.id)
            action = "kicked"
        elif mode == "mute":
            from telegram import ChatPermissions
            await context.bot.restrict_chat_member(
                update.effective_chat.id, user.id,
                ChatPermissions(can_send_messages=False))
            action = "muted"
        else:
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            action = "banned"
    except (BadRequest, Forbidden):
        return False
    try:
        await msg.reply_html(
            f"🌊 {_mention(user)} was {action} for flooding "
            f"(more than {limit} messages in 10s).")
    except (BadRequest, Forbidden):
        pass
    return True


# ------------------------------------------------------------ blacklist


async def addblacklist_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /addblacklist <word or phrase>\n"
            "Example: /addblacklist free money")
        return
    word = " ".join(context.args).strip().lower()
    ch = _chat(update.effective_chat.id)
    if word in ch["blacklist"]["words"]:
        await update.message.reply_text(f"\"{word}\" is already blacklisted.")
        return
    ch["blacklist"]["words"].append(word)
    _save_state()
    await update.message.reply_text(
        f"🚫 Blacklisted \"{word}\" — messages containing it will be "
        f"{ch['blacklist']['mode']}d.")


async def rmblacklist_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /rmblacklist <word>")
        return
    word = " ".join(context.args).strip().lower()
    ch = _chat(update.effective_chat.id)
    if word not in ch["blacklist"]["words"]:
        await update.message.reply_text(f"\"{word}\" isn't blacklisted.")
        return
    ch["blacklist"]["words"].remove(word)
    _save_state()
    await update.message.reply_text(f"✅ Removed \"{word}\" from the blacklist.")


async def blacklist_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    words = _chat(update.effective_chat.id)["blacklist"]["words"]
    if not words:
        await update.message.reply_text(
            "Blacklist is empty. Add one with /addblacklist <word>.")
        return
    lines = ["🚫 <b>Blacklisted words</b>\n"]
    for w in sorted(words):
        lines.append(f"• {_html(w)}")
    await update.message.reply_html("\n".join(lines))


async def unblacklistall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    n = len(ch["blacklist"]["words"])
    ch["blacklist"]["words"] = []
    _save_state()
    await update.message.reply_text(f"🗑 Cleared all {n} blacklisted word(s).")


async def setblacklistmode_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("delete", "warn", "mute", "kick", "ban"):
        await update.message.reply_text(
            "Usage: /setblacklistmode <delete|warn|mute|kick|ban>\n"
            "What happens when someone uses a blacklisted word.")
        return
    ch = _chat(update.effective_chat.id)
    ch["blacklist"]["mode"] = context.args[0].lower()
    _save_state()
    await update.message.reply_text(
        f"Blacklist action set to {ch['blacklist']['mode']}.")


async def blacklist_check(update, context):
    """True when this message hit the blacklist (action taken)."""
    msg = update.message
    if not msg or not msg.text or not _group_only(update):
        return False
    if await _is_admin(update, context):
        return False
    ch = _chat(update.effective_chat.id)
    words = ch["blacklist"]["words"]
    if not words:
        return False
    if str(update.effective_user.id) in ch["approved"]:
        return False
    text = msg.text.lower()
    hit = next((w for w in words if w in text), None)
    if not hit:
        return False
    mode = ch["blacklist"]["mode"]
    member = await _bot_member(context, update.effective_chat.id)
    user = update.effective_user
    if mode == "warn":
        entry = ch["warns"].setdefault(str(user.id), {"count": 0, "reasons": []})
        entry["count"] += 1
        entry["reasons"].append(f"Blacklisted word: {hit}")
        _save_state()
        try:
            await msg.reply_html(
                f"⚠️ {_mention(user)} used a blacklisted word "
                f"({entry['count']}/{ch['warn_limit']}).")
        except (BadRequest, Forbidden):
            pass
        if _bot_can(member, "can_delete_messages"):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                pass
        return True
    if mode == "delete":
        if _bot_can(member, "can_delete_messages"):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                return False
            return True
        return False
    if not _bot_can(member, "can_restrict_members"):
        return False
    try:
        if mode == "kick":
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            await context.bot.unban_chat_member(update.effective_chat.id, user.id)
            action = "kicked"
        elif mode == "mute":
            from telegram import ChatPermissions
            await context.bot.restrict_chat_member(
                update.effective_chat.id, user.id,
                ChatPermissions(can_send_messages=False))
            action = "muted"
        else:
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            action = "banned"
    except (BadRequest, Forbidden):
        return False
    try:
        await msg.delete()
    except (BadRequest, Forbidden):
        pass
    try:
        await msg.reply_html(
            f"🚫 {_mention(user)} was {action} for using a blacklisted word.")
    except (BadRequest, Forbidden):
        pass
    return True

# ------------------------------------------------------------ reports


async def report_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /report to alert the admins about it.")
        return
    ch = _chat(update.effective_chat.id)
    if not ch["report"]:
        await update.message.reply_text("Reports are off in this group.")
        return
    target = update.message.reply_to_message.from_user
    reason = _reason_text(context) or "No reason given"
    try:
        admins = await context.bot.get_chat_administrators(
            update.effective_chat.id)
    except (BadRequest, Forbidden):
        await update.message.reply_text("I can't read the admin list.")
        return
    tags = " ".join(_mention(m.user) for m in admins
                    if not m.user.is_bot)
    await update.message.reply_html(
        f"🚨 <b>Report</b>\n"
        f"Reported: {_mention(target)}\n"
        f"By: {_mention(update.effective_user)}\n"
        f"Reason: {_html(reason)}\n\n"
        f"Admins: {tags}")
    try:
        await update.message.reply_to_message.forward(
            update.effective_chat.id)
    except (BadRequest, Forbidden):
        pass


async def setreport_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        ch = _chat(update.effective_chat.id)
        await update.message.reply_text(
            f"Reports are currently {'ON' if ch['report'] else 'OFF'}.\n"
            "Usage: /setreport <on|off>")
        return
    ch = _chat(update.effective_chat.id)
    ch["report"] = context.args[0].lower() == "on"
    _save_state()
    await update.message.reply_text(
        f"Reports {'enabled' if ch['report'] else 'disabled'}.")


# ------------------------------------------------------------ AFK


async def afk_cmd(update, context):
    user = update.effective_user
    reason = " ".join(context.args).strip() or "AFK"
    _STATE.setdefault("afk", {})[str(user.id)] = {
        "reason": reason[:200], "since": int(time.time()),
        "chat": update.effective_chat.id}
    _save_state()
    await update.message.reply_html(
        f"💤 {_mention(user)} is now AFK: {_html(reason)}")


async def afk_check(update, context):
    """Clear AFK when the user posts; tell others when they mention
    or reply to an AFK user."""
    msg = update.message
    if not msg or not msg.text or not _group_only(update):
        return
    afk = _STATE.get("afk", {})
    uid = str(update.effective_user.id)
    if uid in afk:
        afk.pop(uid, None)
        _save_state()
        await msg.reply_html(
            f"👋 Welcome back {_mention(update.effective_user)}!")
        return
    # Someone replied to / mentioned an AFK user.
    target = None
    if msg.reply_to_message and msg.reply_to_message.from_user:
        target = msg.reply_to_message.from_user
    else:
        for ent in (msg.entities or []):
            if ent.type == "mention":
                name = msg.text[ent.offset:ent.offset + ent.length].lstrip("@")
                # Resolve by username among recent members is unreliable;
                # only handle text_mention entities (they carry the user).
                pass
            if ent.type == "text_mention" and ent.user:
                target = ent.user
                break
    if target and str(target.id) in afk:
        entry = afk[str(target.id)]
        mins = max(1, (int(time.time()) - entry["since"]) // 60)
        await msg.reply_html(
            f"💤 {_mention(target)} is AFK ({mins}m): "
            f"{_html(entry['reason'])}")


# ------------------------------------------------------------ approval


async def approve_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    if str(target.id) in ch["approved"]:
        await update.message.reply_html(
            f"{_mention(target)} is already approved.")
        return
    ch["approved"].append(str(target.id))
    _save_state()
    await update.message.reply_html(
        f"✅ Approved {_mention(target)} — locks, flood and blacklist "
        f"no longer apply to them.")


async def unapprove_cmd(update, context):
    if not await _require_admin(update, context):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    if str(target.id) not in ch["approved"]:
        await update.message.reply_html(
            f"{_mention(target)} isn't approved.")
        return
    ch["approved"].remove(str(target.id))
    _save_state()
    await update.message.reply_html(
        f"❌ Unapproved {_mention(target)}.")


async def approved_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    approved = _chat(update.effective_chat.id)["approved"]
    if not approved:
        await update.message.reply_text("No approved users in this group.")
        return
    lines = ["✅ <b>Approved users</b>\n"]
    for uid in approved:
        try:
            member = await context.bot.get_chat_member(
                update.effective_chat.id, int(uid))
            lines.append(f"• {_mention(member.user)}")
        except (BadRequest, Forbidden):
            lines.append(f"• <code>{uid}</code>")
    await update.message.reply_html("\n".join(lines))


# ------------------------------------------------------------ federations

# A fed is a shared ban list across the groups that join it. It
# only covers groups where THIS bot is installed (one bot, one
# state file) — there is no central Rose server.


def _fed(fid):
    return _STATE.setdefault("feds", {}).get(str(fid))


async def newfed_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /newfed <name>\nCreates a federation owned by you.")
        return
    fid = f"fed{int(time.time())}"
    _STATE.setdefault("feds", {})[fid] = {
        "name": " ".join(context.args)[:100],
        "owner": update.effective_user.id,
        "chats": [str(update.effective_chat.id)],
        "bans": {}}
    ch = _chat(update.effective_chat.id)
    ch["fed_id"] = fid
    _save_state()
    await update.message.reply_text(
        f"🌹 Federation \"{' '.join(context.args)[:100]}\" created.\n"
        f"ID: <code>{fid}</code>\nThis group joined it. Other groups join "
        f"with /joinfed {fid}.")


async def delfed_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    fed = _fed(fid)
    if fed["owner"] != update.effective_user.id:
        await update.message.reply_text(
            "Only the federation owner can delete it.")
        return
    for cid in fed["chats"]:
        c = _STATE.get("chats", {}).get(str(cid))
        if c:
            c["fed_id"] = None
    _STATE["feds"].pop(str(fid), None)
    _save_state()
    await update.message.reply_text(
        f"🌹 Federation \"{fed['name']}\" deleted.")


async def joinfed_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /joinfed <fed id>")
        return
    fid = context.args[0]
    fed = _fed(fid)
    if not fed:
        await update.message.reply_text(f"No federation with ID {fid}.")
        return
    ch = _chat(update.effective_chat.id)
    if ch["fed_id"]:
        await update.message.reply_text(
            "This group is already in a federation — /leavefed first.")
        return
    fed["chats"].append(str(update.effective_chat.id))
    ch["fed_id"] = fid
    _save_state()
    # Apply existing fed bans here.
    member = await _bot_member(context, update.effective_chat.id)
    applied = 0
    if _bot_can(member, "can_restrict_members"):
        for uid in list(fed["bans"]):
            try:
                await context.bot.ban_chat_member(
                    update.effective_chat.id, int(uid))
                applied += 1
            except (BadRequest, Forbidden):
                pass
    await update.message.reply_text(
        f"🌹 This group joined federation \"{fed['name']}\"."
        + (f" Applied {applied} existing fed ban(s)." if applied else ""))


async def leavefed_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    fed = _fed(fid)
    if str(update.effective_chat.id) in fed["chats"]:
        fed["chats"].remove(str(update.effective_chat.id))
    ch["fed_id"] = None
    _save_state()
    await update.message.reply_text(
        f"🌹 This group left federation \"{fed['name']}\".")


async def fban_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text(
            "This group isn't in a federation. Create one with /newfed "
            "or join one with /joinfed.")
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id == context.bot.id or await _is_admin(update, context, target.id):
        await update.message.reply_text("I can't fban the bot or an admin.")
        return
    fed = _fed(fid)
    reason = _reason_text(context, 1) or "No reason given"
    fed["bans"][str(target.id)] = reason
    _save_state()
    # Ban in every fed chat where this bot can.
    done, failed = 0, 0
    for cid in fed["chats"]:
        try:
            await context.bot.ban_chat_member(int(cid), target.id)
            done += 1
        except (BadRequest, Forbidden):
            failed += 1
    await update.message.reply_html(
        f"🌹 Fed-banned {_mention(target)} from \"{fed['name']}\" "
        f"({done} group(s), {failed} failed — I need admin rights there).\n"
        f"Reason: {_html(reason)}")


async def unfban_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    fed = _fed(fid)
    if str(target.id) not in fed["bans"]:
        await update.message.reply_html(
            f"{_mention(target)} isn't fed-banned.")
        return
    fed["bans"].pop(str(target.id), None)
    _save_state()
    done = 0
    for cid in fed["chats"]:
        try:
            await context.bot.unban_chat_member(int(cid), target.id,
                                                only_if_banned=True)
            done += 1
        except (BadRequest, Forbidden):
            pass
    await update.message.reply_html(
        f"🌹 Fed-unbanned {_mention(target)} in {done} group(s).")


async def fedinfo_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    fed = _fed(fid)
    await update.message.reply_html(
        f"🌹 <b>Federation: {_html(fed['name'])}</b>\n"
        f"ID: <code>{fid}</code>\n"
        f"Groups: {len(fed['chats'])}\n"
        f"Fed bans: {len(fed['bans'])}")


async def fedlist_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    feds = _STATE.get("feds", {})
    if not feds:
        await update.message.reply_text("No federations exist yet.")
        return
    lines = ["🌹 <b>Federations</b>\n"]
    for fid, fed in feds.items():
        lines.append(f"• {_html(fed['name'])} — <code>{fid}</code> "
                     f"({len(fed['chats'])} groups, {len(fed['bans'])} bans)")
    await update.message.reply_html("\n".join(lines))


# ------------------------------------------------------------ export / import / settings / log


async def export_cmd(update, context):
    if not await _require_admin(update, context):
        return
    import io
    ch = _chat(update.effective_chat.id)
    data = json.dumps(ch, ensure_ascii=False, indent=1).encode("utf-8")
    await update.message.reply_document(
        document=io.BytesIO(data),
        filename=f"management_{update.effective_chat.id}.json",
        caption="🌹 Group management settings — import them in another "
                "group with /import (reply to this file).")


async def import_cmd(update, context):
    if not await _require_admin(update, context):
        return
    msg = update.message
    doc = msg.reply_to_message.document if msg.reply_to_message else None
    if not doc or not (doc.file_name or "").endswith(".json"):
        await update.message.reply_text(
            "Reply to a management JSON file (from /export) with /import.")
        return
    try:
        tg_file = await doc.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        await update.message.reply_text(f"❌ Couldn't read that file: {e}")
        return
    if not isinstance(data, dict):
        await update.message.reply_text("❌ That file isn't a settings export.")
        return
    ch = _chat(update.effective_chat.id)
    for k, v in data.items():
        if k in _chat_defaults():
            ch[k] = v
    ch["fed_id"] = None  # never import another group's federation
    _save_state()
    await update.message.reply_text("🌹 Settings imported.")


async def msettings_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text(
            "🌹 Group management works in groups. Add me to a group as "
            "admin and use /msettings there.\n\n"
            "Core commands: /ban /kick /mute /warn /purge /pin /rules "
            "/save /filter /lock /setwelcome /setflood /addblacklist "
            "/report /afk /approve /newfed /export")
        return
    ch = _chat(update.effective_chat.id)
    locks_on = [LOCK_TYPES[k] for k in ch["locks"]]
    lines = [
        f"🌹 <b>Management settings — {_html(update.effective_chat.title or 'this group')}</b>\n",
        f"Rules: {'set' if ch['rules'] else 'not set'}",
        f"Welcome: {'on' if ch['welcome']['enabled'] else 'off'}",
        f"Goodbye: {'on' if ch['goodbye']['enabled'] else 'off'}",
        f"Captcha: {'on' if ch['captcha']['enabled'] else 'off'} "
        f"(kick after {_fmt_duration(ch['captcha']['kick_time'])})",
        f"Antiflood: {'on' if ch['flood']['limit'] else 'off'}"
        + (f" ({ch['flood']['limit']}/10s → {ch['flood']['mode']})" if ch['flood']['limit'] else ""),
        f"Warns: {ch['warn_limit']} → {_warn_action_text(ch['warn_mode'])}",
        f"Blacklist: {len(ch['blacklist']['words'])} word(s) → {ch['blacklist']['mode']}",
        f"Locks: {', '.join(locks_on) if locks_on else 'none'}",
        f"Notes: {len(ch['notes'])} · Filters: {len(ch['filters'])}",
        f"Approved: {len(ch['approved'])} user(s)",
        f"Reports: {'on' if ch['report'] else 'off'}",
        f"Federation: {_fed(ch['fed_id'])['name'] if ch['fed_id'] and _fed(ch['fed_id']) else 'none'}",
        f"Log channel: {'set' if ch['log_channel'] else 'not set'}",
        "\nChange things with /setwelcome /setflood /setwarnlimit "
        "/setcaptcha /lock /addblacklist /setrules /setlog …",
    ]
    await update.message.reply_html("\n".join(lines))


async def setlog_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /setlog <channel id or @channel>\n"
            "The bot must be an admin in that channel. "
            "Use /unsetlog to stop logging.")
        return
    raw = context.args[0]
    try:
        chat_id = int(raw)
    except ValueError:
        chat_id = raw
    try:
        await context.bot.send_message(
            chat_id, "🌹 Management log channel set — moderation actions "
                     "will be logged here.")
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(
            f"❌ I can't post there: {e}\nMake me an admin in that channel first.")
        return
    ch = _chat(update.effective_chat.id)
    ch["log_channel"] = chat_id
    _save_state()
    await update.message.reply_text("🌹 Log channel set.")


async def unsetlog_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["log_channel"] = None
    _save_state()
    await update.message.reply_text("🌹 Log channel removed.")


# ------------------------------------------------------------ group message pipeline


async def group_message(update, context):
    """Every group text message passes through here (group 0):
    flood -> blacklist -> locks. A hit deletes/acts and stops the
    message reaching other handlers (downloaders, AI chat)."""
    msg = update.message
    if not msg or not _group_only(update):
        return
    if not msg.text:
        # Non-text messages can still break locks (photo, sticker...).
        if await lock_check(update, context):
            raise ApplicationHandlerStop
        return
    if msg.text.startswith("/"):
        return  # commands are handled by their own handlers
    if await flood_check(update, context):
        raise ApplicationHandlerStop
    if await blacklist_check(update, context):
        raise ApplicationHandlerStop
    if await lock_check(update, context):
        raise ApplicationHandlerStop
    # Passive features (never stop the message).
    await afk_check(update, context)
    await filter_trigger(update, context)
    await hashtag_note(update, context)


def register(app):
    cmds = [
        ("ban", ban_cmd), ("unban", unban_cmd), ("kick", kick_cmd),
        ("mute", mute_cmd), ("unmute", unmute_cmd),
        ("tmute", tmute_cmd), ("tban", tban_cmd), ("kickme", kickme_cmd),
        ("promote", promote_cmd), ("demote", demote_cmd),
        ("admins", admins_cmd),
        ("warn", warn_cmd), ("unwarn", unwarn_cmd), ("warns", warns_cmd),
        ("rmwarn", rmwarn_cmd), ("setwarnlimit", setwarnlimit_cmd),
        ("setwarnmode", setwarnmode_cmd),
        ("purge", purge_cmd), ("del", del_cmd),
        ("pin", pin_cmd), ("unpin", unpin_cmd), ("unpinall", unpinall_cmd),
        ("rules", rules_cmd), ("setrules", setrules_cmd),
        ("clearrules", clearrules_cmd),
        ("save", save_cmd), ("get", get_cmd), ("clear", clear_cmd),
        ("notes", notes_cmd), ("clearall", clearall_cmd),
        ("filter", filter_cmd), ("stop", stop_cmd),
        ("filters", filters_cmd), ("stopall", stopall_cmd),
        ("lock", lock_cmd), ("unlock", unlock_cmd),
        ("locks", locks_cmd), ("locktypes", locktypes_cmd),
        ("setwelcome", setwelcome_cmd), ("setgoodbye", setgoodbye_cmd),
        ("welcome", welcome_cmd), ("goodbye", goodbye_cmd),
        ("resetwelcome", resetwelcome_cmd),
        ("resetgoodbye", resetgoodbye_cmd),
        ("setcaptcha", setcaptcha_cmd),
        ("setflood", setflood_cmd), ("setfloodmode", setfloodmode_cmd),
        ("addblacklist", addblacklist_cmd),
        ("rmblacklist", rmblacklist_cmd), ("blacklist", blacklist_cmd),
        ("unblacklistall", unblacklistall_cmd),
        ("setblacklistmode", setblacklistmode_cmd),
        ("report", report_cmd), ("setreport", setreport_cmd),
        ("afk", afk_cmd),
        ("approve", approve_cmd), ("unapprove", unapprove_cmd),
        ("approved", approved_cmd),
        ("newfed", newfed_cmd), ("delfed", delfed_cmd),
        ("joinfed", joinfed_cmd), ("leavefed", leavefed_cmd),
        ("fban", fban_cmd), ("unfban", unfban_cmd),
        ("fedinfo", fedinfo_cmd), ("fedlist", fedlist_cmd),
        ("export", export_cmd), ("import", import_cmd),
        ("msettings", msettings_cmd),
        ("setlog", setlog_cmd), ("unsetlog", unsetlog_cmd),
    ]
    for name, fn in cmds:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(captcha_callback, pattern="^mg:"))
    app.add_handler(MessageHandler(
        filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member_handler))
    app.add_handler(MessageHandler(
        filters.StatusUpdate.LEFT_CHAT_MEMBER, left_member_handler))
    # Group text/non-text moderation pipeline (group 0).
    # NOTE: commands are excluded at the FILTER level, so the pipeline
    # can never swallow a /command. Without this, group_message (group 0)
    # runs before command handlers registered after management
    # (alphabetically later, e.g. mfs) and a flood/blacklist/lock hit
    # would raise ApplicationHandlerStop and silently kill /bkash, /mfs,
    # etc. in groups — while /info (registered BEFORE management) still
    # worked. The startswith('/') guard inside group_message stays as a
    # second layer of defence. Non-text media still reaches lock_check
    # because filters.COMMAND only matches text commands.
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & ~filters.COMMAND, group_message))
