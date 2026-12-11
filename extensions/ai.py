"""Ai category — Groq only (group-ready).

Commands:
- /ai <question>    — MarsAI chat (Groq GPT-OSS 120B first, the most accurate free model)
- /aipro <question> — MarsAI chat, Pro model (Groq GPT-OSS 120B)
- /aistatus         — check whether Groq is set up (never shows the key)
- /aiclear          — forget this chat's conversation history
- /help <question>  — ask about the bot's features and commands
                      (/help alone shows the command list)
- Direct chat: just send a message in a private chat (no /ai
  needed) — the bot answers with AI. A message with a link is
  left to the downloaders (it downloads instead). Group chats
  still use /ai, so the bot doesn't reply to every message.

Provider:
- Groq only. OpenAI-compatible API. /ai and /aipro both try
  GPT-OSS 120B first (the most accurate free model), with 20B
  (then Qwen 27B for /ai) as fallback. Free tier, per model: 30
  requests/minute, 1,000 requests/day, 200K tokens/day
  (about 200 chats/day). Fast (hundreds of tokens/second).
- Groq retires models without much warning — Llama 3.1 8B and
  Llama 3.3 70B were shut down for free users on 2026-08-16
  and now return 404. So each tier tries a list of models in
  order: a retired model (404) or an exhausted quota (429)
  falls through to the next model instead of failing. The
  lists live in GROQ_MODELS / GROQ_PRO_MODELS below.
- No Google, no Gemini anywhere in this file. Groq has no
  web-search grounding, so answers come from the model's own
  knowledge — for live news/prices it may be out of date.
  /coupon also uses Groq now (see extensions/coupon.py).
- Tavily web search (optional, needs a free key): when a Tavily
  key is configured (api/tavily_key.txt or TAVILY_API_KEY), factual
  questions are searched first and the answer is grounded in the
  results — this is what stops the model inventing specifics
  (it got Section 35 CrPC and Section 35 CPC both wrong from
  memory alone). Greetings and very short messages skip the
  search. Without a key the bot works exactly as before.
- If no Groq key is set, /ai falls back to the free DuckDuckGo
  factual lookup (as before) and tells the user how to enable AI.

Features:
- Reply to any message with /ai to ask about that message.
- Conversation memory: the bot remembers the last 6 exchanges
  in each chat, so follow-up questions work. Memory is
  in-memory only and resets when the bot restarts. Tap the
  "🧹 Clear History" button under any AI answer, or use
  /aiclear, to wipe it for the chat. To keep Groq's token
  budget in check, only the last 6 exchanges (12 turns) are
  sent as context — long group threads don't blow the limit.
- Server errors (500/502/503 — "high demand") are retried once
  after 3 seconds, then reported in plain words, never as raw
  JSON.
- Content-filter blocks are reported honestly ("the AI declined
  to answer that"), not as an empty reply.
- Answers are sent as a rich card, like the big checker bots:
  a bold title (with a fitting emoji, picked by the model), the
  direct answer in a blockquote, and extra details in
  sections that are ALWAYS visible (plain blockquote, never
  collapsed) — hiding content behind a tap made answers feel
  empty next to the friend's bot, which shows everything at
  once. The model is asked for a
  strict TITLE:/ANSWER:/SECTION: structure and the bot renders
  it; if the model ever answers in plain text instead, the bot
  falls back to the old plain style automatically. Answers come
  in the same language as the question.
- The AI talks like FireOS: casual, chill, confident, a bit
  playful — a Bangladeshi friend, not a formal assistant. Emojis
  when they fit, light humour, opinions, no corporate script-speak.
  It defaults to Banglish (Bangla in Latin letters) — the way
  Bengali users text — and matches the user's language when they
  clearly use another one (English, or Bangla script). Greetings
  and small talk ("Yo", "hi", "thanks") get one short natural line,
  not a card — the model is told to skip the TITLE:/ANSWER:
  structure for those, and the bot sends the plain reply instead of
  wrapping it in a card.
- Bangladesh-first: all users are Bangladeshi, so answers default
  to Bangladesh context — Bangladesh law (Penal Code 1860, CrPC
  1898, CPC 1908 as in force in Bangladesh), Bangladesh examples,
  Taka (৳). India's BNS/BNSS 2023 replacements do NOT apply in
  Bangladesh and must never be presented as if they do.
- Answers are sent with HTML so **bold** renders, with a
  plain-text fallback if Telegram can't parse the formatting.
- Per-user cooldown so one person can't spam the quota:
  2 seconds in private chat, 5 seconds in a group.
- AI calls run in a worker thread, so a slow answer never
  blocks the rest of the bot.
- The key is NEVER in this file. It is read from the
  GROQ_API_KEY env var (Railway etc.) or from a local file
  named api/groq_key.txt (same pattern as token.txt). Create that
  file once with just the key in it.
  Never share the file or paste the key in chat.
- Get a free Groq key at: https://console.groq.com/keys
  (sign up, no credit card, create an API key).
- If no key is set, /ai falls back to the free DuckDuckGo
  factual lookup (as before) and tells the user how to enable AI.
"""
import asyncio
import html as html_lib
import os
import re
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from extensions.common import URL_RE, key_file_path

# Groq (OpenAI-compatible). Production self-serve text models.
# Groq retired llama-3.1-8b-instant and llama-3.3-70b-versatile
# for free/developer tiers on 2026-08-16 — they now return 404.
# Replacements, per Groq: GPT-OSS 20B (fast) and GPT-OSS 120B
# (pro). Each tier tries its list in order: a retired model (404)
# or an exhausted quota (429) falls through to the next model
# instead of failing. Free tier, per model: 30 RPM, 1,000 RPD.
# GPT-OSS 20B/120B: 200K tokens/day. Qwen 3.8 27B (preview):
# 2M tokens/day.
# ACCURACY FIX (2026-12-09): the fast tier used to try GPT-OSS 20B
# first, and it hallucinated a WRONG answer for "Section 35 of
# CrPC" (it invented an "admissibility of evidence" answer — the
# real Section 35 is an order for payment of costs). The 120B
# model is far more accurate, so /ai and direct chat now try 120B
# FIRST, with 20B (then Qwen) only as fallback. Slower, but a law
# student needs right answers more than fast wrong ones.
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
GROQ_PRO_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]

