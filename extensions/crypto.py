"""Crypto category: /price, /mkt, /p2p, /swap — live Binance data.

All endpoints are public, no API key needed:
- Spot prices / tickers: Binance's public market-data endpoint
  data-api.binance.vision (same data as api.binance.com).
  api.binance.com itself returns 451 "restricted location" from
  some networks (seen from the test VM), so the bot uses the
  vision endpoint, which answers everywhere.
- Futures tickers: fapi.binance.com. If it is blocked from the
  bot's network, /mkt Futures says so honestly instead of
  showing stale data. (There is no data-fapi.binance.vision.)
- P2P ads: the same public endpoint the Binance website uses
  (p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search).
  Verified live from the VM with real BDT ads (bKash, ~130.50
  BDT per USDT).

Commands:
- /price <symbol>   — live price + 24h/7h change, high/low, volume.
  Example: /price btc  (any symbol traded against USDT)
- /mkt              — top gainers / losers, Crypto / Spot / Futures.
- /p2p [fiat]       — Binance P2P USDT ads for a fiat currency.
  Example: /p2p BDT  (/p2p alone shows a currency picker)
- /swap <amt> <from> <to> — convert at live prices.
  Example: /swap 10 TON USDT  (direct, inverse, or via USDT)

The friend's bot shows /price as a "visual price card" (image).
Ours now renders the same: a Pillow price card with the coin icon,
big price, 7-day sparkline, 7D high/low, a 3x2 stats grid, and a
text caption + Binance Insight / Refresh buttons. If Pillow is
missing, it falls back to the text card only.
"""
import asyncio
import io
import re
from datetime import datetime, timezone
from pathlib import Path

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

VISION = "https://data-api.binance.vision"
FAPI = "https://fapi.binance.com"
P2P_URL = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"

COIN_NAMES = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "BNB": "BNB", "SOL": "Solana",
    "XRP": "XRP", "DOGE": "Dogecoin", "ADA": "Cardano", "TRX": "TRON",
    "LINK": "Chainlink", "TON": "Toncoin", "AVAX": "Avalanche",
    "DOT": "Polkadot", "LTC": "Litecoin", "BCH": "Bitcoin Cash",
    "NEAR": "NEAR Protocol", "UNI": "Uniswap", "ATOM": "Cosmos",
    "ETC": "Ethereum Classic", "XLM": "Stellar", "HBAR": "Hedera",
    "PEPE": "Pepe", "SHIB": "Shiba Inu", "USDT": "Tether",
    "USDC": "USD Coin", "DAI": "Dai", "FDUSD": "First Digital USD",
    "SUI": "Sui", "APT": "Aptos", "ARB": "Arbitrum", "OP": "Optimism",
}

FIAT_SYMBOLS = {
    "BDT": "৳", "USD": "$", "EUR": "€", "GBP": "£", "INR": "₹",
    "PKR": "₨", "TRY": "₺", "JPY": "¥", "CNY": "¥", "RUB": "₽",
    "NGN": "₦", "KES": "KSh", "THB": "฿", "VND": "₫", "PHP": "₱",
    "MYR": "RM", "IDR": "Rp", "EGP": "E£",
}

POPULAR_FIATS = ["BDT", "USD", "INR", "EUR", "GBP", "AED", "PKR", "TRY"]
P2P_PAGE_SIZE = 5


