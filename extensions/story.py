"""Story — Bengali stories & novels as PDF, free from the
Internet Archive (archive.org), the world's biggest free
library. 48,000+ Bengali books live there, mostly public-domain
classics — Tagore, Bankim, Sarat Chandra, Bibhutibhushan and
more. The bot searches the Archive, you tap a book, and it
downloads the PDF and sends it to you.

Fiction only: this is for গল্প (stories) and উপন্যাস (novels)
— nothing else. Every search result passes through a blocklist
(FICTION_BLOCK) that drops religious books, madrasa books,
textbooks, documents, poetry and drama, so those never show
up in Search, Most read, Random or Browse by author. A few
non-fiction books with neutral titles can still slip through
— the filter removes the dominant categories, it is not a
perfect genre classifier.

Commands (handler-only — the / list is full at 100/100):
- /story — menu: search, most read, browse by author, random
- /story <title or author> — search, e.g. /story Gora,
  /story গোরা, /story Tagore, /story Devdas

How it works:
- Search: archive.org Advanced Search, language Bengali,
  mediatype texts, sorted by downloads.
- PDF: the item's metadata lists its files; the bot picks the
  SMALLEST PDF under Telegram's 50 MB send limit — on slow
  mobile data the file size is the download time (and the
  upload time too), so the lightest file wins. Bigger than
  50 MB, or no free PDF at all, and you get a direct download
  link instead of a file. The sent PDF's caption shows just
  title, author and size — no source label.
- Browse by author: 100+ famous Bengali writers (classic to
  modern), paginated 10 per page.
- Honest limit: only books the Archive offers as a free PDF
  can be sent. Modern copyrighted bestsellers (Humayun Ahmed,
  Sunil Gangopadhyay, Samaresh Majumdar…) are not free anywhere
  legal, so the bot cannot send those as PDFs — it will say so
  instead of handing you a pirate copy.

No API key, no login — the Archive is free and open.
"""

import asyncio
import html
import io
import re
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TimedOut
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
    filters,
)

SEARCH_URL = "https://archive.org/advancedsearch.php"
META_URL = "https://archive.org/metadata/{ident}"
DL_URL = "https://archive.org/download/{ident}/{fname}"

MAX_PDF = 49 * 1024 * 1024  # Telegram bot send limit is 50 MB
ROWS = 6  # results per page

VERSION = "1.0"