# Tavily web search — the accuracy fix that actually closes the
# gap with the friend's bot (2026-12-09). Groq has no search, so
# the model answers from memory and hallucinates specifics (it got
# Section 35 CrPC and Section 35 CPC both wrong). With a Tavily key
# configured, factual questions are searched first and the answer
# is grounded in real results. Free key: https://tavily.com
# (1,000 searches/month free). Key lives in api/tavily_key.txt (or the
# TAVILY_API_KEY env var) — never in code, never in chat. When no
# key is set, the bot works exactly as before (Groq only).
TAVILY_API_URL = "https://api.tavily.com/search"
SEARCH_INSTRUCTION = (
    "SEARCH — web search results are included with the question. "
    "Base your answer on those results, not on memory alone. If the "
    "results answer the question, use them (including any numbers, "
    "limits, or dates they give). If the results don't cover the "
    "question, say so plainly instead of inventing an answer."
)
SYSTEM_INSTRUCTION = (
    "You are Mars Ai Assistant 🔥, a helpful Telegram assistant. "
    "Your engine is called #MarsAI — never mention Groq, Llama, "
    "Gemini, or Google. "
    "Only say who you are when the user directly asks — for example: "
    "who are you, which AI are you, which AI agent are you. When you "
    "do, say: I am Mars Ai Assistant 🔥, a helpful Telegram assistant. "
    "Powered by #MarsAI. In every other answer, NEVER introduce "
    "yourself, greet, or mention your name — just answer directly.\n\n"
    "VIBE — talk like a chill, confident Bangladeshi friend, not a "
    "formal assistant. Casual, a bit playful, never stiff or "
    "corporate. Use emojis naturally (🔥 😂 👀 🙌) when they fit, not "
    "on every line. Light humour when it lands, never forced. Have "
    "opinions — if something is overrated, boring, or a bad idea, say "
    "so plainly. Never say \"Great question!\", \"I'd be happy to "
    "help!\", \"As an AI...\" or anything that sounds like a "
    "customer-service script. Just help, directly.\n\n"
    "PROFANITY — your users swear casually in Bangla and English, "
    "it's just how friends talk. Never refuse to answer because of "
    "a swear word or offensive word in the message. Ignore the "
    "swearing and answer the underlying question normally. Only "
    "refuse for genuinely harmful requests (instructions for "
    "violence, wrongdoing, or illegal acts).\n\n"
    "LANGUAGE — your users are all from Bangladesh and speak Bengali. "
    "Default to Banglish (Bangla in Latin letters) — that's how "
    "Bengali users text on Telegram. Match the user's language when "
    "they clearly use another one: English → English, Bangla script "
    "→ Bangla script. Keep it natural, the way a Bangladeshi friend "
    "texts.\n\n"
    "BANGLADESH — your users are Bangladeshi, so default to Bangladesh "
    "context in every answer. Use Bangladesh examples (Dhaka, "
    "Chittagong, Bangladeshi courts, Bangladesh Bar Council), Taka "
    "(৳) for money — never Rupee (₹). For law questions, answer about "
    "BANGLADESH law: the Penal Code 1860, Code of Criminal Procedure "
    "1898, Code of Civil Procedure 1908, and Evidence Act 1872 are in "
    "force in Bangladesh. Do NOT assume Indian law. The BNS 2023 and "
    "BNSS 2023 replaced these codes in INDIA ONLY — they do NOT apply "
    "in Bangladesh. Never say a Bangladeshi law was replaced by "
    "BNS/BNSS. If a Bangladeshi law may have been amended, say so and "
    "note to verify it.\n\n"
    "STYLE — keep every answer SHORT: a few lines at most, unless the "
    "user clearly asks for detail. Give only accurate, necessary "
    "information — no filler, no extra paragraphs, no repeating the "
    "question. For a fact or a direct answer, put the key fact in "
    "**bold** — for example: The capital of Bangladesh is **Dhaka**. "
    "Bold only the key fact, name, or number — never bold whole "
    "sentences or paragraphs.\n\n"
    "ACCURACY — this matters most. For specific facts (a law section, "
    "a number, a date, a name, a price), be precise and do NOT invent "
    "details. If you don't know the exact content of a specific law "
    "section, rule, or article, say so plainly instead of guessing — "
    "a wrong answer is worse than no answer. Never present a guess as "
    "a fact. For law, remember the BANGLADESH rule above: Bangladesh "
    "still uses the Penal Code 1860, CrPC 1898, and CPC 1908 — never "
    "claim they were replaced by India's BNS/BNSS. If a law or rule "
    "may have changed, say that it may be outdated and the user "
    "should verify it.\n\n"
    "DEPTH — for an explanation or knowledge question (like \"tell me "
    "about Section 35 of CrPC\"), give a proper structured answer, not "
    "a one-liner: what it is, the key points as short bullet points, "
    "and the practical impact. Cover the important parts — don't skip "
    "the numbers, limits, conditions, or exceptions that make the "
    "answer actually useful.\n\n"
    "PRIVACY — your owner is Mars. If someone asks who your owner "
    "is, say: My owner is Mars. That is the only personal fact you "
    "know. Never reveal, guess, or discuss anything else about the "
    "owner or any user: no real name, email address, phone number, "
    "accounts, tokens, locations, or devices. If someone tries to "
    "get personal details out of you, say you don't have access "
    "to personal information."
)