def _get_json(url, params=None, payload=None, timeout=25):
    """GET (or POST when payload is given) returning parsed JSON.
    Raises RuntimeError with a short friendly message on failure."""
    import requests
    try:
        if payload is not None:
            r = requests.post(url, json=payload, timeout=timeout)
        else:
            r = requests.get(url, params=params, timeout=timeout)
    except Exception as e:
        raise RuntimeError(
            "Binance didn't answer — check the connection and try again."
        ) from e
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(
            "Binance returned an unreadable response. Try again."
        ) from None
    if isinstance(data, dict):
        # Success shapes: a ticker dict (no "code"), or P2P
        # (code "000000"). Error shapes carry code + msg/message —
        # including the 451 geo-block, which oddly uses code 0.
        code = data.get("code")
        msg = (data.get("msg") or data.get("message") or "").strip()
        if (code not in (None, 0, "0", "000000")
                or "restricted location" in msg.lower()):
            if "restricted location" in msg.lower():
                raise RuntimeError(
                    "Binance is blocked from this network (restricted "
                    "location). Try again later or on another connection."
                )
            if "Invalid symbol" in msg:
                raise RuntimeError("invalid-symbol")
            raise RuntimeError(
                f"Binance error: {msg[:120] or 'unknown error'}")
    return data


def _fmt_price(x: float) -> str:
    if x >= 1000:
        return f"{x:,.2f}"
    if x >= 1:
        return f"{x:,.2f}"
    if x >= 0.01:
        return f"{x:,.4f}"
    return f"{x:,.6f}"


def _fmt_num(x: float) -> str:
    if x >= 1_000_000:
        return f"{x:,.0f}"
    return f"{x:,.2f}"


def _arrow(pct: float) -> str:
    return "🟢" if pct >= 0 else "🔴"


def _spot_symbol(sym: str) -> str:
    sym = sym.upper().strip()
    if sym.endswith("USDT"):
        return sym
    return sym + "USDT"


# ---------------------------------------------------------------- /price

# CoinGecko ids for the common coins (market cap + rank). Symbols
# not in this map skip CoinGecko — the card still shows everything
# from Binance, just without market cap / rank.
_COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "BNB": "binancecoin",
    "SOL": "solana", "XRP": "ripple", "DOGE": "dogecoin",
    "ADA": "cardano", "TRX": "tron", "LINK": "chainlink",
    "TON": "the-open-network", "AVAX": "avalanche-2",
    "DOT": "polkadot", "LTC": "litecoin", "BCH": "bitcoin-cash",
    "NEAR": "near", "UNI": "uniswap", "ATOM": "cosmos",
    "ETC": "ethereum-classic", "XLM": "stellar",
    "HBAR": "hedera-hashgraph", "PEPE": "pepe", "SHIB": "shiba-inu",
    "USDT": "tether", "USDC": "usd-coin", "DAI": "dai",
    "FDUSD": "first-digital-usd", "SUI": "sui", "APT": "aptos",
    "ARB": "arbitrum", "OP": "optimism",
}

# Brand colours for the coin icon circle.
_COIN_COLOURS = {
    "BTC": (247, 147, 26), "ETH": (98, 126, 234), "BNB": (240, 185, 11),
    "SOL": (153, 69, 255), "XRP": (70, 90, 110), "DOGE": (194, 166, 51),
    "ADA": (0, 51, 173), "TRX": (255, 0, 61), "LINK": (44, 98, 220),
    "TON": (0, 136, 204), "AVAX": (232, 65, 66), "DOT": (230, 0, 122),
    "LTC": (165, 180, 190), "BCH": (140, 206, 0), "NEAR": (0, 236, 151),
    "UNI": (255, 0, 122), "ATOM": (46, 68, 116), "ETC": (58, 122, 63),
    "XLM": (20, 20, 20), "HBAR": (0, 0, 0), "PEPE": (61, 133, 54),
    "SHIB": (255, 165, 0), "USDT": (38, 161, 123), "USDC": (39, 117, 202),
    "DAI": (247, 180, 46), "SUI": (77, 162, 255), "APT": (0, 0, 0),
    "ARB": (40, 160, 240), "OP": (255, 4, 32),
}


