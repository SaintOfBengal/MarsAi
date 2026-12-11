"""Paginated 28-category menu + Mars Ai Assistant welcome UI, matching the
friend's bot: personalized greeting, expandable "What you get",
About / Stats / Policy pages.

Green theme (whole bot is greenish): the welcome screen and the
category menu use green (Bot API 9.4 `style` = success) buttons
throughout. The one accent is Policy & Terms, which stays red
(like the friend's) because it fits a terms document. The friend's
menu buttons were blue; Mars wants green instead.
"""
import html
import re
import time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

# The channel the welcome screen (and About page) link to.
CHANNEL_URL = "https://t.me/nmb_xD"

# Coloured buttons (Bot API 9.4 `style`) — python-telegram-bot added
# `style` in 22.7; older versions raise TypeError, so detect it once
# and degrade to plain buttons instead of crashing.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _btn(text, style=None, url=None, callback_data=None):
    """A button, coloured when the PTB version supports `style`."""
    kw = {}
    if url is not None:
        kw["url"] = url
    if callback_data is not None:
        kw["callback_data"] = callback_data
    if style and _BTN_STYLE:
        kw["style"] = style
    return InlineKeyboardButton(text, **kw)

_STARTED = time.time()
_STATS = {"app": None}


def _command_count() -> int:
    """Counted live (menu registers first, before the other
    extensions, so counting at import/register time would be 0)."""
    app = _STATS.get("app")
    if app is None:
        return 0
    return sum(len(h.commands) for g in app.handlers.values()
               for h in g if hasattr(h, "commands"))

# ---- Menu (same layout as the screenshots) ----
PAGES = [
    ["Address", "Ai", "Converter", "Coupon", "Crypto",
     "Decoder", "Domain", "Downloaders", "Education", "File"],
    ["Github", "Image", "Info", "Mail", "Mediainfo",
     "Network", "Ocr", "Pdf", "Qrcode", "Scanner"],
    ["Sticker", "Style", "Time", "Youtube", "Zakat", "Mfs", "Prayer",
     "Management", "Weather", "Reminders", "Sports"],
    ["Fun", "Games", "Space", "Generators", "Rich", "Summary", "Story"],
]


def menu_keyboard(page: int = 0) -> InlineKeyboardMarkup:
    # Green theme: every button green (success), so the whole menu
    # is greenish instead of the friend's blue / the old dark plain
    # buttons. Navigation too, so the menu is green end to end.
    items = PAGES[page]
    rows = []
    for i in range(0, len(items), 2):
        pair = items[i:i + 2]
        if len(pair) == 1:
            rows.append([_btn(pair[0], style="success",
                              callback_data=f"cat:{pair[0].lower()}")])
        else:
            rows.append([
                _btn(pair[0], style="success",
                     callback_data=f"cat:{pair[0].lower()}"),
                _btn(pair[1], style="success",
                     callback_data=f"cat:{pair[1].lower()}"),
            ])
    nav = []
    if page > 0:
        nav.append(_btn("« Previous", style="success",
                        callback_data=f"page:{page - 1}"))
    if page < len(PAGES) - 1:
        nav.append(_btn("Next »", style="success",
                        callback_data=f"page:{page + 1}"))
    nav.append(_btn("« Back", style="success", callback_data="ui:back"))
    rows.append(nav)
    return InlineKeyboardMarkup(rows)


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn(
        "« Back", style="success", callback_data="page:0")]])