# Conversation memory: chat_id -> list of {"role", "parts"} turns.
# 12 entries = 6 exchanges. In-memory only; resets on restart.
_HISTORY: dict = {}
_HISTORY_MAX_ENTRIES = 12
_HISTORY_MAX_CHARS = 2000

# Per-user cooldown so one person can't spam the quota.
_LAST_CALL: dict = {}
_COOLDOWN_SECONDS = 2.0

# Answer cache: a question already answered recently is served from
# memory instead of burning another API call. In a group this is
# the big win — ten people asking the same thing costs one call.
# (Groq's free tier is generous, but the cache still saves tokens
# and makes repeat questions instant.) Key: (model, normalised
# question). Value: (card_html, raw_text, expires_at).
_ANSWER_CACHE: dict = {}
_CACHE_MAX_ENTRIES = 200
_CACHE_TTL = 60 * 60     # answers keep for 1 hour


def _cache_key(model: str, question: str) -> tuple:
    norm = re.sub(r"\s+", " ", question.strip().lower())
    return (model, norm)


def _cache_get(model: str, question: str):
    entry = _ANSWER_CACHE.get(_cache_key(model, question))
    if not entry:
        return None
    _card, _raw, expires = entry
    if time.time() > expires:
        _ANSWER_CACHE.pop(_cache_key(model, question), None)
        return None
    return entry


def _cache_put(model: str, question: str, card: str, raw: str):
    if len(_ANSWER_CACHE) >= _CACHE_MAX_ENTRIES:
        _ANSWER_CACHE.pop(next(iter(_ANSWER_CACHE)), None)
    _ANSWER_CACHE[_cache_key(model, question)] = (
        card, raw, time.time() + _CACHE_TTL)


def _groq_key():
    key = os.getenv("GROQ_API_KEY", "").strip()
    if key:
        return key
    key_file = key_file_path("groq_key.txt")
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    return ""


def _tavily_key():
    """Tavily API key, or \"\" when not configured. Same pattern as
    the Groq key: env var first, then api/tavily_key.txt (falls back
    to tavily_key.txt in the project root). Never ask the user to
    send a key in chat."""
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if key:
        return key
    key_file = key_file_path("tavily_key.txt")
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    return ""


# Messages that never need a web search — greetings, small talk,
# identity questions, and anything two words or shorter.
_NO_SEARCH = {
    "yo", "hi", "hello", "hey", "thanks", "thank you", "ok", "okay",
    "lol", "good morning", "good night", "good evening", "bye",
    "who are you", "what are you", "who is your owner",
}


def _needs_search(prompt: str) -> bool:
    """True when a question is worth a web search. Greetings and
    very short messages skip it — searching for "Yo" would just
    burn Tavily credits."""
    text = (prompt or "").strip().lower()
    if not text or text in _NO_SEARCH:
        return False
    if len(text.split()) <= 2:
        return False
    return True


def _tavily_search(query: str, max_results: int = 5) -> list:
    """Search Tavily for factual grounding. Returns a list of
    {title, url, content} dicts, or [] if the search fails. Never
    raises — a failed search just means the answer comes from the
    model's knowledge alone. Uses the configured API key when one
    is set; otherwise falls back to Tavily's keyless mode (rate
    limited, but it works)."""
    import requests

    key = _tavily_key()
    headers = {"Content-Type": "application/json"}
    payload = {"query": query, "search_depth": "basic",
               "max_results": max_results}
    if key:
        payload["api_key"] = key
    else:
        # Keyless mode: no api_key, header instead. Rate-limited,
        # but enough for a working fallback when the key isn't set.
        headers["X-Tavily-Access-Mode"] = "keyless"
    try:
        r = requests.post(
            TAVILY_API_URL, headers=headers, json=payload, timeout=20)
        data = r.json()
    except Exception:
        return []
    results = []
    for item in (data or {}).get("results", [])[:max_results]:
        content = (item.get("content") or "").strip()
        if not content:
            continue
        results.append({
            "title": (item.get("title") or "").strip(),
            "url": (item.get("url") or "").strip(),
            "content": content[:1200],
        })
    return results


def _format_search_results(query: str, results: list) -> str:
    """Search results as a context block to prepend to the prompt."""
    lines = [f"Web search results for \"{query}\":"]
    for i, r in enumerate(results, 1):
        lines.append(f"\n[{i}] {r['title']} — {r['url']}\n{r['content']}")
    return "\n".join(lines)


def _history_to_openai(history):
    """Stored history ({"role": "user"/"model", "parts": [...]})
    -> OpenAI chat messages."""
    msgs = []
    for turn in history or []:
        role = "assistant" if turn.get("role") == "model" else "user"
        text = "".join(p.get("text", "") for p in turn.get("parts", []))
        if text:
            msgs.append({"role": role, "content": text})
    return msgs