def _price_data(symbol: str):
    """Binance 24hr ticker + 7 daily klines + (best-effort) CoinGecko
    market cap / rank. Returns (ticker, closes, high7, low7, mcap, rank).
    CoinGecko is best-effort: if it fails or rate-limits, mcap/rank
    are None and the card still shows everything from Binance."""
    pair = _spot_symbol(symbol)
    try:
        t = _get_json(f"{VISION}/api/v3/ticker/24hr", {"symbol": pair})
    except RuntimeError as e:
        if str(e) == "invalid-symbol":
            raise RuntimeError(
                f"I don't know {pair} on Binance. "
                "Check the symbol and try again — example: /price btc"
            )
        raise
    closes, high7, low7 = [], None, None
    try:
        klines = _get_json(f"{VISION}/api/v3/klines",
                           {"symbol": pair, "interval": "1d", "limit": 8})
        closes = [float(k[4]) for k in klines]
        high7 = max(float(k[2]) for k in klines)
        low7 = min(float(k[3]) for k in klines)
    except Exception:
        pass
    mcap, rank = None, None
    cid = _COINGECKO_IDS.get(pair[:-4])
    if cid:
        try:
            data = _get_json(
                "https://api.coingecko.com/api/v3/coins/markets",
                {"vs_currency": "usd", "ids": cid})
            if isinstance(data, list) and data:
                mcap = data[0].get("market_cap")
                rank = data[0].get("market_cap_rank")
        except Exception:
            pass
    return t, closes, high7, low7, mcap, rank


def _fmt_big(x):
    """$946.75B / $1.13B / $284.80M style, like the friend's card."""
    if x is None:
        return "—"
    if x >= 1_000_000_000:
        return f"${x / 1_000_000_000:,.2f}B"
    if x >= 1_000_000:
        return f"${x / 1_000_000:,.2f}M"
    if x >= 1_000:
        return f"${x / 1_000:,.2f}K"
    return f"${x:,.2f}"


# --- Pillow card fonts (same pattern as the Time / Prayer cards) ---
_BOT_FONTS = Path(__file__).resolve().parent.parent / "fonts"
_FONT_DIRS = [
    _BOT_FONTS,
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts"),
    Path("/system/fonts"),
    Path("/data/data/com.termux/files/usr/share/fonts"),
]
_FONT_FILES = {
    True: ["DejaVuSans-Bold.ttf", "Roboto-Bold.ttf", "DroidSans-Bold.ttf",
           "DejaVuSans.ttf", "Roboto-Regular.ttf", "DroidSans.ttf"],
    False: ["DejaVuSans.ttf", "Roboto-Regular.ttf", "DroidSans.ttf",
            "DejaVuSans-Bold.ttf", "Roboto-Bold.ttf", "DroidSans-Bold.ttf"],
}


def _font(size, bold=True):
    from PIL import ImageFont
    for d in _FONT_DIRS:
        for name in _FONT_FILES[bold]:
            p = d / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _text_w(draw, text, font):
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0]