CATEGORY_HELP = {
    "address": "🪪 Address\nGenerate realistic sample identities and addresses for testing and development.\n/fake — Generate a realistic fake identity for any country.\nJoin the * for updates.",
    "ai": "🤖 Ai\nChat with AI — ask anything and get live web-search answers.\n/ai — Chat with MarsAI, with live web search.\nExample: /ai latest AI news\nReply to any message with /ai to ask about it. Tap Clear History to start a fresh conversation.\n/help — Ask the AI assistant anything about the bot's features and commands.\nExample: /help How to download Instagram videos?\nAsk a question about any bot feature. The AI will explain how to use it.\nJoin the * for updates.",
    "converter": "🔄 Converter\nConvert audio, video, images, stickers, and animations between formats.\n/con — Convert audio, video, images, stickers, and animations between formats automatically.\nExample: /con (reply to media)\nReply to any media with /con. Optionally add a filename: /con My Song\n/mp3 — Video → MP3. Reply to a video (or audio/voice) and get the audio back as an MP3. Great for lectures, meetings and clips. Optional name: /mp3 My Lecture\n/flac — Audio → FLAC in the best quality. /flac <song title or artist> tries JioSaavn 320 kbps first, else YouTube best audio. /flac <link> downloads audio from a link as FLAC. Reply to a video/audio with /flac to extract it as FLAC. Optional name: /flac My Song\nJoin the * for updates.",
    "coupon": "🏷️ Coupon\nSearch any online store and grab its latest real discount codes and deals.\n/coupon — Find real working discount codes and deals for any online store, from live coupon feeds.\nExample: /coupon nike\nSend a store name, pick a store from the matches, then tap a code to copy it.\nJoin the * for updates.",
    "crypto": "💱 Crypto\nCheck Binance P2P USDT exchange rates and real-time crypto price tickers across fiat currencies.\n/mkt — Browse top gainers and losers across Binance Crypto, Spot, and Futures markets.\nExample: /mkt\nPick gainers or losers, then choose a market type to view live 24h price movements.\n/p2p — Browse Binance P2P USDT merchant advertisements for any fiat currency.\nExample: /p2p BDT\nSend /p2p to pick a currency, or /p2p <code> for quick access (e.g. /p2p USD).\n/price — Get real-time cryptocurrency prices from Binance with a visual price card, 24h and 7d changes.\nExample: /price btc\nAccepts any crypto symbol traded on Binance against USDT.\n/swap — Convert between cryptocurrencies using live Binance market prices.\nExample: /swap 10 TON USDT\nSupports direct, inverse, and intermediate (via USDT) pairs automatically.\nJoin the * for updates.",
    "decoder": "🔐 Decoder\nEncode and decode text across multiple formats — Base64, Binary, Hex, and more.\n/de — Encode or decode text in Base32, Base64, Base85, ASCII85, Binary, Hex, Octal, Unicode, ROT13, and URL formats.\nExample: /de Hello World\nReply to a text message or provide text after the command.\nJoin the * for updates.",
    "domain": "🌐 Domain\nLook up WHOIS information for any domain name.\n/dmn — Check WHOIS information for one or multiple domain names.\nExample: /dmn google.com\nSend up to 10 domains in one command. Shows registrar, registration and expiration dates.\nJoin the * for updates.",
    "downloaders": "📥 Downloaders\nFetch audio and video from the web — send a link or a search term and the bot grabs it for you.\n/dl — Download from any supported site — send any link and the bot auto-detects it.\n/fb — Download videos and images from Facebook posts, reels, watch links, and share links.\n/fbp — Download a Facebook user's profile picture and cover photo from a profile link.\n/flac — Audio → FLAC in the best quality. /flac <song title or artist> tries JioSaavn 320 kbps first, else YouTube best audio. /flac <link> downloads audio from a link as FLAC.\n/ig — Download Instagram posts, reels, carousels, stories, and profile media.\n/li — Download the video or photos from a public LinkedIn post.\n/pn — Download Pinterest videos in the highest available quality.\n/song — Download any song from YouTube as an MP3 audio file.\n/tdl — Download videos from Threads posts, including single and multi-video carousels.\n/tik — Download TikTok videos without watermark in the highest available quality.\n/x — Download videos and images from Twitter/X posts.\n/yt — Download any YouTube video in MP4 (up to 1080p).\nJoin the * for updates.",
    "education": "📚 Education\nLook up English pronunciation, definitions, and audio.\n/pron — Get IPA pronunciation, syllable breakdown, definitions, and audio for any English word.\nExample: /pron hello\nReply to a message containing a word to look it up.\nJoin the * for updates.",
    "file": "📁 File\nGenerate direct download links from Telegram files, plus future file utilities.\n/fdl — Generate a direct download link for any Telegram file. Reply to a document, video, or audio.\nExample: /fdl (reply to a file)\nWorks only when replying to a Telegram file. Videos also get a stream link.\nJoin the * for updates.",
    "github": "📦 Github\nDownload public GitHub repositories as ZIP archives.\n/git — Download any public GitHub repository as a ZIP archive.\nExample: /git https://github.com/user/repo\nOptionally specify a branch: /git https://github.com/user/repo dev\nJoin the * for updates.",
    "image": "🖼️ Image\nUpscale, remove background, resize, and strip metadata from images.\n/img — Upscale, remove background, enhance background (blur, brighten, darken, or black and white), resize, and strip metadata from images. Reply to an image with /img.\nExample: /img (reply to an image)\nSupports photos, PNG, JPEG, JPG, and WEBP. Upscale and Remove BG use the iLoveIMG API.\n/res — Resize images and GIFs to preset or custom dimensions with an inline menu.\nExample: /res (reply to an image)\nSupports photos, PNG, JPG, WEBP, GIF, and Telegram animations. Choose a preset or enter a custom size like 800x600.\n/resize — Compress a photo to a target size in KB, for forms. Reply to a photo with /resize 100 (or 200 / 500). Or send a photo with /resize 100 as its caption.\nExample: /resize 100 (reply to a photo)\nJoin the * for updates.",
    "info": "📂 Info\nTools available under Info.\n/info — Get detailed information about any user, bot, group, or channel.\nExample: /info @username or /info 123456789\nReply to a message with /info, or use /info <username/id/link>. Without arguments shows your own info.\nJoin the * for updates.",
    "mail": "📧 Mail\nGenerate temporary email addresses via Mail.tm or custom domain, and manage all your mailboxes in one place.\n/mail — Generate a temporary email address and receive emails. Supports Mail.tm and Cloudflare custom domain providers. On first use, you'll be prompted to choose your preferred mail service.\nExample: /mail or /mail username or /mail username:password\nPrivate chat only. Daily limit applies. Choose between Mail.tm or custom domain. Change provider anytime via /settings.\n/mails — View and manage all your generated mailboxes across both Mail.tm and custom domain providers.\nExample: /mails or /mails email@example.com\nPrivate chat only. Shows all mailboxes as inline buttons. Use /mails <email> to open a specific mailbox directly. If the mailbox is claimed by someone else, you can request read access from its owner.\nJoin the * for updates.",
    "management": "🌹 Management\nGroup management like Rose — bans, warns, locks, welcome, antiflood, federations.\n/ban — Ban a user. Reply to their message or give @username / id.\nExample: /ban (reply to a user)\n/kick — Kick a user (they can rejoin).\nExample: /kick (reply to a user)\n/mute — Mute a user so they can't send messages.\nExample: /mute (reply to a user)\n/warn — Warn a user. At the warn limit (default 3) they get banned, kicked or muted.\nExample: /warn (reply to a user)\n/purge — Delete messages from the replied message up to this one.\nExample: /purge (reply to a message)\n/pin — Pin the replied message.\nExample: /pin (reply to a message)\n/rules — Show the group rules. /setrules sets them.\nExample: /setrules Be nice. No spam.\n/save — Save a note. /get or #name shows it.\nExample: /save hello Hello there!\n/filter — When someone says a keyword, reply with your text.\nExample: /filter hi Hello!\n/lock — Lock a content type (url, sticker, photo, video, forward, ...). See /locktypes.\nExample: /lock url\n/setwelcome — Set the welcome message for new members.\nExample: /setwelcome Welcome {first} to {chatname}!\n/setcaptcha — Button captcha for new members (on/off + kick time).\nExample: /setcaptcha on 5m\n/setflood — Antiflood: limit messages per 10s. /setfloodmode sets the action.\nExample: /setflood 5\n/addblacklist — Blacklist a word or phrase.\nExample: /addblacklist free money\n/report — Reply to a message with /report to alert the admins.\n/afk — Mark yourself away. /afk lunch break\n/approve — Approved users bypass locks, flood and blacklist.\n/newfed — Create a federation (shared ban list across your groups).\nExample: /newfed MyFed\n/fban — Ban a user from every group in the federation.\n/msettings — Show this group's management settings.\n/export — Export group settings as a JSON file. /import restores them.\nAdd the bot as admin (Delete messages + Ban users + Pin messages) for it to moderate.\nJoin the * for updates.",
    "mediainfo": "📊 Mediainfo\nExtract detailed metadata and hashes from any media file using MediaInfo.\n/minfo — Extract detailed metadata from any media file using MediaInfo.\nExample: /minfo (reply to a media file)\nReply to a video, audio, photo, sticker, animation, or document with /minfo.\nJoin the * for updates.",
    "mfs": "💸 Mfs\nbKash, Nagad and Rocket cash-out fee calculator — no other bot has this.\n/mfs — Compare every cash-out route for an amount, cheapest first.\nExample: /mfs 5000\n/bkash — All bKash cash-out routes (Priyo Agent, ATM, any agent).\nExample: /bkash 10000\n/nagad — All Nagad cash-out routes (app, USSD *167#).\nExample: /nagad 2500\n/rocket — All Rocket cash-out routes (DBBL ATM, branch, agent).\nExample: /rocket 5000\n/cashout — Same as /mfs.\nExample: /cashout 5000\nSend a command with no amount to see the full rate card. Rates checked Dec 2026 — confirm in your app before a big cash-out.\nJoin the * for updates.",
    "network": "🌐 Network\nLook up IP addresses with geolocation, fraud scoring, and check proxy status.\n/ip — Look up any IP address with ASN, ISP, location, and fraud scoring.\nExample: /ip 8.8.8.8\nAccepts IPv4 or IPv6. Reply to a message containing an IP address.\n/px — Check if HTTP/HTTPS proxies are alive with geolocation.\nExample: /px 1.2.3.4:8080 5.6.7.8:3128:user:pass\nSupports ip:port and ip:port:username:password. Multiple proxies separated by spaces or newlines.\nJoin the * for updates.",
    "ocr": "🔎 Ocr\nExtract text from images and PDFs using OCR.\n/ocr — Extract text from an image using OCR.\nExample: /ocr (attach or reply to an image)\nSend a photo with /ocr as the caption, reply to one, or send an album. Powered by Datalab OCR.\nJoin the * for updates.",
    "pdf": "📄 Pdf\nConvert images to PDF, merge multiple PDFs, and compress PDF files.\n/pdf — Convert images to PDF, merge PDFs, and compress PDFs.\nExample: /pdf\nImage to PDF, Merge PDF, and Compress PDF. Works in private chat. Powered by iLovePDF.\nJoin the * for updates.",
    "qrcode": "📂 Qrcode\nTools available under Qrcode.\n/qr — Generate QR codes from text, URLs, WiFi, emails, and more with customizable styles, logos, and labels.\nExample: /qr https://example.com\nUse /qr alone for interactive mode with size, style, logo, and label options.\nJoin the * for updates.",
    "scanner": "🧾 Scanner\nScan paper documents from photos — auto-crop, straighten, and clean up into a PDF or images.\n/scan — Turn photos of paper documents into clean, cropped, straightened scans with CamScanner filters, delivered as a PDF or as images.\nExample: /scan\nPrivate chat only. Pick a filter (Magic Pro, B&W, No Shadow, No Handwriting...) and PDF or Images, then send one or more photos and tap Scan. Send /scan as a photo caption or reply to a photo to start with that page.\nJoin the * for updates.",
    "sticker": "🎭 Sticker\nGenerate quote stickers and kang stickers into your own custom packs.\n/kang — Steal any sticker, image, or GIF into your own custom sticker pack. Create and manage packs via /settings.\nExample: /kang or /kang 😂\nReply to a sticker, photo, or GIF with /kang. Add an emoji to set the sticker emoji. Set a default pack in Settings to skip pack selection.\n/q — Create Telegram quote stickers from text or replied messages with avatars and formatting.\nExample: /q Hello World\nReply to a message with /q to quote it, or use /q <text> for custom text.\nJoin the * for updates.",
    "style": "✨ Style\nTransform text into fancy Unicode font styles.\n/style — Transform any text into 39+ fancy Unicode font styles.\nExample: /style Hello World\nPick a style from the inline keyboard. Supports pagination and copy-to-clipboard.\nJoin the * for updates.",
    "time": "🕐 Time\nCheck current time, date, and holidays for any country with an interactive calendar.\n/time — Get the current time, date, and interactive calendar for any country by its ISO code.\nExample: /time us\nAccepts ISO 3166-1 alpha-2 country codes. Reply to a message containing a code with /time.\nJoin the * for updates.",
    "youtube": "▶️ Youtube\nDownload YouTube videos, music, and thumbnails.\n/ytag — Extract and display all tags from any YouTube video.\nExample: /ytag https://youtu.be/dQw4w9WgXcQ\nSupports watch, youtu.be, embed, shorts, and live URLs. Reply to a message containing a URL.\n/yth — Download the highest quality thumbnail from any YouTube video as a PNG.\nExample: /yth https://youtu.be/dQw4w9WgXcQ\nSupports watch, youtu.be, embed, shorts, and live URLs. Reply to a message containing a URL.\nJoin the * for updates.",
    "zakat": "🕌 Zakat\nCalculate your Zakat in Taka — 2.5% of zakatable wealth above the Nisab (85g gold or 595g silver).\n/zakat — Guided calculator: cash, gold (vori), silver (vori), business assets, debts.\nExample: /zakat 50000 2 0\nQuick form: /zakat <cash_BDT> <gold_vori> <silver_vori> [assets_BDT] [debts_BDT]. Gold/silver rates are live when reachable, otherwise approximate — the result always shows the rate used.\nJoin the * for updates.",
    "prayer": "🕌 Prayer\nDaily prayer times for any city, with a beautiful card and the next prayer countdown.\n/prayer — Prayer times for Dhaka, Bangladesh.\nExample: /prayer chittagong\n/prayer <city> <country> for anywhere else. Example: /prayer london uk\nShows Fajr, Sunrise, Dhuhr, Asr, Maghrib, Isha, Imsak, the Hijri date, and which prayer is next.\nJoin the * for updates.",
    "weather": "🌤️ Weather\nCurrent weather and forecast for any city in the world, with a beautiful photo card.\n/weather — Weather for Dhaka, Bangladesh.\nExample: /weather chittagong\n/weather <city> <country> for anywhere else. Example: /weather london uk\nShows temperature, feels like, humidity, wind, gusts, pressure, UV, sunrise/sunset, and a 7 or 15-day forecast — tap the buttons to switch.\nJoin the * for updates.",
    "reminders": "⏰ Reminders\nVoice notes and text become tasks and reminders.\nSend a voice note like \"Friday 8pm submit assignment\" — I'll transcribe it, find the task and time, and ask you to confirm.\n/remind — Set a reminder from text. Example: /remind tomorrow 9pm study CPC\n/task — Save a plain task. Example: /task buy books\n/tasks — List your open tasks.\n/reminders — List your upcoming reminders.\nAt the due time I'll remind you here, with Done / Snooze buttons. (It only fires if the bot is running at that time.)\nJoin the * for updates.",
    "sports": "🏟️ Live Sports\nAccurate live match data — scores, fixtures and results. No API keys.\n/sports — Hot ongoing + upcoming matches across all sports, then pick a sport for more.\n/live — Same live sports menu.\nFootball: Premier League, La Liga, Serie A, Bundesliga, Ligue 1, Champions League, Europa League.\nCricket: live scores + upcoming + recent, no key needed.\nBasketball: NBA live scores + results.\nTap 🔄 Refresh on any match list for the latest score, or 📅 Recent to see finished matches from the last 7 days.\nJoin the * for updates.",
    "fun": "😂 Fun & Random\nJokes, facts and little games — no API key needed.\n/fun — Open the fun menu: joke, fact, dice, coin flip, 8-ball, random choice.\n/fun 8ball <question> — Ask the magic 8-ball. Example: /fun 8ball will I pass?\n/fun choose <a> <b> <c> — Pick one at random. Example: /fun choose tea coffee juice\n/8ball <question> — Same as /fun 8ball.\nJoin the * for updates.",
    "games": "🎮 Gaming Deals\nGame deals and free games from every major store — free, no key.\n/games — Open the games hub: Top Deals, Free Games, Epic Free Games, Steam Free.\n🔥 Top Deals — best discounts right now across Steam, Epic, GOG, Humble and more.\n🆓 Free Games — every free game across Epic, Steam and free-to-play.\n🎮 Epic Free Games — this week's free Epic games with time left + direct link, and what's coming next.\n💰 Steam Free — Steam games free to keep for a limited time.\n/deal <game> — Search deals for a game. Example: /deal elden ring\nPrices are in USD. Tap 🔄 Refresh for the latest deals.\nJoin the * for updates.",
    "space": "🚀 Science & Space\nLive space data — no API key needed.\n/space — Open the space menu: ISS position, people in space, astronomy picture, space facts.\n🛰️ ISS Now shows the station's live latitude/longitude + a map link.\n👨‍🚀 People in Space shows who's up there right now.\n🌌 Astronomy Picture is NASA's picture of the day.\nJoin the * for updates.",
    "generators": "🔧 Generators\nRandom generators — all local, no API, instant.\n/gen — Open the generator menu: password, username, UUID, color, random number.\n/gen password <length> — Strong random password (8-64 chars, default 16). Tap to copy.\n/gen number <min> <max> — Random number in a range (default 1-100).\nJoin the * for updates.",
    "rich": "✨ Rich Message Editor\nCompose a richly formatted message and send it — all local, no API.\n/rich — Open the editor. /rich <text> opens it with that text already in.\nSend plain text and each message becomes a new line. Tap Bold, Italic, Underline, Strike, Code or Spoiler to style the last line (tap again to remove). 🔗 Link turns the last line into a link — send the URL when asked.\n📤 Send posts the finished message to this chat. 🗑 Clear starts over. ❌ Close exits the editor.\nJoin the * for updates.",
    "summary": "🔥 Summary\nMissed the group chat? /summary sums it up — what was discussed, what was decided, and the key messages to read, with links.\n/summary — Summarise the recent group messages (works in groups). Needs at least 5 messages to summarise.\nThe bot quietly saves the last 200 group messages as they arrive, then 1 Groq call makes the summary. If nothing new happened since the last one, it serves the cached summary — 0 Groq calls.\nNote: it can only summarise messages sent after this feature was added — Telegram bots can't read old chat history.\nJoin the * for updates.",
    "story": "📖 Story — Bengali Stories & Novels\nTop classic গল্প / উপন্যাস from the Internet Archive, free as PDF.\n/story — Open the library: search, most read, browse by author, random pick.\n/story <title or author> — Search directly. Example: /story Gora · /story গোরা · /story Tagore\nTap a book and the bot downloads its PDF and sends it to you. Books over 50 MB get a direct download link instead — Telegram bots can't send bigger files.\nOnly books the Archive offers as a free PDF can be sent (public-domain classics). Modern copyrighted bestsellers are not free anywhere legal, so they can't be sent as PDFs.\nJoin the * for updates.",
}


