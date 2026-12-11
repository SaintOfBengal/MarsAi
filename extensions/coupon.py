"""Coupon category: /coupon — real discount codes and deals.

Source: Coupossum (https://coupossum.com/mcp) — a free, keyless
MCP server with real coupon/deal data from affiliate feeds
(Feedico). No API key, no signup, no Groq/AI.

How it works (matches the friend's bot):
- /coupon <store> searches stores -> shows a picker
  ("Stores matching <query>", each button "Name · N offers")
  with a red Close button.
- Tap a store -> its real current offers: promo codes in a
  touch-copy block (tap to copy), plus no-code deals with links.
- "« Back" returns to the store list; "Close" deletes the message.
- If no store matches, it tries a keyword search for codes/deals.
- If nothing real is found, it says so honestly — it NEVER
  invents codes. (The old Groq/AI version did, and its codes
  were often outdated or made up.)

Honest limits:
- Coupossum covers thousands of stores, but not every store.
  Daraz Bangladesh and Amazon have no codes in its feed, so
  /coupon daraz will honestly say no real codes were found and
  point at the store's official offers page. Only trying a code
  at checkout can prove it still works.
- Offers come from affiliate feeds, so links may be affiliate
  links (no extra cost to the shopper).
- The MCP calls are plain HTTPS POSTs (JSON-RPC). Each lookup
  opens a fresh session: initialize -> tools/call.
"""
import asyncio
import html
import json
import secrets

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

MCP_URL = "https://coupossum.com/mcp"
_MCP_HDRS = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
_MCP_TIMEOUT = 30

# Coloured buttons (Bot API 9.4 `style`) — python-telegram-bot
# added `style` in 22.7; older versions raise TypeError, so detect
# it once and degrade to plain buttons instead of crashing.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _btn(text, style=None, url=None, callback_data=None):
    kw = {}
    if url is not None:
        kw["url"] = url
    if callback_data is not None:
        kw["callback_data"] = callback_data
    if style and _BTN_STYLE:
        kw["style"] = style
    return InlineKeyboardButton(text, **kw)


MAX_SEARCHES = 30
MAX_STORES = 8
MAX_OFFERS = 6

# search_id -> {"query": str, "stores": [store dict, ...]}
_SEARCHES: dict = {}


def _new_search_id() -> str:
    while True:
        sid = secrets.token_hex(3)
        if sid not in _SEARCHES:
            return sid


def _store_search(query: str, stores: list) -> str:
    if len(_SEARCHES) >= MAX_SEARCHES:
        _SEARCHES.pop(next(iter(_SEARCHES)))
    sid = _new_search_id()
    _SEARCHES[sid] = {"query": query, "stores": stores}
    return sid


# ---- Minimal MCP Streamable-HTTP client (no extra dependency) ----

def _parse_rpc_response(resp):
    """Return the JSON-RPC result dict from a plain-JSON or SSE reply."""
    ctype = resp.headers.get("content-type", "")
    text = resp.text
    if "text/event-stream" in ctype:
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                if "result" in obj:
                    return obj["result"]
        raise RuntimeError("No JSON-RPC result in MCP reply.")
    obj = resp.json()
    if "error" in obj:
        raise RuntimeError(f"MCP error: {obj['error']}")
    return obj.get("result", obj)


def _mcp_tool(tool_name: str, arguments: dict) -> str:
    """Call one Coupossum MCP tool; return its text result.

    A fresh session per call (initialize -> tools/call), so no
    session state is kept between lookups.
    """
    s = requests.Session()
    r = s.post(MCP_URL, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "mars-ai", "version": "1.0"}}},
        headers=_MCP_HDRS, timeout=_MCP_TIMEOUT)
    r.raise_for_status()
    sid = r.headers.get("mcp-session-id")
    h = dict(_MCP_HDRS)
    if sid:
        h["mcp-session-id"] = sid
    _parse_rpc_response(r)
    try:
        s.post(MCP_URL, json={"jsonrpc": "2.0",
                              "method": "notifications/initialized"},
               headers=h, timeout=_MCP_TIMEOUT)
    except Exception:
        pass
    r2 = s.post(MCP_URL, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments}},
        headers=h, timeout=_MCP_TIMEOUT)
    r2.raise_for_status()
    result = _parse_rpc_response(r2)
    content = result.get("content", [])
    texts = [c.get("text", "") for c in content if c.get("type") == "text"]
    return "\n".join(texts)