# Famous Bengali authors to browse by — 100+ writers from
# Bangladesh and West Bengal, classic to modern.
# (slug, Bengali label, Archive creator search term)
AUTHORS = [
    ("tagore", "রবীন্দ্রনাথ ঠাকুর", "Tagore, Rabindranath"),
    ("sarat", "শরৎচন্দ্র চট্টোপাধ্যায়", "Chattopadhyay, Sarat Chandra"),
    ("bankim", "বঙ্কিমচন্দ্র চট্টোপাধ্যায়", "Chatterjee, Bankim Chandra"),
    ("bibhuti", "বিভূতিভূষণ বন্দ্যোপাধ্যায়", "Bandopadhyay, Bibhutibhushan"),
    ("nazrul", "কাজী নজরুল ইসলাম", "Nazrul Islam, Kazi"),
    ("madhusudan", "মাইকেল মধুসূদন দত্ত", "Dutt, Michael Madhusudan"),
    ("rokeya", "বেগম রোকেয়া", "Hossain, Rokeya Sakhawat"),
    ("sukumar", "সুকুমার রায়", "Ray, Sukumar"),
    ("vidyasagar", "ঈশ্বরচন্দ্র বিদ্যাসাগর", "Vidyasagar, Ishwar Chandra"),
    ("dinabandhu", "দীনবন্ধু মিত্র", "Mitra, Dinabandhu"),
    ("tarashankar", "তারাশঙ্কর বন্দ্যোপাধ্যায়", "Bandopadhyay, Tarashankar"),
    ("manik", "মানিক বন্দ্যোপাধ্যায়", "Bandopadhyay, Manik"),
    ("bibhutimukh", "বিভূতিভূষণ মুখোপাধ্যায়", "Mukhopadhyay, Bibhutibhushan"),
    ("annada", "অন্নদাশঙ্কর রায়", "Ray, Annada Shankar"),
    ("premendra", "প্রেমেন্দ্র মিত্র", "Mitra, Premendra"),
    ("achintya", "অচিন্ত্যকুমার সেনগুপ্ত", "Sengupta, Achintya Kumar"),
    ("buddhadeb", "বুদ্ধদেব বসু", "Bosu, Buddhadeb"),
    ("jibanananda", "জীবনানন্দ দাশ", "Das, Jibanananda"),
    ("sudhindra", "সুধীন্দ্রনাথ দত্ত", "Dutta, Sudhindranath"),
    ("amiya", "অমিয় চক্রবর্তী", "Chakravarty, Amiya"),
    ("bishnudey", "বিষ্ণু দে", "Dey, Bishnu"),
    ("samarsen", "সমর সেন", "Sen, Samar"),
    ("subhas", "সুভাষ মুখোপাধ্যায়", "Mukhopadhyay, Subhas"),
    ("shakti", "শক্তি চট্টোপাধ্যায়", "Chattopadhyay, Shakti"),
    ("sunil", "সুনীল গঙ্গোপাধ্যায়", "Gangopadhyay, Sunil"),
    ("samareshmaj", "সমরেশ মজুমদার", "Majumdar, Samaresh"),
    ("shirshendu", "শীর্ষেন্দু মুখোপাধ্যায়", "Mukhopadhyay, Shirshendu"),
    ("mahasweta", "মহাশ্বেতা দেবী", "Devi, Mahasweta"),
    ("ashapurna", "আশাপূর্ণা দেবী", "Devi, Ashapurna"),
    ("leela", "লীলা মজুমদার", "Majumdar, Leela"),
    ("satyajit", "সত্যজিৎ রায়", "Ray, Satyajit"),
    ("upendra", "উপেন্দ্রকিশোর রায়চৌধুরী", "Ray Chowdhury, Upendrakishore"),
    ("dakshin", "দক্ষিণারঞ্জন মিত্র মজুমদার", "Majumder, Dakshinaranjan Mitra"),
    ("hemendra", "হেমেন্দ্রকুমার রায়", "Roy, Hemendra Kumar"),
    ("sharadindu", "শরদিন্দু বন্দ্যোপাধ্যায়", "Bandyopadhyay, Sharadindu"),
    ("nihar", "নীহাররঞ্জন গুপ্ত", "Gupta, Nihar Ranjan"),
    ("bimalmitra", "বিমল মিত্র", "Mitra, Bimal"),
    ("narayan", "নারায়ণ সান্যাল", "Sanyal, Narayan"),
    ("sanjib", "সঞ্জীব চট্টোপাধ্যায়", "Chattopadhyay, Sanjib"),
    ("atin", "অতীন বন্দ্যোপাধ্যায়", "Bandyopadhyay, Atin"),
    ("dibyendu", "দিব্যেন্দু পালিত", "Palit, Dibyendu"),
    ("amarm", "অমর মিত্র", "Mitra, Amar"),
    ("abulbashar", "আবুল বাশার", "Bashar, Abul"),
    ("siraj", "সৈয়দ মোস্তফা সিরাজ", "Siraj, Syed Mustafa"),
    ("motinandi", "মতি নন্দী", "Nandi, Moti"),
    ("santosh", "সন্তোষকুমার ঘোষ", "Ghosh, Santosh Kumar"),
    ("nabaneeta", "নবনীতা দেব সেন", "Dev Sen, Nabaneeta"),
    ("suchitra", "সুচিত্রা ভট্টাচার্য", "Bhattacharya, Suchitra"),
    ("banibasu", "বাণী বসু", "Basu, Bani"),
    ("tilottama", "তিলোত্তমা মজুমদার", "Majumdar, Tilottama"),
    ("anita", "অনিতা অগ্নিহোত্রী", "Agnihotri, Anita"),
    ("taslima", "তসলিমা নাসরিন", "Nasrin, Taslima"),
    ("humayun", "হুমায়ূন আহমেদ", "Ahmed, Humayun"),
    ("zafar", "মুহম্মদ জাফর ইকবাল", "Iqbal, Muhammad Zafar"),
    ("anisul", "আনিসুল হক", "Hoque, Anisul"),
    ("milan", "ইমদাদুল হক মিলন", "Milan, Imdadul Haq"),
    ("selina", "সেলিনা হোসেন", "Hossain, Selina"),
    ("shawkat", "শওকত ওসমান", "Osman, Shawkat"),
    ("shamsulhaq", "সৈয়দ শামসুল হক", "Haq, Syed Shamsul"),
    ("almahmud", "আল মাহমুদ", "Mahmud, Al"),
    ("shamsur", "শামসুর রহমান", "Rahman, Shamsur"),
    ("nirmalendu", "নির্মলেন্দু গুণ", "Goon, Nirmalendu"),
    ("rafiqazad", "রফিক আজাদ", "Azad, Rafiq"),
    ("abulhasan", "আবুল হাসান", "Hasan, Abul"),
    ("hasanazizul", "হাসান আজিজুল হক", "Huq, Hasan Azizul"),
    ("elias", "আখতারুজ্জামান ইলিয়াস", "Elias, Akhtaruzzaman"),
    ("shahidul", "শহীদুল জহির", "Zahir, Shahidul"),
    ("rashidkarim", "রশীদ করীম", "Karim, Rashid"),
    ("abuishaq", "আবু ইসহাক", "Ishaq, Abu"),
    ("abulmansur", "আবুল মনসুর আহমদ", "Ahmad, Abul Mansur"),
    ("wadud", "কাজী আবদুল ওদুদ", "Wadud, Kazi Abdul"),
    ("jasimuddin", "জসীমউদ্দীন", "Jasimuddin"),
    ("farrukh", "ফররুখ আহমদ", "Ahmad, Farrukh"),
    ("golammostafa", "গোলাম মোস্তফা", "Mostafa, Golam"),
    ("sufia", "সুফিয়া কামাল", "Kamal, Sufia"),
    ("jahanara", "জাহানারা ইমাম", "Imam, Jahanara"),
    ("nilima", "নীলিমা ইব্রাহিম", "Ibrahim, Nilima"),
    ("rabeya", "রাবেয়া খাতুন", "Khatun, Rabeya"),
    ("rizia", "রিজিয়া রহমান", "Rahman, Rizia"),
    ("moinul", "মইনুল আহসান সাবের", "Saber, Moinul Ahsan"),
    ("haripada", "হরিপদ দত্ত", "Datta, Haripada"),
    ("bimalkar", "বিমল কর", "Kar, Bimal"),
    ("ramapada", "রমাপদ চৌধুরী", "Chowdhury, Ramapada"),
    ("sagarmoy", "সাগরময় ঘোষ", "Ghosh, Sagarmoy"),
    ("gajendra", "গজেন্দ্রকুমার মিত্র", "Mitra, Gajendra Kumar"),
    ("narendra", "নরেন্দ্রনাথ মিত্র", "Mitra, Narendra Nath"),
    ("jyotirindra", "জ্যোতিরিন্দ্র নন্দী", "Nandi, Jyotirindra"),
    ("manoj", "মনোজ বসু", "Basu, Manoj"),
    ("subodh", "সুবোধ ঘোষ", "Ghosh, Subodh"),
    ("samareshbasu", "সমরেশ বসু", "Basu, Samaresh"),
    ("prafulla", "প্রফুল্ল রায়", "Roy, Prafulla"),
    ("amitav", "অমিতাভ ঘোষ", "Ghosh, Amitav"),
    ("jhumpa", "ঝুম্পা লাহিড়ী", "Lahiri, Jhumpa"),
    ("dinesh", "দীনেশচন্দ্র সেন", "Sen, Dinesh Chandra"),
    ("ramesh", "রমেশচন্দ্র মজুমদার", "Majumdar, Ramesh Chandra"),
    ("suniti", "সুনীতিকুমার চট্টোপাধ্যায়", "Chatterji, Suniti Kumar"),
    ("sukumarsen", "সুকুমার সেন", "Sen, Sukumar"),
    ("jagadish", "জগদীশচন্দ্র বসু", "Bose, Jagadish Chandra"),
    ("prafullach", "প্রফুল্লচন্দ্র রায়", "Ray, Prafulla Chandra"),
    ("kaliprasanna", "কালীপ্রসন্ন সিংহ", "Singha, Kaliprasanna"),
    ("peary", "প্যারীচাঁদ মিত্র", "Mitra, Peary Chand"),
    ("bhudeb", "ভূদেব মুখোপাধ্যায়", "Mukhopadhyay, Bhudeb"),
    ("rajnarayan", "রাজনারায়ণ বসু", "Basu, Rajnarayan"),
    ("akshay", "অক্ষয়কুমার দত্ত", "Dutta, Akshay Kumar"),
    ("debendra", "দেবেন্দ্রনাথ ঠাকুর", "Tagore, Debendranath"),
    ("keshab", "কেশবচন্দ্র সেন", "Sen, Keshab Chandra"),
    ("shibnath", "শিবনাথ শাস্ত্রী", "Shastri, Shibnath"),
    ("rammohun", "রামমোহন রায়", "Roy, Rammohun"),
    ("girish", "গিরিশচন্দ্র ঘোষ", "Ghosh, Girish Chandra"),
    ("dwijendra", "দ্বিজেন্দ্রলাল রায়", "Ray, Dwijendralal"),
    ("kshirod", "ক্ষীরোদপ্রসাদ বিদ্যাবিনোদ", "Vidyabinod, Kshirodprasad"),
    ("amritlal", "অমৃতলাল বসু", "Basu, Amritlal"),
    ("nabin", "নবীনচন্দ্র সেন", "Sen, Nabinchandra"),
]