def _plain(text: str) -> str:
    """Strip the HTML used in welcome/about pages (fallback if
    Telegram ever rejects the markup)."""
    text = re.sub(r"</?blockquote[^>]*>", "", text)
    text = re.sub(r"</?[bi]>", "", text)
    return text.replace("&amp;", "&")


async def _send_html(message, text, reply_markup=None):
    try:
        await message.reply_text(text, reply_markup=reply_markup,
                                 parse_mode="HTML")
    except BadRequest:
        await message.reply_text(_plain(text), reply_markup=reply_markup)


async def _edit_html(query, text, reply_markup=None):
    try:
        await query.edit_message_text(text, reply_markup=reply_markup,
                                      parse_mode="HTML")
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return
        await query.edit_message_text(_plain(text),
                                      reply_markup=reply_markup)


def _welcome_text(first_name: str) -> str:
    # The name is ALWAYS the Telegram user's own first name,
    # read live from the update — never a fixed name. No fixed
    # decoration is prepended either: Mars's own Telegram name
    # already carries its own flags/styling, so a fixed "—🇧🇩"
    # prefix doubled it.
    name = html.escape(first_name or "there")
    return (
        f"👋 Hi <b><i>{name}</i></b>!\n\n"
        "Welcome to <b>Mars Ai Assistant 🔥</b> — your all-in-one Telegram "
        "utilities bot. One bot, <b>38 powerful tools</b>, built to do it "
        "all. ✨\n\n"
        "<blockquote expandable>What you get\n"
        "• 🤖 <b>AI Assistant</b> — Chat directly, smart answers, Bangladesh-first.\n"
        "• ⬇️ <b>Downloaders</b> — Video, music & social media, in one tap.\n"
        "• 🎮 <b>Games, Fun & Space</b> — Best deals, free games, jokes, ISS & more.\n"
        "• 🏟️ <b>Live Sports</b> — Football, cricket & basketball, live scores.\n"
        "• ✨ <b>Rich Message Editor</b> — Build beautiful formatted messages.\n"
        "• 🌤️ <b>Weather, Prayer & Zakat</b> — 15-day forecast, prayer times, Zakat.\n"
        "• 👥 <b>Group Management</b> — Mod tools, warns, locks, welcome & more.\n"
        "• ⏰ <b>Reminders & Everyday Tools</b> — Voice reminders, temp mail, crypto, QR, PDF & 20+ more."
        "</blockquote>\n\n"
        "Tap <b>Main Menu</b> below and explore all 38 tools. "
        "Don't forget to join the channel for updates. 🔥"
    )