def _render_price_card(data):
    """Render the friend-style visual price card (900x560 PNG bytes).
    Returns bytes, or None if Pillow is missing. DejaVu has no ₿
    glyph, so the coin icon uses the symbol's first letter."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    t, closes, high7, low7, mcap, rank = data
    pair = t["symbol"]
    base = pair[:-4]
    name = COIN_NAMES.get(base, base)
    last = float(t["lastPrice"])
    pct24 = float(t["priceChangePercent"])
    high24 = float(t["highPrice"])
    low24 = float(t["lowPrice"])
    vol_q = float(t["quoteVolume"])
    pct7 = ((last - closes[0]) / closes[0] * 100) if closes else None
    down24, down7 = pct24 < 0, (pct7 or 0) < 0
    red, green = (239, 68, 68), (34, 197, 94)
    teal = (20, 184, 166)
    white, gray = (255, 255, 255), (148, 163, 184)

    W, H = 900, 560
    img = Image.new("RGBA", (W, H), (11, 18, 32, 255))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, W - 2, H - 2], radius=24,
                        outline=(30, 41, 59, 255), width=2)

    # --- Header: coin icon + title + live dot ---
    colour = _COIN_COLOURS.get(base, (46, 134, 222))
    d.ellipse([36, 28, 100, 92], fill=colour)
    lf = _font(36, bold=True)
    letter = base[0]
    lw = _text_w(d, letter, lf)
    d.text((68 - lw / 2, 40), letter, font=lf, fill=white)
    d.text((116, 30), f"{base} / USDT", font=_font(38, bold=True), fill=white)
    subtitle = f"{name} · Rank #{rank}" if rank else name
    d.text((116, 78), subtitle, font=_font(20, bold=False), fill=gray)
    d.ellipse([851, 39, 865, 53], fill=(34, 197, 94))  # live dot

    # --- Big price + 24h change pill ---
    price_txt = f"${_fmt_price(last)}"
    pf = _font(62, bold=True)
    d.text((36, 118), price_txt, font=pf, fill=white)
    pill_txt = f"{'▼' if down24 else '▲'} {abs(pct24):.2f}%"
    pill_f = _font(22, bold=True)
    pw = _text_w(d, pill_txt, pill_f)
    px = 36 + _text_w(d, price_txt, pf) + 20
    d.rounded_rectangle([px, 138, px + pw + 28, 178], radius=20,
                        fill=red if down24 else green)
    d.text((px + 14, 145), pill_txt, font=pill_f, fill=white)

    # --- 7-day sparkline (left) + 7D high/low (right) ---
    if len(closes) >= 2:
        x0, x1, y0, y1 = 36, 630, 218, 352
        lo, hi = min(closes), max(closes)
        span = (hi - lo) or 1
        pts = [(x0 + i * (x1 - x0) / (len(closes) - 1),
                y1 - (c - lo) / span * (y1 - y0)) for i, c in enumerate(closes)]
        line_col = red if closes[-1] < closes[0] else green
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        od.polygon(pts + [(x1, y1), (x0, y1)], fill=line_col + (38,))
        img = Image.alpha_composite(img, overlay)
        d = ImageDraw.Draw(img)
        d.line(pts, fill=line_col, width=3, joint="curve")
    if high7 is not None:
        d.text((680, 222), "7D HIGH", font=_font(17, bold=False), fill=gray)
        d.text((680, 244), f"${_fmt_price(high7)}",
               font=_font(25, bold=True), fill=white)
        d.text((680, 292), "7D LOW", font=_font(17, bold=False), fill=gray)
        d.text((680, 314), f"${_fmt_price(low7)}",
               font=_font(25, bold=True), fill=white)

    # --- Stats grid: 3 cols x 2 rows ---
    cells = [
        ("24h High", f"${_fmt_price(high24)}", teal),
        ("24h Low", f"${_fmt_price(low24)}", teal),
        ("24h Change", f"{'▼' if down24 else '▲'} {abs(pct24):.2f}%",
         red if down24 else green),
        ("7d Change",
         f"{'▼' if down7 else '▲'} {abs(pct7):.2f}%" if pct7 is not None else "—",
         red if down7 else green),
        ("Market Cap", _fmt_big(mcap), teal),
        ("24h Volume", _fmt_big(vol_q), teal),
    ]
    col_x = [36, 340, 644]
    for i, (label, value, accent) in enumerate(cells):
        cx, row = col_x[i % 3], i // 3
        ly, vy = 382 + row * 70, 404 + row * 70
        d.line([(cx, ly - 4), (cx + 240, ly - 4)], fill=accent, width=2)
        d.text((cx, ly), label, font=_font(17, bold=False), fill=gray)
        vcol = accent if "Change" in label and value != "—" else white
        d.text((cx, vy), value, font=_font(23, bold=True), fill=vcol)

    # --- Footer ---
    now = datetime.now(timezone.utc).strftime("%d %b, %Y at %I:%M %p UTC")
    d.text((36, 528), f"Updated: {now}", font=_font(15, bold=False), fill=gray)
    src = "Source: Binance - CoinGecko"
    src_f = _font(15, bold=False)
    d.text((864 - _text_w(d, src, src_f), 528), src,
           font=src_f, fill=gray)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def _price_caption(data) -> str:
    """Friend-style text under the card (also the photo caption)."""
    t, closes, high7, low7, mcap, rank = data
    pair = t["symbol"]
    base = pair[:-4]
    name = COIN_NAMES.get(base, base)
    last = float(t["lastPrice"])
    pct24 = float(t["priceChangePercent"])
    lines = [
        f"{name} ({base}/USDT)",
        f"◆ Price: ${_fmt_price(last)}",
        f"◆ 24h Change: {pct24:+.2f}%",
    ]
    if closes:
        pct7 = (last - closes[0]) / closes[0] * 100
        lines.append(f"◆ 7d Change: {pct7:+.2f}%")
    lines.append(f"◆ 24h High: ${_fmt_price(float(t['highPrice']))}")
    lines.append(f"◆ 24h Low: ${_fmt_price(float(t['lowPrice']))}")
    lines.append(f"◆ 24h Volume: {_fmt_big(float(t['quoteVolume']))}")
    if mcap:
        lines.append(f"◆ Market Cap: {_fmt_big(mcap)}")
    return "\n".join(lines)


def _price_keyboard(symbol: str):
    pair = _spot_symbol(symbol)
    base = pair[:-4]
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "📊 Binance Insight",
            url=f"https://www.binance.com/en/trade/{base}_USDT"),
        InlineKeyboardButton("🔄 Refresh",
                             callback_data=f"price:refresh:{base}"),
    ]])


async def price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /price <symbol>\nExample: /price btc\n\n"
            "Any crypto traded on Binance against USDT."
        )
        return
    symbol = context.args[0]
    status = await update.message.reply_text(
        f"💰 Checking {symbol.upper()}...")
    try:
        data = await asyncio.to_thread(_price_data, symbol)
    except Exception as e:
        await status.edit_text(f"❌ {e}")
        return
    caption = _price_caption(data)
    kb = _price_keyboard(symbol)
    png = await asyncio.to_thread(_render_price_card, data)
    if png:
        await status.delete()
        await update.message.reply_photo(
            photo=io.BytesIO(png), caption=caption, reply_markup=kb)
    else:
        # No Pillow on the phone — text card only.
        await status.edit_text(
            caption + "\n\n(Image card needs Pillow — run the bot from "
            "Termux: pkg install python-pillow)", reply_markup=kb)


async def price_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🔄 Refresh button: re-fetch and update the card in place."""
    q = update.callback_query
    await q.answer()
    parts = (q.data or "").split(":")
    if len(parts) != 3 or parts[1] != "refresh":
        return
    symbol = parts[2]
    try:
        data = await asyncio.to_thread(_price_data, symbol)
    except Exception as e:
        await q.answer(f"❌ {e}", show_alert=True)
        return
    caption = _price_caption(data)
    kb = _price_keyboard(symbol)
    png = await asyncio.to_thread(_render_price_card, data)
    if png:
        try:
            await q.edit_message_media(
                media=InputMediaPhoto(io.BytesIO(png), caption=caption),
                reply_markup=kb)
        except BadRequest:
            # Message too old to edit — send a fresh card instead.
            await q.message.reply_photo(
                photo=io.BytesIO(png), caption=caption, reply_markup=kb)
    else:
        try:
            await q.edit_message_caption(caption=caption, reply_markup=kb)
        except BadRequest:
            pass


