"""Fun & Random — jokes, facts, dice, coin flip, 8-ball, choose.

/fun — menu with inline buttons.
/fun 8ball <question> — magic 8-ball answer.
/fun choose <a> <b> <c> — pick one at random.
/8ball <question> — magic 8-ball alias.

Sources (all free, NO keys, NO signup — fully apiless):
- Jokes: Official Joke API (official-joke-api.appspot.com).
- Facts: Useless Facts API (uselessfacts.jsph.pl).
Both have built-in local fallbacks if the API is unreachable.
Everything else (dice, coin, 8-ball, choose) is local.
"""
import asyncio
import html
import random

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

JOKE_URL = "https://official-joke-api.appspot.com/random_joke"
FACT_URL = "https://uselessfacts.jsph.pl/api/v2/facts/random"

FALLBACK_JOKES = [
    ("Why do programmers prefer dark mode?",
     "Because light attracts bugs!"),
    ("Why did the developer go broke?",
     "Because he used up all his cache!"),
    ("Why do Java developers wear glasses?",
     "Because they don't C#!"),
    ("How many programmers does it take to change a light bulb?",
     "None — that's a hardware problem!"),
    ("Why did the programmer quit his job?",
     "Because he didn't get arrays!"),
    ("There are only 10 types of people in the world:",
     "those who understand binary and those who don't."),
    ("Why did the database administrator leave his wife?",
     "She had one too many relationships."),
    ("A SQL query walks into a bar, sees two tables and asks...",
     "\"Mind if I join you?\""),
    ("Why do programmers always mix up Halloween and Christmas?",
     "Because Oct 31 == Dec 25!"),
    ("What do you call a fish without eyes?",
     "A fsh!"),
    ("Why did the scarecrow win an award?",
     "Because he was outstanding in his field!"),
    ("I told my wife she was drawing her eyebrows too high.",
     "She looked surprised."),
    ("Why don't scientists trust atoms?",
     "Because they make up everything!"),
    ("What did the ocean say to the beach?",
     "Nothing, it just waved!"),
    ("Why did the coffee file a police report?",
     "It got mugged!"),
    ("How does a penguin build its house?",
     "Igloos it together!"),
]

FALLBACK_FACTS = [
    "Honey never spoils. Archaeologists found pots of honey in "
    "ancient Egyptian tombs over 3,000 years old that were still "
    "perfectly edible.",
    "Octopuses have three hearts.",
    "Bananas are berries, but strawberries are not.",
    "A day on Venus is longer than a year on Venus.",
    "The first computer bug was a real moth, found taped into a "
    "logbook in 1947.",
    "There are more possible chess games than atoms in the "
    "observable universe.",
    "The dot over the letters \"i\" and \"j\" is called a tittle.",
    "Wombat poop is cube-shaped.",
    "The Eiffel Tower grows about 15 cm taller in summer, because "
    "the iron expands in the heat.",
    "Hot water can freeze faster than cold water — the Mpemba effect.",
    "The Moon is drifting away from Earth at about 3.8 cm per year.",
    "A single cloud can weigh more than a million pounds.",
    "The oldest known living tree, a bristlecone pine, is nearly "
    "5,000 years old.",
    "Sharks existed before trees.",
    "Your body produces about 25 million new cells every second.",
    "The first oranges weren't orange — they were green.",
]

EIGHT_BALL_ANSWERS = [
    "It is certain.",
    "It is decidedly so.",
    "Without a doubt.",
    "Yes definitely.",
    "You may rely on it.",
    "As I see it, yes.",
    "Most likely.",
    "Outlook good.",
    "Yes.",
    "Signs point to yes.",
    "Reply hazy, try again.",
    "Ask again later.",
    "Better not tell you now.",
    "Cannot predict now.",
    "Concentrate and ask again.",
    "Don't count on it.",
    "My reply is no.",
    "My sources say no.",
    "Outlook not so good.",
    "Very doubtful.",
]