# Fiction-only filter. /story is for Bengali stories (গল্প) and
# novels (উপন্যাস) ONLY — no religion, no madrasa books, no
# documents, no textbooks, no poetry, no drama. The Archive's
# Bengali catalogue is dominated by Islamic/madrasa books, so
# every search result is filtered through this blocklist
# (title + subject, NOT creator — authors named Muhammad etc.
# write fiction). Anything matching a keyword is dropped.
# A few non-fiction books with neutral titles will still slip
# through — the filter removes the dominant categories, it is
# not a perfect genre classifier.
FICTION_BLOCK = [
    # Bengali script: Islam / religion
    "কুরআন", "কোরআন", "কোরান", "হাদিস", "হাদীস", "তাফসির", "তাফসীর",
    "ফিকহ", "ফিকাহ", "মাদ্রাসা", "মাদরাসা", "ইসলাম", "ইসলামী", "মুসলিম",
    "নামাজ", "নামায", "রোজা", "রোযা", "হজ", "যাকাত", "জালালাইন",
    "তিরমিজি", "তিরমিযী", "বুখারি", "বুখারী", "সহিহ", "সহীহ",
    "সুন্নাহ", "সুন্নত", "শরিয়া", "শরীয়া", "আকিদা", "আকীদা",
    "তাওহিদ", "তাওহীদ", "দেওবন্দ", "কওমি", "কওমী", "তাবলিগ", "তাবলীগ",
    "দরস", "ফাজিল", "কামিল", "হিফজ", "হিফয", "মক্তব", "খুতবা",
    "তাসাউফ", "সুফি", "ওয়াজ", "বয়ান", "দোয়া", "জিকির", "যিকির",
    "আলিম", "সিরাত", "সীরাত", "নবী", "রাসুল", "মুফতি", "আল্লামা",
    "নাস্তিক", "নাস্তিকতা", "তন্ত্র", "পুরোহিত", "কামসূত্র",
    "মনোবিজ্ঞান", "সাইকোলজি", "সহজ পাঠ", "সঞ্চয়িতা",
    # Bengali script: Hindu religion
    "গীতা", "ভগবদ", "রামায়ণ", "রামায়ন", "মহাভারত", "পুরাণ", "পুরান",
    "বেদ", "উপনিষদ", "ধর্ম", "পূজা", "পুজা", "মন্দির", "ভক্তি",
    # Bengali script: academic / documents / non-fiction
    "প্রশ্ন", "পরীক্ষা", "সিলেবাস", "পাঠ্যবই", "ব্যাকরণ", "ইতিহাস",
    "জীবনী", "আত্মজীবনী", "প্রবন্ধ", "অভিধান", "বিজ্ঞান", "গণিত",
    "ভূগোল", "অর্থনীতি", "রাজনীতি", "আইন", "চিকিৎসা", "কৃষি",
    # Bengali script: poetry / drama (not story/novel)
    "কবিতা", "কাব্য", "নাটক", "নাটিকা", "যাত্রা",
    # Latin: Islam / religion
    "quran", "qur'an", "koran", "hadith", "hadis", "hadees", "tafsir",
    "tafseer", "fiqh", "madrasa", "madrasha", "madrasah", "madrassa",
    "islam", "islami", "islamic", "muslim", "namaz", "namaaz", "salat",
    "salah", "roza", "sawm", "hajj", "zakat", "zakah", "jalalain",
    "jalalayn", "tirmizi", "tirmidhi", "bukhari", "sahih", "saheeh",
    "sunnah", "sunna", "sunnat", "sharia", "shariah", "aqidah",
    "aqeedah", "tawhid", "tauhid", "deoband", "qawmi", "tabligh",
    "tablighi", "dars", "fazil", "kamil", "hifz", "maktab", "khutba",
    "khutbah", "tasawwuf", "sufi", "bayan", "dhikr", "alim", "sirat",
    "seerat", "nabi", "rasul", "mufti", "allama", "atheist", "atheism",
    "tantra", "tantrasar", "purohit", "kamasutra", "kam-sutra",
    "kama sutra", "kamsutram", "psychology", "self-help", "self help",
    "sahaj path", "sanchayita",
    # Latin: Hindu religion
    "gita", "geeta", "bhagavad", "ramayan", "ramayana", "mahabharat",
    "mahabharata", "puran", "purana", "veda", "upanishad", "dharma",
    "puja", "pooja", "mandir", "bhakti",
    # Latin: academic / documents / non-fiction
    "question", "exam", "syllabus", "textbook", "grammar", "byakaran",
    "itihas", "history", "jiboni", "biography", "attajiboni",
    "autobiography", "probandha", "probandho", "essay", "abhidhan",
    "dictionary", "biggan", "bigyan", "science", "gonit", "mathematics",
    "bhugol", "geography", "arthaniti", "economics", "rajniti",
    "politics", "chikitsha", "medicine", "krishi", "agriculture",
    # Latin: poetry / drama
    "kabita", "kobita", "kabbo", "kabya", "kavya", "natok", "drama",
    "natika", "jatra", "poem", "poetry",
]


