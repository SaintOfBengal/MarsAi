"""General utilities: ID, time, crypto, GitHub, IP, domain, convert.
(/help now lives in extensions/ai.py as the AI feature Q&A, and
/kang now lives in extensions/sticker.py as real packs via Bot API.)
Moved verbatim from util_hub.py."""
import asyncio
import html
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # /id with an argument looks THAT user up instead of yourself:
    # /id @username or /id 123456789. Bot API getChat() only sees
    # people who already talked to the bot, so strangers fall back
    # to MTProto ResolveUsername (any public @username) when it is
    # set up; without it the error says so plainly.
    if context.args:
        arg = context.args[0].strip()
        target = arg.lstrip("@")
        uid = None
        uname = None
        name = None
        try:
            if target.isdigit():
                chat = await context.bot.get_chat(int(target))
            else:
                chat = await context.bot.get_chat(target)
            uid = chat.id
            uname = getattr(chat, "username", None)
            name = " ".join(p for p in
                            (getattr(chat, "first_name", ""),
                             getattr(chat, "last_name", "")) if p) or None
        except Exception:
            try:
                from extensions import mtproto as _mt
                if _mt.available():
                    resolved = await _mt.resolve_user(
                        int(target) if target.isdigit() else target,
                        username=None if target.isdigit() else target)
                    if resolved is not None:
                        uid = resolved["id"]
                        uname = resolved["username"]
                        name = " ".join(p for p in
                                        (resolved["first_name"],
                                         resolved["last_name"]) if p) or None
            except Exception:
                pass
        if uid is None:
            await update.message.reply_text(
                f"❌ Couldn't find @{html.escape(target)} — check the "
                "username/ID. The Bot API only sees people who already "
                "talked to the bot; looking up any public @username "
                "needs MTProto (api/telegram_api.txt + telethon, "
                "check /mtstatus).",
                parse_mode="HTML",
            )
            return
        lines = [f"🆔 ID: <code>{uid}</code>"]
        if uname:
            lines.append(f"👤 @{html.escape(uname)}")
        if name:
            lines.append(f"📛 {html.escape(name)}")
        lines.append(f"💬 Chat ID: <code>{update.effective_chat.id}</code>")
        await update.message.reply_text("\n".join(lines),
                                        parse_mode="HTML")
        return
    u = update.effective_user
    # HTML + escaped username: a username with "_" broke the old
    # legacy-Markdown version (BadRequest "can't parse entities").
    await update.message.reply_text(
        f"🆔 Your ID: <code>{u.id}</code>\n👤 @{html.escape(u.username or '—')}\n💬 Chat ID: <code>{update.effective_chat.id}</code>",
        parse_mode="HTML",
    )


async def crypto_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /crypto <symbol>\nExample: /crypto btc")
        return
    sym = context.args[0].lower()
    mapping = {"btc": "bitcoin", "eth": "ethereum", "usdt": "tether", "bnb": "binancecoin", "sol": "solana", "xrp": "ripple", "doge": "dogecoin"}
    coin = mapping.get(sym, sym)
    try:
        import requests
        # Blocking HTTP — run off the event loop or the whole bot
        # freezes for up to 15s while CoinGecko answers.
        resp = await asyncio.to_thread(
            requests.get,
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": coin, "vs_currencies": "usd,bdt", "include_24hr_change": "true"},
            timeout=15,
        )
        r = resp.json()
        if coin not in r:
            await update.message.reply_text(f"❌ Coin '{sym}' not found. Try /crypto btc")
            return
        d = r[coin]
        await update.message.reply_text(
            f"🪙 {coin.upper()} ({sym.upper()})\n💵 ${d.get('usd', '—')}\n🇧🇩 ৳{d.get('bdt', '—')}\n📈 24h: {d.get('usd_24h_change', 0):.2f}%"
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


async def github_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /github <username> [repo]\n"
            "Example: /github torvalds\n"
            "Example: /github torvalds linux\n"
            "A full link works too: /github https://github.com/Poko-Apps")
        return
    # Accept a bare username, user/repo, or a full github.com link.
    raw = " ".join(context.args).strip()
    owner = repo = None
    m = re.match(
        r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)(?:/([^/\s]+?))?(?:\.git)?/?$",
        raw, re.IGNORECASE)
    if m:
        owner = m.group(1)
        repo = m.group(2) or None
    elif "/" in raw and len(raw.split()) == 1:
        owner, repo = raw.split("/", 1)
        repo = repo or None
    elif len(context.args) >= 2:
        owner, repo = context.args[0], context.args[1]
    else:
        owner = context.args[0]
    if not owner:
        await update.message.reply_text("❌ Give me a GitHub username or a github.com link.")
        return
    try:
        import requests
        from extensions.common import (
            github_headers, github_rate_limit_message)
        # Blocking HTTP — run off the event loop (see crypto_cmd).
        if repo:
            url = f"https://api.github.com/repos/{owner}/{repo}"
        else:
            url = f"https://api.github.com/users/{owner}"
        resp = await asyncio.to_thread(
            requests.get, url, headers=github_headers(), timeout=15)
        if resp.status_code == 403:
            friendly = github_rate_limit_message(resp)
            await update.message.reply_text(
                friendly or "❌ GitHub refused the request (403).")
            return
        if resp.status_code == 404:
            what = f"{owner}/{repo}" if repo else owner
            await update.message.reply_text(
                f"❌ GitHub: '{what}' not found — check the name, "
                "or it may be private.")
            return
        if resp.status_code != 200:
            await update.message.reply_text(
                f"❌ GitHub returned an error ({resp.status_code}). "
                "Try again in a bit.")
            return
        r = resp.json()
        if repo:
            await update.message.reply_text(
                f"🐙 {r.get('full_name')}\n⭐ {r.get('stargazers_count')} stars | 🍴 {r.get('forks_count')} forks\n📝 {r.get('description') or ''}\n🔗 {r.get('html_url')}"
            )
        else:
            await update.message.reply_text(
                f"🐙 {r.get('login')} - {r.get('name') or ''}\n👥 {r.get('followers')} followers | {r.get('following')} following\n📦 {r.get('public_repos')} public repos\n🔗 {r.get('html_url')}"
            )
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