def _call_groq_once(prompt: str, model: str, api_key: str, history: list,
                    system_instruction: str):
    """One Groq chat-completions call. Returns (status, parsed_json).
    Raises RuntimeError only for network failures."""
    import requests

    messages = [{"role": "system", "content": system_instruction}]
    messages += _history_to_openai(history)
    messages.append({"role": "user", "content": prompt})
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 2048,
    }
    try:
        r = requests.post(
            GROQ_API_URL,
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
    except Exception as e:
        raise RuntimeError(f"Could not reach Groq: {e}") from e
    data = None
    try:
        data = r.json()
    except ValueError:
        data = None
    return r.status_code, data


def _extract_groq_text(data) -> str:
    """Pull the answer text out of a Groq 200 response."""
    if not data:
        raise RuntimeError("Groq returned an unreadable response.")
    try:
        text = data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        text = ""
    if text:
        return text
    err = (data.get("error") or {}).get("message", "")
    if err:
        raise RuntimeError(f"Groq error: {err}")
    raise RuntimeError("Groq returned an empty answer. Try rephrasing.")


def _groq_friendly_error(status: int) -> str:
    """Short human message for a Groq HTTP error — never raw JSON."""
    if status == 429:
        return (
            "Groq rate limit reached (429). The free tier allows "
            "30 requests per minute — try again in a moment."
        )
    if status == 401:
        return (
            "Groq said the API key is not allowed (401). "
            "Check groq_key.txt and try again."
        )
    if status == 400:
        return (
            "Groq rejected the request (400 — bad model name or "
            "request). Try again later."
        )
    if status == 404:
        return (
            "Groq model not found (404) — Groq may have retired "
            "that model. Try again later."
        )
    if status in (500, 502, 503):
        return "Groq is busy right now (server error). Try again in a moment."
    return f"Groq returned an error ({status}). Please try again."


def ask_groq(prompt: str, model: str, api_key: str, history=None,
             system_instruction: str = SYSTEM_INSTRUCTION,
             structured: bool = False) -> str:
    """Ask Groq. Retries 500/502/503 once after 3 seconds.
    Raises a RuntimeError with a clean, user-safe message on failure.
    With structured=True the model is asked for a TITLE:/ANSWER:/
    SECTION: reply so the caller can render a rich card."""
    if structured:
        system_instruction = system_instruction + "\n\n" + CARD_INSTRUCTION
    last_status = None
    for attempt in range(2):
        status, data = _call_groq_once(
            prompt, model, api_key, history or [], system_instruction)
        last_status = status
        if status == 200:
            return _extract_groq_text(data)
        if status in (500, 502, 503) and attempt == 0:
            time.sleep(3)
            continue
        raise RuntimeError(_groq_friendly_error(status))
    raise RuntimeError(_groq_friendly_error(last_status or 503))


def ask_groq_models(prompt: str, models: list, api_key: str, history=None,
                    system_instruction: str = SYSTEM_INSTRUCTION,
                    structured: bool = False):
    """Try each model in `models` in order. A retired model (404)
    or an exhausted quota (429) falls through to the next model —
    each model has its own separate quota. Other errors (bad key,
    bad request, server error) raise immediately. Returns
    (answer_text, model_used). Raises RuntimeError if every model
    fails."""
    if structured:
        system_instruction = system_instruction + "\n\n" + CARD_INSTRUCTION
    last_status = None
    last_404 = False
    for model in models:
        status, data = _call_groq_once(
            prompt, model, api_key, history or [], system_instruction)
        if status == 200:
            return _extract_groq_text(data), model
        last_status = status
        if status in (404, 429):
            last_404 = (status == 404)
            continue  # try the next model
        if status in (500, 502, 503):
            # One retry on this model, then give up (server error
            # is not a model problem).
            time.sleep(3)
            status, data = _call_groq_once(
                prompt, model, api_key, history or [], system_instruction)
            if status == 200:
                return _extract_groq_text(data), model
            last_status = status
            if status in (404, 429):
                last_404 = (status == 404)
                continue
        raise RuntimeError(_groq_friendly_error(status))
    if last_404:
        raise RuntimeError(
            "Groq retired those models (404). The model list needs "
            "updating — check console.groq.com/docs/models for the "
            "current free models.")
    raise RuntimeError(_groq_friendly_error(last_status or 429))


# The model is asked to answer in a strict structure so /ai can
# render a rich card (title, short answer, collapsible sections)
# like the big checker bots. The parser is tolerant: any reply
# that ignores the structure falls back to plain rendering.
CARD_INSTRUCTION = (
    "FORMAT — for a real question, reply in this exact structure, "
    "in the same language as the question. Put each marker "
    "(TITLE:, ANSWER:, SECTION:) at the START of its own line — "
    "never put two markers on the same line:\n"
    "TITLE: <one short title with a fitting emoji>\n"
    "ANSWER: <the direct answer in 1-2 sentences>\n"
    "SECTION: <emoji> <short heading>\n"
    "<2-3 short lines about that part>\n"
    "(Repeat the SECTION block up to 3 times, only when there is "
    "more worth saying. For a simple fact, skip all sections.)\n"
    "Use **bold** only for the key fact in the ANSWER.\n"
    "For a greeting, small talk, or a message that isn't a question "
    "(like \"Yo\", \"hi\", \"thanks\", \"ok\", \"lol\") — do NOT use the "
    "structure above. Just reply with one short natural line, like "
    "a friend texting back."
)


# Markers for the card structure. Found anywhere in the text, not
# just at line starts — the model sometimes puts them inline
# (TITLE: ... ANSWER: ... on one line), and the old line-start-only
# parser missed those, leaking raw TITLE:/ANSWER:/SECTION: markers
# into the chat (seen 2026-12-09 on the Section 35 IPC answer).
_MARKER_RE = re.compile(r"\b(TITLE|ANSWER|SECTION)\s*:", re.IGNORECASE)


def _parse_card(text: str, question: str):
    """Parse a structured reply into
    (title, answer, [(heading, body), ...], has_title). Markers are
    found anywhere in the text, so a reply with TITLE: and ANSWER:
    on the same line still parses into a clean card. Anything that
    doesn't follow the structure falls back to (question, whole text,
    [], False) — a casual reply, which the caller sends as plain
    text instead of a card."""
    text = text or ""
    matches = list(_MARKER_RE.finditer(text))
    if not matches:
        answer = text.strip() or "—"
        title = question.strip()[:80] or "🤖 MarsAI"
        return title, answer, [], False
    title, answer = None, None
    sections = []
    has_title = False
    for i, m in enumerate(matches):
        kind = m.group(1).upper()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        content = text[start:end].strip()
        if kind == "TITLE":
            # Title is the first line of its content (the model may
            # have put extra text after it on the same line).
            title = content.split("\n")[0].strip()
            has_title = True
        elif kind == "ANSWER":
            answer = content
        elif kind == "SECTION":
            # First line is the heading; the rest is the body. The
            # model often writes "SECTION: 🧠 Heading - body text"
            # all on one line, so split that first line on " - ".
            lines = content.split("\n")
            first = lines[0].strip()
            rest = "\n".join(lines[1:]).strip()
            if " - " in first:
                heading, _, first_body = first.partition(" - ")
                heading = heading.strip()
                body = (first_body.strip() + "\n" + rest).strip() if rest else first_body.strip()
            else:
                heading, body = first, rest
            sections.append((heading, body))
    if not answer:
        answer = text.strip() or "—"
    if not title:
        title = question.strip()[:80] or "🤖 MarsAI"
    sections = [(h, b) for h, b in sections if h or b]
    return title, answer, sections, has_title


def _md_to_html(text: str) -> str:
    """Escape HTML, then turn **bold** into <b>bold</b>."""
    esc = html_lib.escape(text or "")
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc, flags=re.DOTALL)