def _welcome_keyboard(bot_username):
    # Green theme (whole bot is greenish now): Open, Main Menu,
    # About and Join Channel are all green. Policy & Terms stays
    # red — it's the one accent, like the friend's, and red fits a
    # terms document. The friend's Main Menu / Join Channel were
    # blue; Mars wants green instead.
    rows = []
    if bot_username:
        rows.append([_btn(
            "Open Mars Ai Assistant ↗", style="success",
            url=f"https://t.me/{bot_username}")])
    else:
        rows.append([_btn(
            "Open Mars Ai Assistant", style="success",
            callback_data="ui:menu")])
    rows.append([_btn("⚙️ Main Menu", style="success",
                      callback_data="ui:menu")])
    rows.append([
        _btn("ℹ️ About Me", style="success", callback_data="ui:about"),
        _btn("📝 Policy & Terms", style="danger", callback_data="ui:policy"),
    ])
    rows.append([_btn("📢 Join Channel", style="success",
                      url=CHANNEL_URL)])
    return InlineKeyboardMarkup(rows)


def _about_text() -> str:
    return (
        "ℹ️ <b>About Mars Ai Assistant 🔥</b>\n\n"
        "Mars Ai Assistant 🔥 is your all-in-one Telegram utilities bot — "
        "<b>38 powerful tools</b> in one place: AI chat, downloaders, live "
        "sports, games, weather, prayer, group management, and much more.\n\n"
        "<blockquote expandable>Tech Stack\n"
        "• Language: <b>Python</b> 🐍\n"
        "• Framework: <b>python-telegram-bot</b> 📚\n"
        "• Database: <b>In-memory</b> (no database yet)\n"
        "• Hosting: <b>Android (Termux)</b>"
        "</blockquote>\n\n"
        "<blockquote expandable>Development Team\n"
        "• Creator: <b>Mars</b> 🔥\n"
        "• Assistant: <b>FireOS</b> 🔥"
        "</blockquote>\n\n"
        "Join the channel for updates."
    )


