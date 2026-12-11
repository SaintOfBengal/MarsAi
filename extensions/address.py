"""Address category: /fake — realistic fake identities, premium card UI.

The card is clean and minimal — no bullets, no divider clutter:
  🇺🇸 Address — United States
  Full Name / Username / Gender / Street / City/Town /
  State/Province / Postal Code / Phone Number / Password / Country
  + an expandable "Usage Note" blockquote with the testing-only
    disclaimer, and a blue 🔄 Regenerate button that rolls a new
    identity for the same country.

Copyable values: EVERY generated field is in <code> so the
whole identity is tap-to-copy — name, username, gender,
street, city, state, postal, phone, password, country.
Tap-to-copy is a necessary feature for generated data.
- /fake (no country) asks for a country name or code.
- /fake <country> shows one identity card.

Everything is made up locally with the standard library — no API,
no key, no network needed, so it works offline on the phone.

Usage:
- /fake                  — ask for a country
- /fake united kingdom   — one identity from the UK
- /fake bd               — one identity from Bangladesh
- /fake us 3             — 3 identities from the USA (max 5)
- /fake list             — show supported countries

Supported countries: bd, us, uk, in, ca, au.
All data is fictional. Usernames use a random 4-digit number;
no email is shown (the friend's card has none). A disclaimer is
included in every card.
"""
import html
import random
import string

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
)

