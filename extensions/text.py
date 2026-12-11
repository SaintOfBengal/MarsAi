"""Text tools: short link, styles, base64, translator. Moved verbatim from util_hub.py."""
import asyncio
import base64

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes


async def short_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /short <link>")
        return
    try:
        import requests
        # Blocking HTTP — run off the event loop or the whole bot
        # freezes for up to 15s while is.gd answers.
        r = await asyncio.to_thread(
            requests.get, "https://is.gd/create.php",
            params={"format": "simple", "url": context.args[0]}, timeout=15)
        await update.message.reply_text(f"🔗 Short link: {r.text.strip()}" if r.text.startswith("http") else f"❌ Couldn't shorten it: {r.text[:200]}")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


async def tr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /tr en|bn <text>\nExample: /tr en|bn Hello, how are you?")
        return
    pair = context.args[0]
    text = " ".join(context.args[1:])
    try:
        import requests
        # Blocking HTTP — run off the event loop (see short_cmd).
        # NOTE: .json() runs on the Response AFTER the await — it
        # cannot be chained onto the coroutine.
        resp = await asyncio.to_thread(
            requests.get,
            "https://api.mymemory.translated.net/get",
            params={"q": text, "langpair": pair},
            timeout=15,
        )
        r = resp.json()
        out = r.get("responseData", {}).get("translatedText", "")
        await update.message.reply_text(f"🌍 {pair}\n\n{out}" if out else "❌ Couldn't translate that.")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


async def b64e_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /b64e <text>")
        return
    text = " ".join(context.args)
    await update.message.reply_text(base64.b64encode(text.encode()).decode())


async def b64d_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /b64d <base64>")
        return
    try:
        await update.message.reply_text(base64.b64decode(context.args[0]).decode())
    except Exception as e:
        await update.message.reply_text(f"❌ Invalid base64: {e}")


async def style_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /style <text>\nExample: /style Mars")
        return
    text = " ".join(context.args)
    bold_map = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳")
    mono_map = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣")
    await update.message.reply_text(f"✨ Styles for: {text}\n\n1. {text.translate(bold_map)}\n2. {text.translate(mono_map)}\n3. {text.upper()}\n4. {text.lower()}")


def register(app):
    app.add_handler(CommandHandler("short", short_cmd))
    app.add_handler(CommandHandler("tr", tr_cmd))
    app.add_handler(CommandHandler("b64e", b64e_cmd))
    app.add_handler(CommandHandler("b64d", b64d_cmd))
    app.add_handler(CommandHandler("style", style_cmd))
