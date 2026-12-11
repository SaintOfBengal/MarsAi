"""Education category: /pron — English word lookup.

Free Dictionary API (https://api.dictionaryapi.dev, no key):
one request returns the word, IPA pronunciation, audio clips,
and definitions with examples. Syllable breakdown is a
vowel-group heuristic on the word itself (approximate — English
spelling is irregular, so it is presented as a breakdown aid,
not a perfect split).

/pron <word> — look a word up.
/pron (reply to a message) — look up the first word of it.

Audio is downloaded by the bot and sent as an audio message
(the clips are small, ~10 KB). The dictionary API's own audio
links are often dead (they 403/404 now), so when the API clip
fails the bot falls back to Google Translate TTS, which reads
the word aloud. If both fail, the text answer says so.
"""
import asyncio
import io
import re

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

API = "https://api.dictionaryapi.dev/api/v2/entries/en/{}"
MAX_DEFINITIONS = 2
MAX_MEANINGS = 2

VOWELS = "aeiouy"


def _syllables(word: str):
    """Split a word into syllables by vowel group. Approximate —
    English spelling is irregular (hiatus, silent letters), so a
    few words will still split imperfectly."""
    w = word.lower()
    groups = []
    i = 0
    while i < len(w):
        if w[i] in VOWELS:
            j = i
            while j < len(w) and w[j] in VOWELS:
                j += 1
            groups.append((i, j))
            i = j
        else:
            i += 1
    if not groups:
        return [word]
    # Silent final "e" is not its own syllable.
    if (len(groups) > 1 and groups[-1][1] == len(w)
            and w[groups[-1][0]:groups[-1][1]] == "e"):
        groups = groups[:-1]
    # Hiatus: "ia" almost always splits (pro-nun-ci-a-tion,
    # me-di-a); "io" splits too, except in -tion / -sion.
    expanded = []
    for (a, b) in groups:
        text = w[a:b]
        if "ia" in text:
            k = a + text.index("ia") + 1
            expanded.append((a, k))
            expanded.append((k, b))
        elif "io" in text and (a == 0 or w[a - 1] not in "ts"):
            k = a + text.index("io") + 1
            expanded.append((a, k))
            expanded.append((k, b))
        else:
            expanded.append((a, b))
    groups = expanded
    bounds = []
    for k in range(len(groups) - 1):
        a_end = groups[k][1]
        b_start = groups[k + 1][0]
        gap = b_start - a_end
        if gap <= 1:
            bounds.append(a_end)
        else:
            bounds.append(a_end + gap - 1)
    parts, prev = [], 0
    for b in bounds:
        parts.append(w[prev:b])
        prev = b
    parts.append(w[prev:])
    parts = [p for p in parts if p]
    # Syllabic -le: table, bottle, apple, puzzle, available →
    # ta-ble, bot-tle, ap-ple, puz-zle, a-vai-la-ble.
    last = parts[-1]
    if len(last) > 3 and last.endswith("le") and last[-3] in "bcdfgkptvz":
        parts = parts[:-1] + [last[:-3], last[-3:]]
    return parts


def _first_word(text: str):
    m = re.search(r"[A-Za-z][A-Za-z'\-]*", text or "")
    return m.group(0) if m else ""


def _fetch_audio(word: str, audio_url):
    """Pronunciation audio. Tries the dictionary API's clip first,
    then Google Translate TTS (free, no key). Returns MP3 bytes
    or None."""
    import requests
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"}
    if audio_url:
        try:
            r = requests.get(audio_url, timeout=20)
            if (r.status_code == 200
                    and "audio" in (r.headers.get("Content-Type") or "")
                    and len(r.content) > 1000):
                return r.content
        except Exception:
            pass
    try:
        r = requests.get(
            "https://translate.google.com/translate_tts",
            params={"ie": "UTF-8", "q": word, "tl": "en",
                    "client": "tw-ob"},
            headers=ua, timeout=20)
        if r.status_code == 200 and len(r.content) > 1000:
            return r.content
    except Exception:
        pass
    return None


def _lookup(word: str):
    """Returns (entry_dict, audio_bytes_or_None).
    Raises RuntimeError with a friendly message on failure."""
    import requests
    try:
        r = requests.get(API.format(word.lower()), timeout=20)
    except Exception as e:
        raise RuntimeError(
            "The dictionary didn't answer — check the connection "
            "and try again.") from e
    if r.status_code == 404:
        raise RuntimeError(
            f"I couldn't find '{word}' in the dictionary. "
            "Check the spelling and try again.")
    if r.status_code != 200:
        raise RuntimeError(
            f"The dictionary returned an error ({r.status_code}). "
            "Try again.")
    try:
        entry = r.json()[0]
    except (ValueError, IndexError, KeyError):
        raise RuntimeError(
            "The dictionary returned an unreadable response.") from None
    audio_url = None
    for p in entry.get("phonetics", []):
        if p.get("audio"):
            audio_url = p["audio"]
            break
    return entry, _fetch_audio(word, audio_url)


def _render(entry: dict, word: str) -> str:
    display = entry.get("word") or word
    phonetic = ""
    for p in entry.get("phonetics", []):
        if p.get("text"):
            phonetic = p["text"]
            break
    syl = _syllables(display)
    lines = [f"📚 {display}"]
    if phonetic:
        lines.append(f"🔊 {phonetic}")
    lines.append(f"Syllables: {' • '.join(syl)} ({len(syl)})")
    lines.append("")
    shown = 0
    for meaning in entry.get("meanings", []):
        if shown >= MAX_MEANINGS:
            break
        defs = meaning.get("definitions", [])
        if not defs:
            continue
        shown += 1
        pos = meaning.get("partOfSpeech") or "definition"
        lines.append(f"📖 {pos}")
        for i, d in enumerate(defs[:MAX_DEFINITIONS], 1):
            text = (d.get("definition") or "").strip()
            if len(text) > 200:
                text = text[:200] + "…"
            lines.append(f"{i}. {text}")
            example = (d.get("example") or "").strip()
            if example:
                if len(example) > 120:
                    example = example[:120] + "…"
                lines.append(f"   e.g. “{example}”")
        lines.append("")
    if not shown:
        lines.append("No definitions found.")
    return "\n".join(lines).strip()


async def pron_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    word = _first_word(text)
    if not word:
        await update.message.reply_text(
            "Usage: /pron <word>\nExample: /pron hello\n\n"
            "Or reply to a message with /pron.\n\n"
            "Shows IPA pronunciation, syllable breakdown, "
            "definitions, and audio."
        )
        return
    status = await update.message.reply_text(f"📚 Looking up {word}...")
    try:
        entry, audio = await asyncio.to_thread(_lookup, word)
        await status.edit_text(_render(entry, word))
        if audio:
            try:
                await update.message.reply_audio(
                    audio=io.BytesIO(audio),
                    filename=f"{word}.mp3",
                    caption=f"🔊 {word}")
            except Exception:
                pass
        else:
            await update.message.reply_text(
                "🔇 No audio clip for this word.")
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("pron", pron_cmd))