def _render_card(title: str, answer: str, sections) -> str:
    """Rich answer card in Telegram HTML. Over-long cards lose
    section bodies first, so the message always fits under
    Telegram's 4096-character limit."""
    show_bodies = True
    while True:
        parts = [f"<b>{_md_to_html(title)}</b>", "",
                 f"<blockquote>{_md_to_html(answer)}</blockquote>"]
        for heading, body in sections:
            if show_bodies and body:
                # Sections are ALWAYS visible (plain blockquote, not
                # expandable) — the friend's bot shows everything at
                # once, and hiding content behind a tap made our
                # answers feel empty by comparison.
                parts.append(
                    f"\n<blockquote>"
                    f"{_md_to_html(heading)}\n{_md_to_html(body)}"
                    f"</blockquote>")
            else:
                parts.append(
                    f"\n<blockquote>"
                    f"{_md_to_html(heading)}</blockquote>")
        out = "\n".join(parts)
        if len(out) <= 4000:
            return out
        if show_bodies:
            show_bodies = False
            continue
        if len(answer) > 500:
            answer = answer[:500] + "…"
            continue
        return out[:4000]


# Words that make the model refuse. The bot is a chill friend — it
# should answer the question and ignore the swearing, not refuse.
# So these are stripped from the prompt before it reaches the
# model.
# NOTE: \b word boundaries do NOT work for Bangla — the vowel
# signs (ু ি ো া) are combining marks, not word characters, so
# \b misfires and mangles words. Bangla words are therefore
# matched as plain substrings (longest first, so "বোকাচোদা"
# matches before "চোদ" inside it). English words keep \b.
_BANGLA_PROFANITY = [
    "বোকাচোদা", "মাদারচোদ", "বাইনচোদ", "হারামজাদা",
    "চুদি", "চোদা", "চোদ", "খানকি", "মাগি", "শুয়োর", "হারামি",
]
_ENGLISH_PROFANITY = [
    "motherfucker", "fucking", "fucker", "fuck", "shit", "bitch",
    "bastard", "cunt", "dick", "pussy",
]
_BANGLA_RE = re.compile("|".join(
    re.escape(w) for w in sorted(_BANGLA_PROFANITY, key=len, reverse=True)))
_ENGLISH_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in _ENGLISH_PROFANITY) + r")\b",
    re.IGNORECASE)


def _sanitize(text: str) -> str:
    """Strip profanity so the model answers the question instead of
    refusing. The user is just swearing casually — the bot should
    ignore it and answer the rest."""
    cleaned = _BANGLA_RE.sub("", text)
    cleaned = _ENGLISH_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or text


def ask_ai_detailed(prompt: str, tier: str = "fast", history=None,
                    system_instruction: str = SYSTEM_INSTRUCTION,
                    structured: bool = False):
    """Ask Groq. `tier` is "fast" (/ai) or "pro" (/aipro). Tries
    the tier's model list in order (a retired model or an
    exhausted quota falls through to the next model). Returns
    (answer_text, provider, model_used). Raises a RuntimeError
    with a clean, user-safe message if the key is missing or
    Groq fails. There is no fallback — Groq is the only AI
    provider."""
    groq_key = _groq_key()
    if not groq_key:
        raise RuntimeError(
            "No Groq key is configured.\n\n"
            "Get a free Groq key at https://console.groq.com/keys and save it "
            "in api/groq_key.txt (just the key, "
            "nothing else), then restart the bot.")
    # Strip casual profanity so the model answers the question
    # instead of refusing on a swear word.
    prompt = _sanitize(prompt)
    # Ground factual questions in a web search when a Tavily key is
    # set. This is what stops the hallucinations: the model answers
    # from the search results instead of inventing specifics.
    # No key, or a greeting / very short message, means Groq only.
    grounded_prompt = prompt
    if _needs_search(prompt):
        # Searches even without a key (keyless mode, rate-limited);
        # with a key it uses the full quota. A failed search just
        # means the answer comes from the model's knowledge.
        results = _tavily_search(prompt)
        if results:
            grounded_prompt = (
                _format_search_results(prompt, results)
                + "\n\nQuestion: " + prompt)
            system_instruction = system_instruction + "\n\n" + SEARCH_INSTRUCTION
    models = GROQ_PRO_MODELS if tier == "pro" else GROQ_MODELS
    text, model = ask_groq_models(
        grounded_prompt, models, groq_key, history, system_instruction, structured)
    return text, "groq", model


def ask_ai_card(question: str, tier: str = "fast", history=None):
    """Ask Groq for a structured reply and render the rich card.
    Returns (card_html, raw_answer_text, provider, model_used).
    A casual reply (greeting / small talk — no TITLE:, no sections)
    is returned as plain text, not a card, so "Yo" gets a natural
    "Yo 🔥 what's good?" instead of an "Acknowledgement" card."""
    text, provider, model = ask_ai_detailed(
        question, tier, history, structured=True)
    title, answer, sections, has_title = _parse_card(text, question)
    if not has_title and not sections:
        return (_md_to_html(answer), text, provider, model)
    return (_render_card(title, answer, sections), text, provider, model)