COUNTRIES = {
    "bd": {
        "name": "Bangladesh", "flag": "🇧🇩",
        "male": ["Arif", "Tanvir", "Sakib", "Rakib", "Hasan", "Mehedi",
                 "Rahim", "Karim", "Imran", "Fahim", "Nayeem", "Sabbir",
                 "Rashed", "Mamun", "Jamal"],
        "female": ["Nusrat", "Fatima", "Ayesha", "Jannat", "Priya",
                   "Nadia", "Sumaiya", "Tasnim", "Farhana", "Rina",
                   "Shila", "Mariam", "Sadia", "Lamia", "Tania"],
        "last": ["Rahman", "Hossain", "Ahmed", "Khan", "Ali", "Islam",
                 "Uddin", "Chowdhury", "Hasan", "Begum", "Akter",
                 "Sultana", "Mia", "Sarkar", "Das"],
        "cities": [("Dhaka", "Dhaka", "1205"), ("Chattogram", "Chattogram", "4000"),
                   ("Sylhet", "Sylhet", "3100"), ("Khulna", "Khulna", "9000"),
                   ("Rajshahi", "Rajshahi", "6000"), ("Barishal", "Barishal", "8200"),
                   ("Rangpur", "Rangpur", "5400"), ("Mymensingh", "Mymensingh", "2200"),
                   ("Cumilla", "Chattogram", "3500"), ("Narayanganj", "Dhaka", "1400")],
        "streets": ["House {n}, Road {n}, Dhanmondi", "Flat {n}B, Gulshan-{n}",
                    "House {n}, Road {n}, Banani", "Holding {n}, Mirpur-{n}",
                    "House {n}, Block {L}, Bashundhara R/A",
                    "Flat {n}A, Uttara Sector {n}"],
        "phone": lambda: "+880 1{}-{}-{}".format(
            random.choice("3456789"),
            "".join(random.choices("0123456789", k=4)),
            "".join(random.choices("0123456789", k=4))),
    },
    "us": {
        "name": "United States", "flag": "🇺🇸",
        "male": ["James", "John", "Robert", "Michael", "William", "David",
                 "Richard", "Joseph", "Thomas", "Charles", "Daniel",
                 "Matthew", "Anthony", "Mark", "Donald"],
        "female": ["Mary", "Patricia", "Jennifer", "Linda", "Elizabeth",
                   "Barbara", "Susan", "Jessica", "Sarah", "Karen",
                   "Nancy", "Lisa", "Betty", "Margaret", "Sandra"],
        "last": ["Smith", "Johnson", "Williams", "Brown", "Jones",
                 "Garcia", "Miller", "Davis", "Rodriguez", "Martinez",
                 "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson"],
        "cities": [("New York", "NY", "10001"), ("Los Angeles", "CA", "90001"),
                   ("Chicago", "IL", "60601"), ("Houston", "TX", "77001"),
                   ("Phoenix", "AZ", "85001"), ("Philadelphia", "PA", "19101"),
                   ("San Antonio", "TX", "78201"), ("San Diego", "CA", "92101"),
                   ("Dallas", "TX", "75201"), ("Austin", "TX", "73301")],
        "streets": ["{n} Main St", "{n} Oak Avenue", "{n} Maple Drive",
                    "{n} Cedar Lane", "{n} Elm Street",
                    "Apt {n}, {n} Park Avenue", "{n} Washington Blvd"],
        "phone": lambda: "+1 ({}) {}-{}".format(
            random.choice([212, 310, 415, 512, 713, 312, 202, 617]),
            random.randint(200, 999), random.randint(1000, 9999)),
    },
    "uk": {
        "name": "United Kingdom", "flag": "🇬🇧",
        "male": ["Oliver", "George", "Harry", "Jack", "Jacob", "Noah",
                 "Charlie", "Thomas", "Oscar", "James", "William",
                 "Henry", "Alfie", "Leo", "Archie"],
        "female": ["Olivia", "Amelia", "Isla", "Ava", "Mia", "Grace",
                   "Freya", "Ivy", "Ella", "Charlotte", "Evie", "Sophie",
                   "Lily", "Sophia", "Emily"],
        "last": ["Smith", "Jones", "Taylor", "Brown", "Williams",
                 "Wilson", "Johnson", "Davies", "Robinson", "Wright",
                 "Thompson", "White", "Harris", "Martin", "Clark"],
        # UK has no states/provinces — the friend's card shows N/A.
        "cities": [("London", "N/A", "SW1A 1AA"),
                   ("Manchester", "N/A", "M1 1AA"),
                   ("Birmingham", "N/A", "B1 1AA"),
                   ("Leeds", "N/A", "LS1 1AA"),
                   ("Glasgow", "N/A", "G1 1AA"),
                   ("Liverpool", "N/A", "L1 1AA"),
                   ("Bristol", "N/A", "BS1 1AA"),
                   ("Edinburgh", "N/A", "EH1 1AA")],
        "streets": ["{n} High Street", "{n} Station Road", "{n} Church Lane",
                    "Flat {n}, {n} King Street", "{n} Victoria Road",
                    "{n} Queen's Avenue"],
        "phone": lambda: "+44 7{} {}".format(
            random.randint(100, 999), random.randint(100000, 999999)),
    },
    "in": {
        "name": "India", "flag": "🇮🇳",
        "male": ["Aarav", "Arjun", "Rohan", "Vikram", "Aditya", "Rahul",
                 "Amit", "Karan", "Nikhil", "Suresh", "Rajesh", "Anil",
                 "Sanjay", "Mohan", "Dev"],
        "female": ["Priya", "Ananya", "Kavya", "Sneha", "Divya", "Meera",
                   "Nisha", "Pooja", "Riya", "Anjali", "Sunita", "Kavita",
                   "Lakshmi", "Neha", "Simran"],
        "last": ["Sharma", "Patel", "Gupta", "Mehta", "Iyer", "Reddy",
                 "Nair", "Singh", "Kumar", "Verma", "Joshi", "Agarwal",
                 "Khan", "Das", "Bose"],
        "cities": [("Mumbai", "Maharashtra", "400001"),
                   ("Delhi", "Delhi", "110001"),
                   ("Bengaluru", "Karnataka", "560001"),
                   ("Chennai", "Tamil Nadu", "600001"),
                   ("Kolkata", "West Bengal", "700001"),
                   ("Hyderabad", "Telangana", "500001"),
                   ("Pune", "Maharashtra", "411001"),
                   ("Jaipur", "Rajasthan", "302001")],
        "streets": ["{n}, MG Road", "{n}, Linking Road",
                    "Flat {n}, {n} Park Street", "{n}, Residency Road",
                    "{n}, Brigade Road", "House {n}, Sector {n}"],
        "phone": lambda: "+91 {}{} {}".format(
            random.randint(6, 9),
            "".join(random.choices("0123456789", k=4)),
            "".join(random.choices("0123456789", k=5))),
    },
    "ca": {
        "name": "Canada", "flag": "🇨🇦",
        "male": ["Liam", "Noah", "William", "James", "Logan", "Benjamin",
                 "Mason", "Ethan", "Lucas", "Jack", "Oliver", "Jacob",
                 "Alexander", "Daniel", "Henry"],
        "female": ["Emma", "Olivia", "Ava", "Sophia", "Mia", "Charlotte",
                   "Amelia", "Harper", "Ella", "Abigail", "Emily",
                   "Elizabeth", "Sofia", "Grace", "Victoria"],
        "last": ["Smith", "Brown", "Tremblay", "Martin", "Roy", "Gagnon",
                 "Wilson", "Lee", "Johnson", "MacDonald", "Taylor",
                 "Clark", "Campbell", "Moore", "White"],
        "cities": [("Toronto", "ON", "M5H 2N2"), ("Vancouver", "BC", "V6B 1A1"),
                   ("Montreal", "QC", "H2Y 1C6"), ("Calgary", "AB", "T2P 1J9"),
                   ("Ottawa", "ON", "K1P 1J1"), ("Edmonton", "AB", "T5J 2R7")],
        "streets": ["{n} Yonge Street", "{n} Queen Street W",
                    "{n} King Street E",
                    "Apt {n}, {n} Rue Sainte-Catherine",
                    "{n} Robson Street", "{n} Jasper Avenue"],
        "phone": lambda: "+1 ({}) {}-{}".format(
            random.choice([416, 604, 514, 403, 613, 647]),
            random.randint(200, 999), random.randint(1000, 9999)),
    },
    "au": {
        "name": "Australia", "flag": "🇦🇺",
        "male": ["Oliver", "Noah", "William", "Jack", "Leo", "Thomas",
                 "James", "Henry", "Charlie", "Lucas", "Alexander",
                 "Lachlan", "Cooper", "Ethan", "Mason"],
        "female": ["Charlotte", "Olivia", "Mia", "Amelia", "Ava", "Isla",
                   "Grace", "Harper", "Sophia", "Ella", "Lily", "Chloe",
                   "Ruby", "Evie", "Zoe"],
        "last": ["Smith", "Jones", "Williams", "Brown", "Wilson", "Taylor",
                 "Johnson", "White", "Martin", "Anderson", "Thompson",
                 "Nguyen", "Thomas", "Walker", "Harris"],
        "cities": [("Sydney", "NSW", "2000"), ("Melbourne", "VIC", "3000"),
                   ("Brisbane", "QLD", "4000"), ("Perth", "WA", "6000"),
                   ("Adelaide", "SA", "5000"), ("Canberra", "ACT", "2600")],
        "streets": ["{n} George Street", "{n} Collins Street",
                    "{n} Queen Street", "{n} Pitt Street",
                    "{n} Chapel Street", "{n} King William Street"],
        "phone": lambda: "+61 4{}{} {} {}".format(
            random.randint(0, 9), random.randint(10, 99),
            random.randint(100, 999), random.randint(100, 999)),
    },
}