def _is_fiction(doc):
    """True if a search result looks like a story/novel, not a
    religious, madrasa, document, textbook, poetry or drama book.
    Checks title + subject against FICTION_BLOCK."""
    parts = []
    title = doc.get("title")
    if title:
        parts.append(str(title))
    subj = doc.get("subject")
    if subj:
        if isinstance(subj, list):
            parts.extend(str(x) for x in subj)
        else:
            parts.append(str(subj))
    text = " ".join(parts).lower()
    return not any(k.lower() in text for k in FICTION_BLOCK)


# Raw Archive rows fetched per results page. The fiction filter
# drops most of the top downloads (religious books), so we fetch
# a wide window and keep the first ROWS that pass.
FETCH = 60

# Short pick keys -> (identifier, title, creator). Callback data
# is capped at 64 bytes, so long Archive identifiers go here.
_PICKS = {}
_PICK_SEQ = [0]

# chat_id -> (kind, query, page). kind: "search" | "top" | "author".
_SESSIONS = {}

# (chat_id, user_id) waiting to type a search query after tapping
# "Search a book". Their next plain text becomes a story search
# (and is consumed so it never reaches AI / downloaders).
_AWAITING = set()


def _next_key():
    _PICK_SEQ[0] += 1
    return f"p{_PICK_SEQ[0]}"