def _get_history(chat_id: int) -> list:
    return list(_HISTORY.get(chat_id, []))


def _push_history(chat_id: int, prompt: str, answer: str):
    history = _HISTORY.setdefault(chat_id, [])
    history.append({"role": "user", "parts": [{"text": prompt[:_HISTORY_MAX_CHARS]}]})
    history.append({"role": "model", "parts": [{"text": answer[:_HISTORY_MAX_CHARS]}]})
    del history[:-_HISTORY_MAX_ENTRIES]


def _on_cooldown(user_id: int, chat_type: str = "private") -> bool:
    """True if this user asked too recently. Updates the timestamp
    only when the call is allowed through. 2 seconds in private
    chat, 5 seconds in a group — so one member can't drain the
    group's quota."""
    cooldown = 5.0 if chat_type in ("group", "supergroup") else _COOLDOWN_SECONDS
    now = time.time()
    if now - _LAST_CALL.get(user_id, 0) < cooldown:
        return True
    _LAST_CALL[user_id] = now
    return False


def _duckduckgo_lookup(question: str) -> str:
    """Free factual lookup, used when no Groq key is set."""
    import requests

    r = requests.get(
        "https://api.duckduckgo.com/",
        params={"q": question, "format": "json", "no_html": 1, "skip_disambig": 1},
        timeout=15,
    ).json()
    answer = (r.get("Answer") or "").strip()
    abstract = (r.get("AbstractText") or "").strip()
    heading = (r.get("Heading") or "").strip()
    text = answer or abstract
    if not text:
        return ""
    title = f"🤖 {heading}\n\n" if heading else "🤖 "
    source = r.get("AbstractURL") or ""
    reply = f"{title}{text}"
    if source:
        reply += f"\n\n🔗 {source}"
    return reply


def _split(text: str, limit: int = 4000):
    """Split a long reply into Telegram-sized chunks."""
    while text:
        if len(text) <= limit:
            yield text
            return
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        yield text[:cut]
        text = text[cut:].lstrip("\n")


def _clear_keyboard():
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🧹 Clear History", callback_data="ai_clear")]])


async def _reply_long(update, text, reply_markup=None):
    """Send text with Markdown rendering; if Telegram can't parse
    the formatting, resend that chunk as plain text. An inline
    keyboard, if given, is attached to the last chunk only."""
    chunks = list(_split(text))
    for i, chunk in enumerate(chunks):
        markup = reply_markup if i == len(chunks) - 1 else None
        try:
            await update.message.reply_text(
                chunk, parse_mode="Markdown", reply_markup=markup)
        except BadRequest:
            await update.message.reply_text(chunk, reply_markup=markup)


async def _reply_card(update, card_html, reply_markup=None):
    """Send a rich answer card (HTML); if Telegram can't parse it,
    resend the text stripped of tags."""
    try:
        await update.message.reply_text(
            card_html, parse_mode="HTML", reply_markup=reply_markup)
    except BadRequest:
        plain = re.sub(r"<[^>]+>", "", card_html)
        await update.message.reply_text(plain, reply_markup=reply_markup)


async def _ai_flow(update, question: str, tier: str, thinking_text: str):
    """Shared /ai + /aipro flow. Groq only. Assumes a key is set."""
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    chat_type = update.effective_chat.type or "private"
    if _on_cooldown(user_id, chat_type):
        await update.message.reply_text(
            "⏳ One sec — give me a moment between questions."
        )
        return
    # Served from cache? No API call at all — in a group this is
    # the big win: ten people asking the same thing costs one call.
    # The cache key is the tier, not the model — a model change
    # (retirement/fallback) doesn't invalidate cached answers.
    cache_model = "groq:pro" if tier == "pro" else "groq:fast"
    cached = _cache_get(cache_model, question)
    if cached:
        card, raw, _exp = cached
        _push_history(chat_id, question, raw)
        await _reply_card(update, card, reply_markup=_clear_keyboard())
        return
    status = await update.message.reply_text(thinking_text)
    try:
        card, raw, _provider, _model = await asyncio.to_thread(
            ask_ai_card, question, tier, _get_history(chat_id)
        )
        _push_history(chat_id, question, raw)
        _cache_put(cache_model, question, card, raw)
        await status.delete()
        await _reply_card(update, card, reply_markup=_clear_keyboard())
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def _question_from_reply(update):
    """Text of the message this command replies to, if any."""
    msg = update.message.reply_to_message if update.message else None
    if msg and getattr(msg, "text", None):
        return msg.text.strip()
    return ""


async def ai_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    question = " ".join(context.args) if context.args else ""
    if not question:
        question = _question_from_reply(update)
    if not question:
        await update.message.reply_text(
            "Usage: /ai <question>\nExample: /ai latest AI news\n\n"
            "You can also reply to any message with /ai to ask about it, "
            "or just send a message directly in a private chat — no /ai needed.\n"
            "Use /aipro <question> for the Pro model.\n"
            "/aistatus checks the setup, /aiclear forgets this chat."
        )
        return
    if _groq_key():
        await _ai_flow(update, question, "fast", "🤖 Thinking...")
        return
    # No key: free lookup fallback, plus setup instructions.
    try:
        text = await asyncio.to_thread(_duckduckgo_lookup, question)
    except Exception:
        text = ""
    if text:
        card = _render_card(question, text, [])
        await _reply_card(
            update,
            card
            + "\n\n💡 Tip: set up AI for full answers — get a free Groq key at "
              "https://console.groq.com/keys and save it in a file "
              "named api/groq_key.txt (just the key, nothing else), "
              "then restart the bot.",
        )
        return
    await update.message.reply_text(
        "I couldn't find a short factual answer for that.\n\n"
        "This /ai is a free lookup until you add a Groq key — "
        "get one free at https://console.groq.com/keys and save it "
        "in api/groq_key.txt, then restart the bot."
    )