ALIASES = {
    "bangladesh": "bd", "usa": "us", "america": "us", "united states": "us",
    "uk": "uk", "gb": "uk", "england": "uk", "britain": "uk",
    "united kingdom": "uk",
    "india": "in", "canada": "ca", "australia": "au",
}

_DIVIDER = "─" * 25


def _random_password(length=12):
    """Random password, mixed case + digits + symbols, like the
    friend's ($W)GJASdJz%h8-). Guarantees one of each class."""
    symbols = "!@#$%^&*()-_=+"
    pw = [random.choice(string.ascii_uppercase),
          random.choice(string.ascii_lowercase),
          random.choice(string.digits),
          random.choice(symbols)]
    pool = string.ascii_letters + string.digits + symbols
    pw += [random.choice(pool) for _ in range(length - 4)]
    random.shuffle(pw)
    return "".join(pw)


def _resolve_country(text: str):
    """Country code for a code, alias, or full name (case-insensitive),
    or None. Multi-word names work: 'united kingdom' -> 'uk'."""
    text = text.strip().lower()
    if text in COUNTRIES:
        return text
    if text in ALIASES:
        return ALIASES[text]
    for code, c in COUNTRIES.items():
        if text == c["name"].lower():
            return code
    return None


def generate_identity(code: str) -> str:
    """One fictional identity for the given country code, as a
    clean premium card: flag header, plain "Label: value" lines
    (no bullets, no divider clutter), and EVERY value in <code>
    so the whole identity is tap-to-copy — name, username,
    gender, street, city, state, postal, phone, password,
    country. Plus the expandable Usage Note."""
    c = COUNTRIES[code]
    gender = random.choice(["Male", "Female"])
    first = random.choice(c["male"] if gender == "Male" else c["female"])
    last = random.choice(c["last"])
    city, state, postcode = random.choice(c["cities"])
    street = random.choice(c["streets"]).format(
        n=random.randint(1, 250), L=random.choice("ABCDEFGH"))
    username = f"{first.lower()}{last.lower()}{random.randint(1000, 9999)}"
    password = _random_password()
    esc = html.escape
    return "\n".join([
        f"{c['flag']} <b>Address — {esc(c['name'])}</b>",
        "",
        f"<b>Full Name:</b> <code>{esc(first)} {esc(last)}</code>",
        f"<b>Username:</b> <code>{esc(username)}</code>",
        f"<b>Gender:</b> <code>{gender}</code>",
        f"<b>Street:</b> <code>{esc(street)}</code>",
        f"<b>City/Town:</b> <code>{esc(city)}</code>",
        f"<b>State/Province:</b> <code>{esc(state)}</code>",
        f"<b>Postal Code:</b> <code>{esc(postcode)}</code>",
        f"<b>Phone Number:</b> <code>{esc(c['phone']())}</code>",
        f"<b>Password:</b> <code>{esc(password)}</code>",
        f"<b>Country:</b> <code>{esc(c['name'])}</code>",
        "",
        "<blockquote expandable>Usage Note\n"
        "⚠️ Randomly generated data for testing purposes only.</blockquote>",
    ])