def _clean(text, limit=80):
    """One-line, HTML-safe title/author for display."""
    if not text:
        return "—"
    if isinstance(text, list):
        text = text[0] if text else "—"
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return html.escape(text)


def _fmt_dl(n):
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _search(query, page=0, rows=ROWS, sort="downloads desc"):
    """Archive search. Returns (docs, num_found). Each doc has
    identifier, title, creator, year, downloads."""
    import requests
    params = {
        "q": query,
        "fl[]": ["identifier", "title", "creator", "year",
                 "downloads", "subject"],
        "rows": rows,
        "page": page + 1,
        "sort[]": sort,
        "output": "json",
    }
    r = requests.get(SEARCH_URL, params=params, timeout=25)
    r.raise_for_status()
    data = r.json().get("response", {})
    return data.get("docs", []), data.get("numFound", 0)


def _search_fiction(query, page=0, rows=ROWS):
    """Search, keeping only stories/novels. Fetches a wide raw
    window (FETCH rows) per page and returns the first `rows`
    that pass _is_fiction, plus the raw total for paging."""
    docs, num_found = _search(query, page, rows=FETCH)
    kept = [d for d in docs if _is_fiction(d)]
    return kept[:rows], num_found


def _book_query(text):
    """Search clause for a user's title/author text."""
    q = re.sub(r"\s+", " ", text.strip())
    safe = q.replace('"', "").replace("(", "").replace(")", "")
    return (
        f'(title:("{safe}") OR creator:("{safe}") OR '
        f'title:({safe}) OR creator:({safe})) '
        f"AND language:(ben) AND mediatype:(texts)"
    )


def _top_query():
    return "language:(ben) AND mediatype:(texts)"


def _author_query(term):
    return (
        f'creator:("{term}") AND language:(ben) '
        f"AND mediatype:(texts)"
    )


def _best_pdf(ident):
    """Best downloadable PDF for an Archive item.

    Returns (filename, size_bytes, url) for a PDF under the send
    limit, ("", size, url) if a PDF exists but is too big, or
    None if the item has no downloadable PDF at all."""
    import requests
    r = requests.get(META_URL.format(ident=ident), timeout=25)
    r.raise_for_status()
    files = r.json().get("files", [])
    pdfs = []
    for f in files:
        name = f.get("name", "")
        if not name.lower().endswith(".pdf"):
            continue
        try:
            size = int(f.get("size", 0))
        except (TypeError, ValueError):
            size = 0
        pdfs.append((name, size))
    if not pdfs:
        return None
    # Smallest PDF first — on slow mobile data the file size IS the
    # download time (and the upload time too), so the lightest file
    # wins. The _text.pdf is usually the smallest, but not always.
    pdfs.sort(key=lambda p: p[1] or 0)
    for name, size in pdfs:
        if 0 < size <= MAX_PDF:
            return name, size, DL_URL.format(ident=ident, fname=name)
    name, size = pdfs[0]
    return "", size, DL_URL.format(ident=ident, fname=name)