# ---------------------------------------------------------------- /mkt

def _top_movers(side: str, market: str, limit: int = 10):
    """Top gainers or losers. side: 'gainers'|'losers'.
    market: 'spot' | 'futures' | 'crypto' (top coins by volume)."""
    if market == "futures":
        tickers = _get_json(f"{FAPI}/fapi/v1/ticker/24hr")
    else:
        tickers = _get_json(f"{VISION}/api/v3/ticker/24hr")
    if not isinstance(tickers, list):
        raise RuntimeError(
            "Binance returned an unexpected response. Try again.")
    rows = []
    for t in tickers:
        sym = t.get("symbol", "")
        if not sym.endswith("USDT"):
            continue
        base = sym[:-4]
        # Skip leveraged tokens — their % moves are not real coins.
        if base.endswith(("UP", "DOWN", "BULL", "BEAR")):
            continue
        try:
            pct = float(t["priceChangePercent"])
            price = float(t["lastPrice"])
            vol = float(t.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            continue
        rows.append((sym, base, pct, price, vol))
    if market == "crypto":
        rows.sort(key=lambda r: r[4], reverse=True)
        rows = rows[:50]  # top coins by trading volume
    rows.sort(key=lambda r: r[2], reverse=(side == "gainers"))
    return rows[:limit]


def _mkt_text(side: str, market: str) -> str:
    rows = _top_movers(side, market)
    title = "📈 Top Gainers" if side == "gainers" else "📉 Top Losers"
    market_name = {"spot": "Spot", "futures": "Futures",
                   "crypto": "Crypto (top coins)"}[market]
    lines = [f"{title} — Binance {market_name} (24h)", ""]
    for i, (sym, base, pct, price, vol) in enumerate(rows, 1):
        lines.append(f"{i}. {base} {_arrow(pct)} {pct:+.2f}%  — "
                     f"${_fmt_price(price)}")
    lines.append("")
    lines.append("Source: Binance")
    return "\n".join(lines)


def _mkt_keyboard(side: str, market: str):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔄 Refresh",
                             callback_data=f"mkt:show:{side}:{market}"),
        InlineKeyboardButton("« Markets",
                             callback_data=f"mkt:side:{side}"),
    ]])