DICE_FACES = ["⚀", "⚁", "⚂", "⚃", "⚄", "⚅"]


def _get_json(url, timeout=15):
    r = requests.get(url, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"API returned {r.status_code}")
    return r.json()


def _fetch_joke():
    """(setup, punchline) from the Joke API, or a local fallback."""
    try:
        d = _get_json(JOKE_URL)
        setup = (d.get("setup") or "").strip()
        punch = (d.get("punchline") or "").strip()
        if setup and punch:
            return setup, punch
    except Exception:
        pass
    return random.choice(FALLBACK_JOKES)


def _fetch_fact():
    """A random fact from the Facts API, or a local fallback."""
    try:
        d = _get_json(FACT_URL)
        text = (d.get("text") or "").strip()
        if text:
            return text
    except Exception:
        pass
    return random.choice(FALLBACK_FACTS)


# ---- Keyboards ----

def _menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("😂 Joke", callback_data="fun:joke"),
         InlineKeyboardButton("💡 Fact", callback_data="fun:fact")],
        [InlineKeyboardButton("🎲 Dice", callback_data="fun:dice"),
         InlineKeyboardButton("🪙 Coin Flip", callback_data="fun:coin")],
        [InlineKeyboardButton("🎱 8-Ball", callback_data="fun:8ball"),
         InlineKeyboardButton("🎯 Choose", callback_data="fun:choose")],
    ])


def _result_kb(again_label, again_cb):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(again_label, callback_data=again_cb)],
        [InlineKeyboardButton("« Back", callback_data="fun:menu")],
    ])


MENU_TEXT = (
    "🎉 <b>Fun &amp; Random</b>\n\n"
    "Pick something fun — jokes, facts, dice, coin flips, "
    "the magic 8-ball and more.\n\n"
    "<i>Tip: /fun 8ball &lt;question&gt; asks the 8-ball, "
    "and /fun choose &lt;a&gt; &lt;b&gt; &lt;c&gt; picks one for you.</i>"
)


# ---- Result builders ----

def _joke_text(setup, punch):
    return (
        "😂 <b>Joke</b>\n\n"
        f"{html.escape(setup)}\n\n"
        f"<b>{html.escape(punch)}</b>"
    )


def _fact_text(fact):
    return (
        "💡 <b>Did you know?</b>\n\n"
        f"{html.escape(fact)}"
    )


def _dice_text(n):
    return (
        "🎲 <b>Dice Roll</b>\n\n"
        f"<b>{DICE_FACES[n - 1]}  {n}</b>\n\n"
        f"<i>You rolled a {n}!</i>"
    )


def _coin_text(heads):
    face = "🪙 <b>Heads!</b>" if heads else "🪙 <b>Tails!</b>"
    return (
        "🪙 <b>Coin Flip</b>\n\n"
        f"{face}\n\n"
        f"<i>The coin landed on {'heads' if heads else 'tails'}.</i>"
    )


def _eightball_text(question, answer):
    return (
        "🎱 <b>Magic 8-Ball</b>\n\n"
        f"❓ <i>{html.escape(question)}</i>\n\n"
        f"🔮 <b>{html.escape(answer)}</b>"
    )


def _choose_text(options, picked):
    shown = "  ·  ".join(html.escape(o) for o in options)
    return (
        "🎯 <b>Choose</b>\n\n"
        f"Options: {shown}\n\n"
        f"👉 <b>{html.escape(picked)}</b>"
    )


def _choose_usage():
    return (
        "🎯 <b>Choose</b>\n\n"
        "Let me pick one for you!\n\n"
        "Usage:\n"
        "<code>/fun choose pizza burger pasta</code>\n"
        "or with commas:\n"
        "<code>/fun choose pizza, burger, pasta</code>"
    )


def _split_options(text):
    """Split choose options: commas first (for multi-word options),
    otherwise whitespace."""
    if "," in text:
        return [o.strip() for o in text.split(",") if o.strip()]
    return [o for o in text.split() if o]