def _download(url, max_bytes=MAX_PDF, deadline=180, progress=None):
    """Stream a file, aborting over max_bytes. Returns bytes.

    deadline: total seconds allowed for the whole download — the
    requests timeout only fires when NO data arrives at all, so a
    slow trickle would otherwise hang forever on a 0.01 MB/s
    connection. Raises TimeoutError past the deadline.
    progress: optional dict updated with {"downloaded": bytes,
    "total": bytes} so the caller can show progress."""
    import requests
    start = time.time()
    r = requests.get(url, stream=True, timeout=30)
    r.raise_for_status()
    total_hint = 0
    try:
        total_hint = int(r.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        total_hint = 0
    if progress is not None:
        progress["total"] = total_hint
    buf = io.BytesIO()
    total = 0
    for chunk in r.iter_content(chunk_size=65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise RuntimeError("file too big")
        if time.time() - start > deadline:
            raise TimeoutError(
                f"download too slow ({total / 1048576:.1f} MB in "
                f"{deadline}s)")
        buf.write(chunk)
        if progress is not None:
            progress["downloaded"] = total
    return buf.getvalue()


def _menu_text():
    return (
        "📖 <b>Bengali Stories &amp; Novels</b>\n\n"
        "Only গল্প and উপন্যাস — classic Bengali stories and "
        "novels, free as PDF. No religious, madrasa, textbook or "
        "document books here.\n\n"
        "🔍 Search any title or author, or browse below.\n"
        "Tip: <code>/story Gora</code> · <code>/story গোরা</code> · "
        "<code>/story Tagore</code>"
    )


def _menu_keyboard():
    rows = [
        [InlineKeyboardButton("🔍 Search a book",
                              callback_data="story:ask")],
        [InlineKeyboardButton("🔥 Most read",
                              callback_data="story:top:0"),
         InlineKeyboardButton("🎲 Random pick",
                              callback_data="story:rand")],
        [InlineKeyboardButton("✍️ Browse by author",
                              callback_data="story:authors:0")],
        [InlineKeyboardButton("❌ Close",
                              callback_data="story:close")],
    ]
    return InlineKeyboardMarkup(rows)


def _authors_keyboard(page=0):
    """Paginated author list — 10 per page, 2 per row."""
    per = 10
    total_pages = max(1, -(-len(AUTHORS) // per))
    page = max(0, min(page, total_pages - 1))
    rows = []
    chunk = AUTHORS[page * per:(page + 1) * per]
    for i in range(0, len(chunk), 2):
        pair = chunk[i:i + 2]
        rows.append([
            InlineKeyboardButton(label,
                                 callback_data=f"story:author:{slug}:0")
            for slug, label, _ in pair
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"story:authors:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"story:authors:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("« Back",
                                      callback_data="story:menu")])
    return InlineKeyboardMarkup(rows), page, total_pages


def _authors_text(page, total_pages):
    return (
        "✍️ <b>Browse by author</b>\n\n"
        f"Pick a famous writer — {len(AUTHORS)} authors, their "
        "most-read Bengali books, free as PDF.\n\n"
        f"Page {page + 1} of {total_pages}"
    )


def _results_text(docs, num_found, page, heading, raw_per_page=ROWS):
    lines = [f"📖 <b>{html.escape(heading)}</b>\n"]
    if not docs:
        lines.append("Nothing found. Try another title or author — "
                     "e.g. <code>/story Gora</code> or "
                     "<code>/story Sarat Chandra</code>.")
        return "\n".join(lines)
    for i, d in enumerate(docs, 1):
        title = _clean(d.get("title"), 70)
        creator = _clean(d.get("creator"), 50)
        year = d.get("year") or ""
        dl = _fmt_dl(d.get("downloads"))
        meta = " · ".join(x for x in [creator, str(year) if year else "",
                                       f"⬇️ {dl}" if dl else ""] if x)
        lines.append(f"{i}. <b>{title}</b>")
        if meta:
            lines.append(f"   {meta}")
    total_pages = max(1, -(-num_found // raw_per_page))
    lines.append(f"\nPage {page + 1} of {total_pages} · "
                 f"{num_found:,} books found")
    lines.append("Tap a number to get its PDF 👇")
    return "\n".join(lines)


def _results_keyboard(docs, page, num_found, nav_prefix,
                      raw_per_page=ROWS):
    rows = []
    for i, d in enumerate(docs, 1):
        ident = d.get("identifier", "")
        key = _next_key()
        _PICKS[key] = (ident, d.get("title"), d.get("creator"))
        label = re.sub(r"\s+", " ", str(d.get("title") or ident)).strip()
        if len(label) > 34:
            label = label[:33] + "…"
        rows.append([InlineKeyboardButton(
            f"{i}. {label}", callback_data=f"story:dl:{key}")])
    total_pages = max(1, -(-num_found // raw_per_page))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"{nav_prefix}:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"{nav_prefix}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("« Menu",
                                      callback_data="story:menu")])
    return InlineKeyboardMarkup(rows)


async def _show_results(query, chat_id, message, page, heading,
                        nav_prefix, edit=False):
    """Run a fiction-only search and show (or edit) the result list."""
    try:
        docs, num_found = await asyncio.to_thread(
            _search_fiction, query, page)
    except Exception:
        text = ("❌ The library didn't answer. Check the connection "
                "and try again.")
        if edit:
            await message.edit_text(text)
        else:
            await message.reply_text(text)
        return
    _SESSIONS[chat_id] = (nav_prefix, query, page)
    text = _results_text(docs, num_found, page, heading, FETCH)
    kb = _results_keyboard(docs, page, num_found, nav_prefix, FETCH)
    if edit:
        await message.edit_text(text, parse_mode="HTML",
                                reply_markup=kb)
    else:
        await message.reply_text(text, parse_mode="HTML",
                                 reply_markup=kb)


async def story_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        query = " ".join(context.args)
        await _show_results(
            _book_query(query), update.effective_chat.id,
            update.message, 0, f"Search: {query}", "story:search")
        return
    await update.message.reply_text(
        _menu_text(), parse_mode="HTML",
        reply_markup=_menu_keyboard())


async def _send_pdf(update, context, query, key):
    """Download the picked book's PDF and send it."""
    pick = _PICKS.get(key)
    if not pick:
        await query.edit_message_text(
            "❌ That book expired from the list — search again.")
        return
    ident, title, creator = pick
    title_s = _clean(title, 60)
    await query.edit_message_text(
        f"📥 Downloading <b>{title_s}</b>…\n"
        "Big classic books can take a minute on slow data.",
        parse_mode="HTML")
    try:
        found = await asyncio.to_thread(_best_pdf, ident)
    except Exception:
        await query.edit_message_text(
            "❌ The library didn't answer. Try again in a bit.")
        return
    if found is None:
        await query.edit_message_text(
            f"❌ <b>{title_s}</b> has no free PDF to download.\n"
            "Some books on the Archive are borrow-only (still under "
            "copyright). Try another edition, or another book.",
            parse_mode="HTML")
        return
    fname, size, url = found
    if not fname:
        mb = size / 1048576
        await query.edit_message_text(
            f"📖 <b>{title_s}</b>\n\n"
            f"This PDF is {mb:.0f} MB — over Telegram's 50 MB file "
            "limit, so I can't send it in chat.\n"
            f"Download it directly: {url}",
            parse_mode="HTML")
        return
    size_mb = size / 1048576
    progress = {"downloaded": 0, "total": size}

    async def _progress_loop():
        """Edit the status message every 15s with MB downloaded,
        so a slow download never looks stuck."""
        while True:
            await asyncio.sleep(15)
            got = progress["downloaded"] / 1048576
            tot = progress["total"] / 1048576 or size_mb
            try:
                await query.edit_message_text(
                    f"📥 Downloading <b>{title_s}</b>…\n"
                    f"{got:.1f} MB / {tot:.1f} MB — still going, "
                    "slow data just takes a while.",
                    parse_mode="HTML")
            except Exception:
                return

    await query.edit_message_text(
        f"📥 Downloading <b>{title_s}</b>… ({size_mb:.1f} MB)\n"
        "Slow data just takes a while — I'll keep you posted.",
        parse_mode="HTML")
    task = asyncio.create_task(_progress_loop())
    try:
        data = await asyncio.to_thread(_download, url, MAX_PDF, 180,
                                       progress)
    except TimeoutError:
        await query.edit_message_text(
            f"📖 <b>{title_s}</b> ({size_mb:.1f} MB)\n\n"
            "The download is too slow on this connection right now "
            "— I stopped it instead of leaving you hanging.\n"
            "Download it directly in your browser (it can resume "
            "there):\n"
            f"{url}\n\n"
            "Or try again when your data is faster.",
            parse_mode="HTML")
        return
    except Exception:
        await query.edit_message_text(
            "❌ The download failed — the library may be slow right "
            "now. Try again in a bit.")
        return
    finally:
        task.cancel()
    if not data[:2] == b"%P":
        await query.edit_message_text(
            "❌ That didn't come back as a PDF. Try another edition.")
        return
    caption = f"📖 <b>{title_s}</b>"
    if creator:
        caption += f"\n✍️ {_clean(creator, 60)}"
    caption += f"\n📁 PDF · {len(data) / 1048576:.1f} MB"
    fname_out = re.sub(r"[^A-Za-z0-9_.\- ]", "_",
                       str(title or ident)).strip() or ident
    if not fname_out.lower().endswith(".pdf"):
        fname_out += ".pdf"
    bio = io.BytesIO(data)
    bio.name = fname_out
    for attempt in range(2):
        try:
            await query.message.reply_document(
                document=bio, filename=fname_out, caption=caption,
                parse_mode="HTML",
                read_timeout=120, write_timeout=300,
                connect_timeout=30, pool_timeout=30)
            break
        except TimedOut:
            bio.seek(0)
            if attempt == 1:
                await query.edit_message_text(
                    "❌ Timed out — the connection is too slow for "
                    "this file right now. Try again when your data "
                    "is faster, or use the direct link:\n" + url)
                return
            continue
        except Exception as e:
            await query.edit_message_text(f"❌ Couldn't send it: {e}")
            return
    await query.edit_message_text(
        f"✅ Sent <b>{title_s}</b> — check the PDF above.",
        parse_mode="HTML")


async def story_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    chat_id = update.effective_chat.id
    try:
        if data == "story:menu":
            await query.edit_message_text(
                _menu_text(), parse_mode="HTML",
                reply_markup=_menu_keyboard())
        elif data == "story:ask":
            _AWAITING.add((chat_id, query.from_user.id))
            await query.edit_message_text(
                "🔍 <b>Search the library</b>\n\n"
                "Send me a book title or an author name — in Bangla "
                "or English.\n\n"
                "Examples:\n"
                "<code>Gora</code> · <code>গোরা</code> · "
                "<code>Devdas</code> · <code>Tagore</code>\n\n"
                "Or just type: <code>/story Gora</code>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("« Back",
                                         callback_data="story:menu")]]))
        elif data.startswith("story:authors:"):
            page = int(data.split(":")[2])
            kb, page, total_pages = _authors_keyboard(page)
            await query.edit_message_text(
                _authors_text(page, total_pages),
                parse_mode="HTML", reply_markup=kb)
        elif data == "story:authors":
            kb, page, total_pages = _authors_keyboard(0)
            await query.edit_message_text(
                _authors_text(page, total_pages),
                parse_mode="HTML", reply_markup=kb)
        elif data == "story:rand":
            try:
                import random
                # Random page of fiction-only results, then a
                # random book from that page.
                page = random.randrange(0, 40)
                docs, _ = await asyncio.to_thread(
                    _search_fiction, _top_query(), page)
                if not docs:
                    # That page was empty — fall back to page 0.
                    docs, _ = await asyncio.to_thread(
                        _search_fiction, _top_query(), 0)
                if not docs:
                    raise RuntimeError("empty")
                d = random.choice(docs)
                key = _next_key()
                _PICKS[key] = (d.get("identifier"), d.get("title"),
                               d.get("creator"))
                await query.edit_message_text(
                    "🎲 <b>Random pick</b>\n\n"
                    f"<b>{_clean(d.get('title'), 70)}</b>\n"
                    f"{_clean(d.get('creator'), 60)}"
                    + (f" · {d.get('year')}" if d.get("year") else ""),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "📥 Get the PDF",
                            callback_data=f"story:dl:{key}")],
                        [InlineKeyboardButton(
                            "🎲 Another one",
                            callback_data="story:rand"),
                         InlineKeyboardButton(
                            "« Menu", callback_data="story:menu")]]))
            except Exception:
                await query.edit_message_text(
                    "❌ The library didn't answer. Try again.")
        elif data.startswith("story:top:"):
            page = int(data.split(":")[2])
            await _show_results(_top_query(), chat_id,
                                query.message, page,
                                "Most read stories & novels", "story:top",
                                edit=True)
        elif data.startswith("story:author:"):
            parts = data.split(":")
            slug, page = parts[2], int(parts[3])
            term = next((t for s, _, t in AUTHORS if s == slug), None)
            label = next((l for s, l, _ in AUTHORS if s == slug),
                         slug)
            if not term:
                await query.edit_message_text("❌ Unknown author.")
                return
            await _show_results(_author_query(term), chat_id,
                                query.message, page,
                                f"{label} — most read",
                                f"story:author:{slug}", edit=True)
        elif data.startswith("story:search:"):
            page = int(data.split(":")[2])
            sess = _SESSIONS.get(chat_id)
            if not sess:
                await query.edit_message_text(
                    "❌ That search expired — run /story again.")
                return
            _, q, _ = sess
            heading = "Search results"
            await _show_results(q, chat_id, query.message, page,
                                heading, "story:search", edit=True)
        elif data.startswith("story:dl:"):
            key = data.split(":", 2)[2]
            await _send_pdf(update, context, query, key)
        elif data == "story:close":
            await query.edit_message_text("📖 Closed. /story to open "
                                          "the library again.")
    except Exception as e:
        # A stale message (deleted/edited elsewhere) must not crash
        # the whole callback.
        try:
            await query.edit_message_text(f"❌ {e}")
        except Exception:
            pass


async def _collect_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Plain text right after /story's 'Search a book' prompt is
    treated as a search query (group 0, session filter). Consumed
    so it never reaches AI direct chat or the downloaders."""
    from telegram.ext import ApplicationHandlerStop
    msg = update.message
    if not msg or not msg.text:
        return
    key = (msg.chat.id, msg.from_user.id)
    if key not in _AWAITING:
        return
    _AWAITING.discard(key)
    await _show_results(
        _book_query(msg.text),
        msg.chat.id, msg, 0,
        f"Search: {msg.text}", "story:search")
    raise ApplicationHandlerStop


class _StorySearchFilter(filters.MessageFilter):
    """Matches only plain text from a user who just tapped
    'Search a book' in /story."""

    def filter(self, message):
        if not message or not message.text:
            return False
        if message.text.startswith("/"):
            return False
        user = message.from_user
        if not user:
            return False
        return (message.chat.id, user.id) in _AWAITING


def register(app):
    app.add_handler(CommandHandler("story", story_cmd))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _StorySearchFilter(),
        _collect_search), group=0)
    app.add_handler(CallbackQueryHandler(
        story_callback, pattern=r"^story:"))