def _country_list_text() -> str:
    lines = ["🌍 <b>Supported countries:</b>\n"]
    for code, c in COUNTRIES.items():
        lines.append(f"{c['flag']} {c['name']} — <code>/fake {code}</code>")
    lines.append("\nExample: <code>/fake bd</code> or <code>/fake us 3</code> (max 5).")
    return "\n".join(lines)


# Blue Regenerate button, like the friend's. python-telegram-bot
# added `style` in 22.7; older versions raise TypeError, so detect
# it once and degrade to a plain button instead of crashing.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _fake_keyboard(code: str):
    if _BTN_STYLE:
        btn = InlineKeyboardButton(
            "🔄 Regenerate", callback_data=f"fake:regen:{code}",
            style="primary")
    else:
        btn = InlineKeyboardButton(
            "🔄 Regenerate", callback_data=f"fake:regen:{code}")
    return InlineKeyboardMarkup([[btn]])


async def _reply_html(update, text, **kwargs):
    """Send with HTML; plain-text fallback if Telegram can't parse it."""
    try:
        await update.message.reply_text(text, parse_mode="HTML", **kwargs)
    except BadRequest:
        await update.message.reply_text(text, **kwargs)


async def fake_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = [a.lower() for a in context.args]
    if args and args[0] in ("list", "help", "countries"):
        await _reply_html(update, _country_list_text())
        return
    count = 1
    words = []
    for a in args:
        if a.isdigit():
            count = max(1, min(5, int(a)))
        else:
            words.append(a)
    if not words:
        # No country given — ask for one, like the friend's bot.
        await update.message.reply_text(
            "Provide a country name or code.\n"
            "Example: /fake united kingdom")
        return
    code = _resolve_country(" ".join(words))
    if code is None:
        await _reply_html(
            update,
            f"❌ Unknown country: {' '.join(words)}\n\n"
            + _country_list_text(),
        )
        return
    for _ in range(count):
        await _reply_html(update, generate_identity(code),
                          reply_markup=_fake_keyboard(code))


async def fake_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🔄 Regenerate button: roll a new identity for the same country
    and update the card in place."""
    q = update.callback_query
    await q.answer()
    parts = (q.data or "").split(":")
    if len(parts) != 3 or parts[1] != "regen":
        return
    code = parts[2]
    if code not in COUNTRIES:
        return
    try:
        await q.edit_message_text(
            generate_identity(code), parse_mode="HTML",
            reply_markup=_fake_keyboard(code))
    except BadRequest:
        pass


def register(app):
    app.add_handler(CommandHandler("fake", fake_cmd))
    app.add_handler(CallbackQueryHandler(fake_callback, pattern="^fake:"))