async def time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tz_name = context.args[0] if context.args else "Asia/Dhaka"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        await update.message.reply_text("❌ Unknown timezone. Try /time Asia/Dhaka")
        return
    now = datetime.now(tz)
    utc = datetime.now(timezone.utc)
    await update.message.reply_text(
        f"🕐 {tz_name}\n{now.strftime('%A, %d %B %Y - %I:%M %p')}\n\n🌍 UTC: {utc.strftime('%H:%M')}"
    )


async def domain_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /domain <domain>\nExample: /domain google.com")
        return
    dom = context.args[0].lower().replace("https://", "").replace("http://", "").split("/")[0]
    try:
        import requests
        # Blocking HTTP — run off the event loop (see crypto_cmd).
        r = await asyncio.to_thread(
            requests.get, f"https://rdap.org/domain/{dom}", timeout=15)
        if r.status_code != 200:
            await update.message.reply_text(f"❌ Domain '{dom}' not found or RDAP blocked it.")
            return
        d = r.json()
        await update.message.reply_text(
            f"🌐 {d.get('ldhName', dom)}\nStatus: {', '.join(d.get('status', [])) or '—'}\nRegistrar: {(d.get('entities') or [{}])[0].get('vcardArray', [[], [], [], []])[1][0][3] if d.get('entities') else '—'}"
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


async def convert_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 3:
        await update.message.reply_text("Usage: /convert 100 USD BDT\nOr: /convert 5 km m")
        return
    try:
        amount = float(context.args[0])
        frm, to = context.args[1].upper(), context.args[2].upper()
        # Currency first
        import requests
        # Blocking HTTP — run off the event loop (see crypto_cmd).
        r = await asyncio.to_thread(
            requests.get,
            f"https://api.frankfurter.app/latest?amount={amount}&from={frm}&to={to}",
            timeout=15)
        if r.status_code == 200 and to in r.json().get("rates", {}):
            await update.message.reply_text(f"💱 {amount} {frm} = {r.json()['rates'][to]} {to}")
            return
        # Simple length / weight
        units = {"km": 1000, "m": 1, "cm": 0.01, "kg": 1000, "g": 1, "lb": 453.592}
        f, t = context.args[1].lower(), context.args[2].lower()
        if f in units and t in units:
            await update.message.reply_text(f"🔄 {amount} {f} = {amount * units[f] / units[t]} {t}")
        else:
            await update.message.reply_text("❌ Couldn't convert that. Try /convert 100 USD BDT")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


def register(app):
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("crypto", crypto_cmd))
    app.add_handler(CommandHandler("github", github_cmd))
    app.add_handler(CommandHandler("time", time_cmd))
    # /ip lives in extensions/network.py now (ASN/ISP/location/fraud).
    app.add_handler(CommandHandler("domain", domain_cmd))
    app.add_handler(CommandHandler("convert", convert_cmd))
    # /kang lives in extensions/sticker.py now (real packs via Bot API).