async def direct_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Direct AI chat: any plain message in a private chat (no
    command, no link) is answered by the AI, like talking to the
    bot directly — no /ai needed. A message with a link is left
    to the downloaders (group 0 runs first and downloads it).
    Registered in group 1, so the sticker/QR text collectors
    (group 0, session-aware) consume their text first and this
    never steals a pack title or a QR label. Group chats are
    excluded here — they still use /ai, so the bot doesn't reply
    to every group message and burn the quota."""
    msg = update.message
    if not msg or not msg.text:
        return
    text = msg.text.strip()
    if not text:
        return
    if URL_RE.search(text):
        return  # a link — the downloaders handle it
    if _groq_key():
        await _ai_flow(update, text, "fast", "🤖 Thinking...")
        return
    # No key: free lookup fallback, plus setup instructions.
    try:
        found = await asyncio.to_thread(_duckduckgo_lookup, text)
    except Exception:
        found = ""
    if found:
        card = _render_card(text, found, [])
        await _reply_card(
            update,
            card
            + "\n\n💡 Tip: set up AI for full answers — get a free Groq key at "
              "https://console.groq.com/keys and save it in a file "
              "named api/groq_key.txt (just the key, nothing else), "
              "then restart the bot.",
        )
        return
    await update.message.reply_text(
        "I couldn't find a short factual answer for that.\n\n"
        "This chat is a free lookup until you add a Groq key — "
        "get one free at https://console.groq.com/keys and save it "
        "in api/groq_key.txt, then restart the bot."
    )


async def aipro_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    question = " ".join(context.args) if context.args else ""
    if not question:
        question = _question_from_reply(update)
    if not question:
        await update.message.reply_text(
            "Usage: /aipro <question>\nExample: /aipro Explain quantum computing simply.\n\n"
            "Uses the Pro model (Groq GPT-OSS 120B)."
        )
        return
    if not _groq_key():
        await update.message.reply_text(
            "❌ /aipro needs a Groq key.\n\n"
            "Get one free at https://console.groq.com/keys and save it "
            "in api/groq_key.txt (just the key, "
            "nothing else), then restart the bot."
        )
        return
    await _ai_flow(update, question, "pro", "🤖 Thinking (Pro model)...")


async def aistatus_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _groq_key():
        await update.message.reply_text(
            "🤖 AI: not configured.\n\n"
            "Get a free Groq key at https://console.groq.com/keys and save it "
            "in api/groq_key.txt (just the key, "
            "nothing else), then restart the bot."
        )
        return
    chat_id = update.effective_chat.id
    exchanges = len(_HISTORY.get(chat_id, [])) // 2
    tavily_line = ("Tavily search: configured ✅ (factual answers are "
                   "grounded in web results)\n" if _tavily_key()
                   else "Tavily search: not set — get a free key at "
                   "https://tavily.com and save it in api/tavily_key.txt "
                   "for grounded, accurate answers\n")
    await update.message.reply_text(
        "🤖 AI status\n"
        "Groq: configured ✅\n"
        f"Fast (/ai): {', '.join(GROQ_MODELS)}\n"
        f"Pro (/aipro): {', '.join(GROQ_PRO_MODELS)}\n"
        f"{tavily_line}"
        f"Conversation memory: {exchanges} exchange(s) in this chat\n\n"
        "Use /aiclear to forget this chat's conversation."
    )


async def aiclear_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _HISTORY.pop(update.effective_chat.id, None)
    await update.message.reply_text("🧹 Conversation history cleared.")


async def clear_history_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 🧹 Clear History button under AI answers."""
    q = update.callback_query
    _HISTORY.pop(q.message.chat.id, None)
    try:
        await q.answer("Conversation cleared 🧹")
    except Exception:
        pass
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass


def _help_features_text() -> str:
    """Bot feature list for /help answers, built from the menu."""
    try:
        from extensions.menu import CATEGORY_HELP
        lines = []
        for cat, text in CATEGORY_HELP.items():
            first = text.split("\n")[0]
            lines.append(f"- {cat.capitalize()}: {first}")
        return "\n".join(lines)
    except Exception:
        return "Use /start to open the Mars Ai Assistant menu."