def _parse_tool_json(text: str):
    """Coupossum returns a JSON array/object as text, or a plain
    'No matching ...' message. The JSON is followed by a short
    disclosure line, so parse just the leading JSON value and
    ignore the trailing text. Return (data, message)."""
    text = (text or "").strip()
    if not text:
        return None, ""
    try:
        data, _idx = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return None, text
    return data, ""


# ---- Rendering ----

def _store_list_text(query: str) -> str:
    return (
        "🏷️ <b>Coupon Finder</b>\n\n"
        f"Stores matching <b>{html.escape(query)}</b>:\n"
        "Pick a store to view its coupons."
    )


def _store_list_keyboard(sid: str, stores: list):
    rows = []
    for i, st in enumerate(stores[:MAX_STORES]):
        name = st.get("store", "?")
        count = st.get("current_offers")
        label = f"🏪 {name}"
        if isinstance(count, int):
            label += f" · {count} offer{'s' if count != 1 else ''}"
        rows.append([_btn(label, style="success",
                          callback_data=f"coupon:store:{sid}:{i}")])
    rows.append([_btn("🗑️ Close", style="danger",
                      callback_data="coupon:close")])
    return InlineKeyboardMarkup(rows)


def _offer_line(offer: dict) -> str:
    title = html.escape(str(offer.get("title") or "Offer"))
    discount = offer.get("discount")
    code = offer.get("code")
    ends = offer.get("ends")
    line = f"• <b>{title}</b>"
    if discount:
        line += f" — {html.escape(str(discount))}"
    if code:
        # Touch-copy code block.
        line += f"\n<pre>{html.escape(str(code))}</pre>"
    else:
        line += "\n<i>No code needed</i>"
    if ends:
        line += f"\n<i>{html.escape(str(ends))}</i>"
    return line


def _offers_text(store_name: str, offers: list, total: int | None) -> str:
    text = f"🏷️ <b>{html.escape(store_name)}</b>"
    if total is not None:
        text += f" — {total} offer{'s' if total != 1 else ''}"
    text += "\n\n"
    shown = offers[:MAX_OFFERS]
    text += "\n\n".join(_offer_line(o) for o in shown)
    if total is not None and total > len(shown):
        text += f"\n\n<i>Showing {len(shown)} of {total} offers.</i>"
    text += ("\n\n⚠️ Real offers from the store's affiliate feed — "
             "try a code at checkout, I can't guarantee it still works.")
    return text


def _offers_keyboard(sid: str, store_page: str | None):
    rows = []
    if store_page:
        rows.append([_btn("🔗 View all on Coupossum", url=store_page)])
    rows.append([
        _btn("« Back", style="success", callback_data=f"coupon:back:{sid}"),
        _btn("🗑️ Close", style="danger", callback_data="coupon:close"),
    ])
    return InlineKeyboardMarkup(rows)


def _no_results_text(query: str) -> str:
    return (
        "🏷️ <b>Coupon Finder</b>\n\n"
        f"No real coupon codes or deals found for "
        f"<b>{html.escape(query)}</b> right now.\n\n"
        "Try a different store name (e.g. /coupon nike), or check "
        "the store's official offers page — some stores (like "
        "Daraz Bangladesh) don't list public promo codes."
    )


async def _send_html(update, text, reply_markup=None):
    try:
        await update.message.reply_text(
            text, parse_mode="HTML", reply_markup=reply_markup)
    except BadRequest:
        await update.message.reply_text(text, reply_markup=reply_markup)