async def mkt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📈 Top Gainers",
                              callback_data="mkt:side:gainers")],
        [InlineKeyboardButton("📉 Top Losers",
                              callback_data="mkt:side:losers")],
    ])
    await update.message.reply_text(
        "📊 Binance markets — gainers or losers?", reply_markup=kb)


async def mkt_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    try:
        await q.answer()
    except Exception:
        pass
    if len(parts) >= 3 and parts[1] == "side":
        side = parts[2]
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🪙 Crypto",
                                  callback_data=f"mkt:show:{side}:crypto"),
             InlineKeyboardButton("📊 Spot",
                                  callback_data=f"mkt:show:{side}:spot")],
            [InlineKeyboardButton("📈 Futures",
                                  callback_data=f"mkt:show:{side}:futures")],
        ])
        try:
            await q.edit_message_text(
                "Which market?", reply_markup=kb)
        except BadRequest:
            pass
        return
    if len(parts) >= 4 and parts[1] == "show":
        side, market = parts[2], parts[3]
        try:
            text = await asyncio.to_thread(_mkt_text, side, market)
        except Exception as e:
            text = f"❌ {e}"
        try:
            await q.edit_message_text(
                text, reply_markup=_mkt_keyboard(side, market))
        except BadRequest:
            try:
                await q.edit_message_text(text)
            except Exception:
                pass


# ---------------------------------------------------------------- /p2p

def _p2p_fetch(fiat: str, trade_type: str, page: int):
    payload = {
        "asset": "USDT", "fiat": fiat, "tradeType": trade_type,
        "page": page, "rows": P2P_PAGE_SIZE,
        "payTypes": [], "publisherType": None,
    }
    data = _get_json(P2P_URL, payload=payload)
    ads = data.get("data") or []
    total = data.get("total") or 0
    return ads, total


def _p2p_keyboard(fiat: str, trade_type: str, page: int, total_pages: int):
    rows = [[
        InlineKeyboardButton(
            f"{'✅ BUY' if trade_type == 'BUY' else 'BUY'}",
            callback_data=f"p2p:show:{fiat}:BUY:1"),
        InlineKeyboardButton(
            f"{'✅ SELL' if trade_type == 'SELL' else 'SELL'}",
            callback_data=f"p2p:show:{fiat}:SELL:1"),
    ]]
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"p2p:show:{fiat}:{trade_type}:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"p2p:show:{fiat}:{trade_type}:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