def _uptime() -> str:
    secs = int(time.time() - _STARTED)
    days, secs = divmod(secs, 86400)
    hours, secs = divmod(secs, 3600)
    mins, secs = divmod(secs, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {mins}m"
    if mins:
        return f"{mins}m"
    return f"{secs}s"


def _stats_text() -> str:
    total_cats = sum(len(p) for p in PAGES)
    return (
        "📊 <b>Stats</b>\n\n"
        f"• Categories: <b>{total_cats}</b>\n"
        f"• Commands: <b>{_command_count()}</b>\n"
        f"• Uptime: <b>{_uptime()}</b>"
    )


def _policy_text() -> str:
    return (
        "📝 <b>Policy &amp; Terms</b>\n\n"
        "• Downloaders are for your own and public content, for "
        "personal use only. Don't re-upload other people's content.\n"
        "• The bot never stores your files, tokens, or API keys — "
        "they stay on your device or your host.\n"
        "• AI answers come from #MarsAI (Groq) — they "
        "can be wrong, so double-check important facts.\n"
        "• Be kind: don't spam commands. Heavy use may be "
        "rate-limited."
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = (update.effective_user.first_name
            if update.effective_user else "there")
    await _send_html(update.message, _welcome_text(name),
                     _welcome_keyboard(context.bot.username))


async def ui_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    name = q.from_user.first_name if q.from_user else "there"
    if data == "ui:menu":
        await _edit_html(q, "⚙️ Here are the Mars Ai Assistant 🔥 Options: 👇",
                         menu_keyboard(0))
    elif data in ("ui:back", "ui:start"):
        await _edit_html(q, _welcome_text(name),
                         _welcome_keyboard(context.bot.username))
    elif data == "ui:about":
        await _edit_html(q, _about_text(), InlineKeyboardMarkup([
            [_btn("📢 Join Channel", style="success", url=CHANNEL_URL)],
            [InlineKeyboardButton("Stats", callback_data="ui:stats"),
             InlineKeyboardButton("« Back", callback_data="ui:back")],
        ]))
    elif data == "ui:stats":
        await _edit_html(q, _stats_text(), InlineKeyboardMarkup([[
            InlineKeyboardButton("« Back", callback_data="ui:about"),
        ]]))
    elif data == "ui:policy":
        await _edit_html(q, _policy_text(), InlineKeyboardMarkup([[
            InlineKeyboardButton("« Back", callback_data="ui:back"),
        ]]))


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    try:
        if data.startswith("page:"):
            page = int(data.split(":")[1])
            await q.edit_message_text(
                "⚙️ Here are the Mars Ai Assistant 🔥 Options: 👇",
                reply_markup=menu_keyboard(page),
            )
        elif data.startswith("cat:"):
            cat = data.split(":")[1]
            label = cat.capitalize()
            text = CATEGORY_HELP.get(cat, f"{label}\n\nComing soon.")
            await q.edit_message_text(text, reply_markup=back_keyboard())
    except BadRequest as e:
        # Tapping the same page/category twice raises
        # "Message is not modified" — harmless, ignore it.
        if "message is not modified" not in str(e).lower():
            raise


def register(app):
    _STATS["app"] = app
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(menu_callback, pattern="^(page|cat):"))
    app.add_handler(CallbackQueryHandler(ui_callback, pattern="^ui:"))