async def _edit_html(q, text, reply_markup=None):
    try:
        await q.edit_message_text(
            text, parse_mode="HTML", reply_markup=reply_markup)
    except BadRequest:
        try:
            await q.edit_message_text(text, reply_markup=reply_markup)
        except Exception:
            pass


# ---- Handlers ----

async def coupon_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /coupon <store>\nExample: /coupon nike\n\n"
            "I'll search real coupon/deal feeds for that store. "
            "Pick a store from the list to see its codes."
        )
        return
    query = " ".join(context.args).strip()
    status = await update.message.reply_text(
        f"🏷️ Searching real deals for {query}...")
    try:
        text = await asyncio.to_thread(
            _mcp_tool, "search_stores", {"query": query, "limit": MAX_STORES})
        stores, _msg = _parse_tool_json(text)
        if isinstance(stores, list) and stores:
            sid = _store_search(query, stores)
            await status.delete()
            await _send_html(
                update, _store_list_text(query),
                reply_markup=_store_list_keyboard(sid, stores))
            return
        # No store matched: try a keyword search for codes/deals.
        text2 = await asyncio.to_thread(
            _mcp_tool, "search_coupons", {"query": query})
        offers, _msg2 = _parse_tool_json(text2)
        await status.delete()
        if isinstance(offers, list) and offers:
            await _send_html(
                update, _offers_text(query, offers, len(offers)),
                reply_markup=InlineKeyboardMarkup([[
                    _btn("🗑️ Close", style="danger",
                         callback_data="coupon:close")]]))
        else:
            await _send_html(update, _no_results_text(query))
    except Exception as e:
        try:
            await status.edit_text(
                f"❌ Coupon search failed: {e}\n\n"
                "The coupon feed may be down — try again in a bit.")
        except Exception:
            pass


async def coupon_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    try:
        await q.answer()
    except Exception:
        pass

    if data == "coupon:close":
        try:
            await q.delete_message()
        except Exception:
            try:
                await q.edit_message_text("Closed.")
            except Exception:
                pass
        return

    parts = data.split(":")
    if len(parts) < 3:
        return
    sid = parts[2]
    search = _SEARCHES.get(sid)

    if data.startswith("coupon:back:"):
        if not search:
            try:
                await q.answer("This search expired — run /coupon again.")
            except Exception:
                pass
            return
        await _edit_html(
            q, _store_list_text(search["query"]),
            reply_markup=_store_list_keyboard(sid, search["stores"]))
        return

    if data.startswith("coupon:store:"):
        if not search:
            try:
                await q.answer("This search expired — run /coupon again.")
            except Exception:
                pass
            return
        try:
            idx = int(parts[3])
            store = search["stores"][idx]
        except (ValueError, IndexError):
            return
        store_name = store.get("store") or store.get("domain") or "Store"
        store_arg = store.get("store") or store.get("domain") or store_name
        try:
            await q.answer(f"Loading {store_name} offers...")
        except Exception:
            pass
        try:
            text = await asyncio.to_thread(
                _mcp_tool, "get_store_offers", {"store": store_arg})
            offers, _msg = _parse_tool_json(text)
        except Exception as e:
            await _edit_html(
                q, f"❌ Couldn't load {html.escape(store_name)} offers: {e}",
                reply_markup=_store_list_keyboard(sid, search["stores"]))
            return
        if isinstance(offers, list) and offers:
            total = store.get("current_offers")
            await _edit_html(
                q, _offers_text(store_name, offers, total),
                reply_markup=_offers_keyboard(
                    sid, store.get("store_page")))
        else:
            await _edit_html(
                q, _no_results_text(store_name),
                reply_markup=_store_list_keyboard(sid, search["stores"]))


def register(app):
    app.add_handler(CommandHandler("coupon", coupon_cmd))
    app.add_handler(CallbackQueryHandler(
        coupon_callback, pattern="^coupon:"))