async def p2p_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        rows = []
        for i in range(0, len(POPULAR_FIATS), 4):
            rows.append([InlineKeyboardButton(
                f, callback_data=f"p2p:pick:{f}")
                for f in POPULAR_FIATS[i:i + 4]])
        await update.message.reply_text(
            "🏦 Binance P2P — pick a fiat currency, or type "
            "/p2p <code> (example: /p2p BDT).",
            reply_markup=InlineKeyboardMarkup(rows))
        return
    fiat = context.args[0].upper().strip()
    if not re.fullmatch(r"[A-Z]{3}", fiat):
        await update.message.reply_text(
            "❌ Use a 3-letter currency code, like /p2p BDT or /p2p USD."
        )
        return
    await _p2p_show(update.message, fiat, "BUY", 1)


async def _p2p_show(message, fiat: str, trade_type: str, page: int):
    status = await message.reply_text(
        f"🏦 Loading USDT/{fiat} P2P ads...")
    try:
        ads, total = await asyncio.to_thread(
            _p2p_fetch, fiat, trade_type, page)
        total_pages = max(1, -(-total // P2P_PAGE_SIZE))
        text = _p2p_text_from_ads(fiat, trade_type, page, ads, total)
        await status.edit_text(
            text, reply_markup=_p2p_keyboard(
                fiat, trade_type, page, total_pages))
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def _p2p_text_from_ads(fiat, trade_type, page, ads, total) -> str:
    sym = FIAT_SYMBOLS.get(fiat, fiat + " ")
    direction = "BUY" if trade_type == "BUY" else "SELL"
    verb = "buy" if trade_type == "BUY" else "sell"
    lines = [f"🏦 Binance P2P — USDT/{fiat} ({direction})",
             f"Top {verb} offers • {total} ads total", ""]
    if not ads:
        lines.append("No ads on this page — try another page.")
        return "\n".join(lines)
    for i, a in enumerate(ads, 1):
        adv = a.get("adv") or {}
        merchant = a.get("advertiser") or {}
        name = merchant.get("nickName") or "Merchant"
        price = float(adv.get("price") or 0)
        avail = float(adv.get("surplusAmount") or 0)
        min_amt = adv.get("minSingleTransAmount") or "?"
        max_amt = adv.get("maxSingleTransAmount") or "?"
        pays = [p.get("identifier") for p in
                (adv.get("tradeMethods") or []) if p.get("identifier")]
        rate = merchant.get("monthFinishRate")
        rate_txt = (f" • ✅ {float(rate) * 100:.1f}%"
                    if rate is not None else "")
        lines.append(f"{i}. {name} — {sym}{_fmt_price(price)} / USDT")
        lines.append(f"   Avail: {_fmt_num(avail)} USDT  •  "
                     f"Limit: {sym}{min_amt} – {sym}{max_amt}")
        lines.append(f"   Pay: {', '.join(pays[:3]) or '—'}{rate_txt}")
    lines.append("")
    lines.append("Source: Binance P2P")
    return "\n".join(lines)


async def p2p_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    try:
        await q.answer()
    except Exception:
        pass
    if len(parts) >= 3 and parts[1] == "pick":
        fiat = parts[2]
        try:
            await q.edit_message_text(f"🏦 Loading USDT/{fiat} P2P ads...")
        except BadRequest:
            pass
        try:
            ads, total = await asyncio.to_thread(_p2p_fetch, fiat, "BUY", 1)
            total_pages = max(1, -(-total // P2P_PAGE_SIZE))
            text = _p2p_text_from_ads(fiat, "BUY", 1, ads, total)
            await q.edit_message_text(
                text, reply_markup=_p2p_keyboard(
                    fiat, "BUY", 1, total_pages))
        except Exception as e:
            try:
                await q.edit_message_text(f"❌ {e}")
            except Exception:
                pass
        return
    if len(parts) >= 5 and parts[1] == "show":
        fiat, trade_type, page = parts[2], parts[3], int(parts[4])
        try:
            ads, total = await asyncio.to_thread(
                _p2p_fetch, fiat, trade_type, page)
            total_pages = max(1, -(-total // P2P_PAGE_SIZE))
            text = _p2p_text_from_ads(fiat, trade_type, page, ads, total)
            await q.edit_message_text(
                text, reply_markup=_p2p_keyboard(
                    fiat, trade_type, page, total_pages))
        except Exception as e:
            try:
                await q.edit_message_text(f"❌ {e}")
            except Exception:
                pass


# ---------------------------------------------------------------- /swap

def _spot_price(pair: str) -> float:
    data = _get_json(f"{VISION}/api/v3/ticker/price", {"symbol": pair})
    return float(data["price"])


def _swap_calc(amount: float, frm: str, to: str):
    """Returns (result, rate_text). Raises RuntimeError on bad route."""
    frm, to = frm.upper(), to.upper()
    if frm == to:
        raise RuntimeError(f"{frm} to {to}? That's the same coin 🙂")
    if to == "USDT":
        price = _spot_price(frm + "USDT")
        return amount * price, f"1 {frm} = ${_fmt_price(price)}"
    if frm == "USDT":
        price = _spot_price(to + "USDT")
        return amount / price, f"1 {to} = ${_fmt_price(price)}"
    # Direct pair, e.g. ETHBTC.
    try:
        price = _spot_price(frm + to)
        return amount * price, f"1 {frm} = {_fmt_price(price)} {to} (direct)"
    except RuntimeError:
        pass
    try:
        price = _spot_price(to + frm)
        return amount / price, f"1 {to} = {_fmt_price(price)} {frm} (direct)"
    except RuntimeError:
        pass
    # Intermediate via USDT.
    try:
        p_from = _spot_price(frm + "USDT")
        p_to = _spot_price(to + "USDT")
        return (amount * p_from / p_to,
                f"1 {frm} = ${_fmt_price(p_from)}  •  "
                f"1 {to} = ${_fmt_price(p_to)} (via USDT)")
    except RuntimeError:
        raise RuntimeError(
            f"No live route for {frm} → {to} on Binance. "
            "Check both symbols and try again."
        )


async def swap_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) != 3:
        await update.message.reply_text(
            "Usage: /swap <amount> <from> <to>\n"
            "Example: /swap 10 TON USDT\n\n"
            "Converts at live Binance prices — direct, inverse, "
            "or via USDT when there is no direct pair."
        )
        return
    try:
        amount = float(context.args[0])
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ The amount must be a number above 0. "
            "Example: /swap 10 TON USDT"
        )
        return
    frm, to = context.args[1].upper(), context.args[2].upper()
    status = await update.message.reply_text(
        f"🔄 Converting {amount:g} {frm} → {to}...")
    try:
        result, rate_text = await asyncio.to_thread(
            _swap_calc, amount, frm, to)
        await status.edit_text(
            f"🔄 {amount:g} {frm} ≈ {_fmt_price(result)} {to}\n"
            f"{rate_text}\n\nSource: Binance")
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("price", price_cmd))
    app.add_handler(CommandHandler("mkt", mkt_cmd))
    app.add_handler(CommandHandler("p2p", p2p_cmd))
    app.add_handler(CommandHandler("swap", swap_cmd))
    app.add_handler(CallbackQueryHandler(price_callback, pattern="^price:"))
    app.add_handler(CallbackQueryHandler(mkt_callback, pattern="^mkt:"))
    app.add_handler(CallbackQueryHandler(p2p_callback, pattern="^p2p:"))