# ---- Handlers ----

async def fun_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    # /fun 8ball <question>
    if args and args[0].lower() == "8ball":
        question = " ".join(args[1:]).strip()
        if not question:
            await update.message.reply_text(
                "🎱 <b>Magic 8-Ball</b>\n\n"
                "Ask me something!\n"
                "<code>/fun 8ball will I pass my exam?</code>",
                parse_mode="HTML")
            return
        await update.message.reply_text(
            _eightball_text(question, random.choice(EIGHT_BALL_ANSWERS)),
            parse_mode="HTML")
        return
    # /fun choose <a> <b> <c>
    if args and args[0].lower() == "choose":
        options = _split_options(" ".join(args[1:]))
        if len(options) < 2:
            await update.message.reply_text(
                _choose_usage(), parse_mode="HTML")
            return
        await update.message.reply_text(
            _choose_text(options, random.choice(options)),
            parse_mode="HTML")
        return
    # /fun — menu.
    await update.message.reply_text(
        MENU_TEXT, parse_mode="HTML", reply_markup=_menu_kb())


async def eightball_cmd(update: Update,
                        context: ContextTypes.DEFAULT_TYPE):
    question = " ".join(context.args or []).strip()
    if not question:
        await update.message.reply_text(
            "🎱 <b>Magic 8-Ball</b>\n\n"
            "Ask me something!\n"
            "<code>/8ball will I pass my exam?</code>",
            parse_mode="HTML")
        return
    await update.message.reply_text(
        _eightball_text(question, random.choice(EIGHT_BALL_ANSWERS)),
        parse_mode="HTML")


async def _show_joke(q):
    setup, punch = await asyncio.to_thread(_fetch_joke)
    await q.edit_message_text(
        _joke_text(setup, punch), parse_mode="HTML",
        reply_markup=_result_kb("😂 Another Joke", "fun:joke"))


async def _show_fact(q):
    fact = await asyncio.to_thread(_fetch_fact)
    await q.edit_message_text(
        _fact_text(fact), parse_mode="HTML",
        reply_markup=_result_kb("💡 Another Fact", "fun:fact"))


async def _show_dice(q):
    n = random.randint(1, 6)
    await q.edit_message_text(
        _dice_text(n), parse_mode="HTML",
        reply_markup=_result_kb("🎲 Roll Again", "fun:dice"))


async def _show_coin(q):
    heads = random.random() < 0.5
    await q.edit_message_text(
        _coin_text(heads), parse_mode="HTML",
        reply_markup=_result_kb("🪙 Flip Again", "fun:coin"))


async def _show_8ball(q):
    await q.edit_message_text(
        _eightball_text("the universe",
                        random.choice(EIGHT_BALL_ANSWERS)),
        parse_mode="HTML",
        reply_markup=_result_kb("🎱 Ask Again", "fun:8ball"))


async def fun_callback(update: Update,
                       context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    try:
        await q.answer()
    except Exception:
        pass
    if data == "fun:menu":
        try:
            await q.edit_message_text(
                MENU_TEXT, parse_mode="HTML", reply_markup=_menu_kb())
        except Exception:
            pass
        return
    if data == "fun:joke":
        await _show_joke(q)
        return
    if data == "fun:fact":
        await _show_fact(q)
        return
    if data == "fun:dice":
        await _show_dice(q)
        return
    if data == "fun:coin":
        await _show_coin(q)
        return
    if data == "fun:8ball":
        await _show_8ball(q)
        return
    if data == "fun:choose":
        try:
            await q.edit_message_text(
                _choose_usage(), parse_mode="HTML",
                reply_markup=_result_kb("🎯 Got it", "fun:menu"))
        except Exception:
            pass
        return


def register(app):
    app.add_handler(CommandHandler("fun", fun_cmd))
    app.add_handler(CommandHandler("8ball", eightball_cmd))
    app.add_handler(CallbackQueryHandler(
        fun_callback, pattern="^fun:"))