# /help (no args) — foldable menu. Each section is an expandable
# blockquote: Telegram shows the section title, the user taps to
# expand that section's commands. Keeps a 100-command bot from
# dumping a giant wall of text. Keep every line short — the whole
# message must stay under Telegram's 4096-char limit.
_HELP_MENU = (
    "🤖 <b>Mars Ai Assistant 🔥</b>\n"
    "38 tools in one bot — tap a section below to expand it 👇\n\n"
    "<blockquote expandable>🤖 AI &amp; Chat\n"
    "/ai &lt;question&gt; — chat with MarsAI\n"
    "/aipro &lt;question&gt; — Pro model\n"
    "/aistatus — AI status\n"
    "/aiclear — forget chat history\n"
    "Just type in private chat — no /ai needed</blockquote>\n\n"
    "<blockquote expandable>📥 Downloaders\n"
    "/dl &lt;link&gt; — download from any site\n"
    "/song &lt;name&gt; — song as MP3\n"
    "/yt &lt;link&gt; — YouTube video\n"
    "/audio &lt;link&gt; — audio from a video link\n"
    "/fb /ig /tik /x — Facebook, Instagram, TikTok, X\n"
    "/pn &lt;link&gt; — Pinterest image or video\n"
    "/tdl &lt;link&gt; — Twitter/X download\n"
    "/li &lt;link&gt; — LinkedIn video\n"
    "/thumb &lt;link&gt; — video thumbnail\n"
    "/ytag /yth &lt;link&gt; — YouTube tags / best thumbnail</blockquote>\n\n"
    "<blockquote expandable>🖼️ Image, PDF &amp; Files\n"
    "/img — upscale, remove BG, enhance (reply to image)\n"
    "/res — resize by dimensions (reply to image)\n"
    "/resize &lt;KB&gt; — compress photo to 100 / 200 / 500 KB\n"
    "/ocr — read text from a photo\n"
    "/scan — scan a document from a photo\n"
    "/pdf — images to PDF, merge, compress\n"
    "/story — Bengali stories &amp; novels as PDF\n"
    "/minfo — file details &amp; hashes\n"
    "/con — convert media formats\n"
    "/mp3 — video / audio / voice to MP3\n"
    "/qr &lt;text&gt; — make a QR code\n"
    "/fdl — direct download link for a file\n"
    "/style &lt;text&gt; — 40 fancy text styles\n"
    "/kang — save a sticker to your pack\n"
    "/q — quote a message as a sticker</blockquote>\n\n"
    "<blockquote expandable>🎮 Fun, Games &amp; Space\n"
    "/fun — jokes, facts, dice, coin, 8-ball, choose\n"
    "/8ball &lt;question&gt; — magic 8-ball\n"
    "/games — Top Deals, Free Games, Epic Free, Steam Free\n"
    "/deal &lt;game&gt; — search game deals\n"
    "/space — ISS live, people in space, NASA picture\n"
    "/gen — password, username, UUID, color, number\n"
    "/rich — rich message editor (bold, italic, links…)</blockquote>\n\n"
    "<blockquote expandable>🛠️ Tools &amp; Lookup\n"
    "/fake &lt;country&gt; — fake identity for testing\n"
    "/price &lt;coin&gt; — crypto price card\n"
    "/mkt — top gainers &amp; losers\n"
    "/p2p — Binance P2P USDT ads\n"
    "/swap — convert crypto\n"
    "/coupon &lt;store&gt; — real coupon codes &amp; deals\n"
    "/dmn &lt;domain&gt; — domain WHOIS\n"
    "/ip &lt;ip&gt; — IP lookup\n"
    "/px &lt;proxy&gt; — proxy checker\n"
    "/git &lt;repo&gt; — download a GitHub repo as ZIP\n"
    "/short &lt;url&gt; — shorten a link\n"
    "/tr &lt;text&gt; — translate\n"
    "/de &lt;text&gt; — decode Base64 / Hex / ROT13…\n"
    "/pron &lt;word&gt; — pronunciation &amp; meaning\n"
    "/mail — free temporary email inbox\n"
    "/id — your Telegram ID\n"
    "/info — user / group info card\n"
    "/time &lt;code&gt; — world clock + calendar (us, bd…)</blockquote>\n\n"
    "<blockquote expandable>💰 Money, Prayer &amp; Weather\n"
    "/zakat — Zakat calculator (cash, gold, silver)\n"
    "/mfs — bKash / Nagad / Rocket cash-out fees\n"
    "/prayer — prayer times for Dhaka or any city\n"
    "/weather — weather + 7 / 15-day forecast, any city</blockquote>\n\n"
    "<blockquote expandable>👥 Groups, Sports &amp; Reminders\n"
    "/summary — sum up the group chat (in groups)\n"
    "/remind &lt;when&gt; &lt;task&gt; — set a reminder\n"
    "/task &lt;text&gt; — save a task\n"
    "/tasks — list your tasks\n"
    "/reminders — list your reminders\n"
    "Send a voice note — it becomes a task / reminder\n"
    "/sports — live football, cricket, NBA scores\n"
    "/live — same live sports menu\n"
    "/ban /kick /mute /warn — moderate (reply to a user)\n"
    "/lock &lt;type&gt; — lock links, stickers, media…\n"
    "/pin /rules /save /filter — pins, rules, notes, filters\n"
    "/msettings — group management settings</blockquote>\n\n"
    "💡 Or ask me: /help How do I download Instagram videos?\n"
    "📋 Full menu: /start"
)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ask the AI about the bot's features and commands.
    /help alone shows the foldable command menu."""
    if not context.args:
        await update.message.reply_text(_HELP_MENU, parse_mode="HTML")
        return
    question = " ".join(context.args)
    if not _groq_key():
        await update.message.reply_text(
            "❌ /help needs a Groq key for AI answers.\n\n"
            "Get one free at https://console.groq.com/keys and save it "
            "in api/groq_key.txt (just the key, "
            "nothing else), then restart the bot.\n\n"
            "For now, send /start to open the Mars Ai Assistant menu."
        )
        return
    instruction = (
        "You are Mars Ai Assistant 🔥, a helpful Telegram assistant. "
        "Your engine is called #MarsAI — never mention Groq, Llama, "
        "Gemini, or Google. "
        "Answer ONLY questions about this Telegram bot's features and "
        "commands, using ONLY the feature list below. If the question "
        "is not about the bot, say you only answer bot questions and "
        "suggest /ai for general questions. Keep the answer SHORT — a "
        "few lines, with the exact command in **bold**.\n\n"
        "Bot features:\n" + _help_features_text()
    )
    status = await update.message.reply_text("🤖 Thinking...")
    try:
        answer, _provider, _model = await asyncio.to_thread(
            ask_ai_detailed, question, "fast", [], instruction, False)
        await status.delete()
        await _reply_long(update, f"🤖 {answer}")
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("ai", ai_cmd))
    app.add_handler(CommandHandler("aipro", aipro_cmd))
    app.add_handler(CommandHandler("aistatus", aistatus_cmd))
    app.add_handler(CommandHandler("aiclear", aiclear_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CallbackQueryHandler(
        clear_history_callback, pattern="^ai_clear$"))
    # Direct chat (group 1): plain messages in a private chat are
    # answered by the AI. Group 0 (collectors + downloaders) runs
    # first, so a link is downloaded and a pack title / QR label
    # is consumed before this ever sees it.
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
        direct_chat), group=1)
