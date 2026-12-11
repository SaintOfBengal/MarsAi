"""Decoder category: /de — encode and decode text, many formats.

/de <text> shows the text encoded in every format at once
(Base32, Base64, Base85, ASCII85, Binary, Hex, Octal, Unicode,
ROT13, URL). If the input itself decodes cleanly as Base64,
Base32, Hex, or URL-encoded text, the decoded form is shown too
— so /de works both ways. Reply to a message with /de to
decode/encode that message instead.

Pure Python standard library, no network, no key. The older
/b64e and /b64d commands in extensions/text.py are kept as-is.
"""
import base64
import codecs
from urllib.parse import quote, unquote

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

MAX_INPUT = 500
MAX_FIELD = 200


def _truncate(value: str) -> str:
    if len(value) > MAX_FIELD:
        return value[:MAX_FIELD] + "…"
    return value


def _encodings(text: str):
    """(name, encoded) for every format."""
    b = text.encode("utf-8")
    return [
        ("Base64", base64.b64encode(b).decode()),
        ("Base32", base64.b32encode(b).decode()),
        ("Base85", base64.b85encode(b).decode()),
        ("ASCII85", base64.a85encode(b).decode()),
        ("Hex", b.hex()),
        ("Octal", " ".join(format(c, "03o") for c in b)),
        ("Binary", " ".join(format(c, "08b") for c in b)),
        ("Unicode", "".join(f"\\u{ord(ch):04x}" for ch in text)),
        ("ROT13", codecs.encode(text, "rot_13")),
        ("URL", quote(text)),
    ]


def _printable(s: str) -> bool:
    return all(32 <= ord(c) < 127 or c in "\n\r\t" for c in s)


def _try_decodes(text: str):
    """(format, decoded) for every decoding that succeeds and
    gives clean printable text different from the input."""
    s = text.strip()
    found = []
    try:
        dec = base64.b64decode(s + "=" * (-len(s) % 4),
                               validate=True).decode("utf-8")
        if dec != s and _printable(dec):
            found.append(("Base64", dec))
    except Exception:
        pass
    try:
        if len(s) >= 4 and len(s) % 2 == 0 and all(
                c in "0123456789abcdefABCDEF" for c in s):
            dec = bytes.fromhex(s).decode("utf-8")
            if dec != s and _printable(dec):
                found.append(("Hex", dec))
    except Exception:
        pass
    try:
        dec = base64.b32decode(
            s.upper() + "=" * (-len(s) % 8)).decode("utf-8")
        if dec != s and _printable(dec):
            found.append(("Base32", dec))
    except Exception:
        pass
    try:
        dec = unquote(s)
        if dec != s:
            found.append(("URL", dec))
    except Exception:
        pass
    return found


def _render(text: str) -> str:
    lines = [f"🔐 {text if len(text) <= 60 else text[:60] + '…'}", ""]
    for name, value in _encodings(text):
        lines.append(f"{name}: {_truncate(value)}")
    decoded = _try_decodes(text)
    if decoded:
        lines.append("")
        lines.append("🔓 Looks encoded — decoded:")
        for name, value in decoded:
            lines.append(f"Decoded ({name}): {_truncate(value)}")
    return "\n".join(lines)


async def de_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /de <text>\nExample: /de Hello World\n\n"
            "Or reply to a message with /de.\n\n"
            "Shows Base32, Base64, Base85, ASCII85, Binary, Hex, "
            "Octal, Unicode, ROT13, and URL forms — and decodes "
            "the text too if it looks encoded."
        )
        return
    if len(text) > MAX_INPUT:
        await update.message.reply_text(
            "❌ That text is too long — keep it under "
            f"{MAX_INPUT} characters."
        )
        return
    # Plain text, no parse mode: encodings can contain *, _, ` etc.
    await update.message.reply_text(_render(text))


def register(app):
    app.add_handler(CommandHandler("de", de_cmd))
