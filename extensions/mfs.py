"""MFS — bKash / Nagad / Rocket cash-out fee calculator.

The one no general bot has: every Bangladeshi checks these fees
daily, and the rates are confusing (agent vs Priyo vs ATM vs USSD).

Commands:
- /bkash <amount>   — all bKash cash-out routes for that amount
- /nagad <amount>   — all Nagad cash-out routes for that amount
- /rocket <amount>  — all Rocket cash-out routes for that amount
- /mfs <amount>     — every route, cheapest first
- /cashout <amount> — same as /mfs
  Example: /mfs 5000   /bkash 10000   /nagad 2500
  Amounts accept commas and a k suffix: /bkash 5k = 5000.
  No amount shows the full rate card.

No API, no key — just a fee table. Rates are VAT-inclusive, per
1,000 Taka, as published in late 2026 (checked 2026-12-09):
- bKash (bkash.com cash-out page; re-checked Nov 2026):
  any agent 18.50, Priyo Agent 13.95 (2 agents, first 50,000/month),
  ATM (BRAC Bank / City Bank / Q-Cash) 14.90. Send money free.
- Nagad (Nagad cash-out page; re-checked Nov 2026):
  app (regular) 12.99, USSD *167# 15.00, Islamic app 15.00.
  Send money: app first 2/month free, then 5 flat; USSD 5 each.
- Rocket (DBBL Rocket FAQ, read Oct 2026):
  agent 18.00, DBBL ATM / FastTrack 9.00, DBBL branch 9.00
  (min 10). Send money free.
  NOTE: DBBL's older Citizen's Charter (Mar 2025) prints 16.70
  for the agent rate — the newer FAQ says 18.00, so 18.00 is used.
  If DBBL ever reverts it, change AGENT below to 16.70.
Per-transaction cash-out limit is 30,000 on all three (flagged
in the reply when the amount is above it). Rates change — the
reply always says to confirm in the app before a big cash-out.
"""

import re

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

# (label, charge per 1,000 Taka)
WALLETS = {
    "bkash": {
        "name": "bKash",
        "ussd": "*247#",
        "methods": [
            ("Priyo Agent", 13.95, "2 agents, first ৳50,000/month"),
            ("ATM", 14.90, "BRAC Bank / City Bank / Q-Cash"),
            ("Any agent", 18.50, "standard rate"),
        ],
        "send_money": "Send money: free",
    },
    "nagad": {
        "name": "Nagad",
        "ussd": "*167#",
        "methods": [
            ("App", 12.99, "regular account"),
            ("USSD *167#", 15.00, "also Islamic app"),
        ],
        "send_money": "Send money: app first 2/month free, then ৳5 · USSD ৳5",
    },
    "rocket": {
        "name": "Rocket",
        "ussd": "*322#",
        "methods": [
            ("DBBL ATM", 9.00, "ATM / FastTrack — cheapest"),
            ("DBBL branch", 9.00, "min fee ৳10"),
            ("Agent", 18.00, "general account"),
        ],
        "send_money": "Send money: free",
    },
}

VERSION = "1.0"


def _fmt(n: float) -> str:
    """Taka with thousands separators, no trailing .00."""
    s = f"{n:,.2f}"
    return s[:-3] if s.endswith(".00") else s


def _parse_amount(text: str):
    """'5k' -> 5000, '10,000' -> 10000, '৳5000' -> 5000, else None."""
    if not text:
        return None
    t = text.strip().lower().replace(",", "").replace("৳", "").replace("tk", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*k", t)
    if m:
        return float(m.group(1)) * 1000
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v > 0 else None


def _fee(amount: float, per_1000: float) -> float:
    return round(amount * per_1000 / 1000, 2)


def _method_line(amount: float, label: str, per_1000: float, note: str) -> str:
    fee = _fee(amount, per_1000)
    get = round(amount - fee, 2)
    need = round(amount + fee, 2)
    return (
        f"• <b>{label}</b> — ৳{_fmt(per_1000)}/1k\n"
        f"  Fee ৳{_fmt(fee)} · you get ৳{_fmt(get)}"
        f" · need ৳{_fmt(need)} in balance"
        + (f" <i>({note})</i>" if note else "")
    )


def _limit_note(amount: float) -> str:
    if amount > 30000:
        return (
            "\n⚠️ Per-transaction cash-out limit is ৳30,000 — "
            "split this into smaller cash-outs."
        )
    return ""


def _rate_card() -> str:
    lines = ["💸 <b>bKash / Nagad / Rocket — cash-out rates</b> (per ৳1,000)\n"]
    for key in ("bkash", "nagad", "rocket"):
        w = WALLETS[key]
        lines.append(f"<b>{w['name']}</b> ({w['ussd']})")
        for label, rate, note in w["methods"]:
            lines.append(f"• {label}: ৳{_fmt(rate)} <i>({note})</i>")
        lines.append(f"  {w['send_money']}")
        lines.append("")
    lines.append("Try: <code>/mfs 5000</code> — cheapest route first.")
    lines.append("Or: <code>/bkash 10000</code> · <code>/nagad 2500</code> · <code>/rocket 5000</code>")
    lines.append("\n<i>Rates checked Dec 2026, VAT included. Confirm in your app before a big cash-out — rates change.</i>")
    return "\n".join(lines)


def _wallet_reply(key: str, amount: float) -> str:
    w = WALLETS[key]
    lines = [f"💸 <b>{w['name']} — cash out ৳{_fmt(amount)}</b>\n"]
    for label, rate, note in w["methods"]:
        lines.append(_method_line(amount, label, rate, note))
    lines.append(f"\n{w['send_money']} · Cash in: free")
    lines.append(_limit_note(amount))
    lines.append("\n<i>Rates checked Dec 2026. Confirm in your app before a big cash-out.</i>")
    return "\n".join(x for x in lines if x)


def _compare_reply(amount: float) -> str:
    rows = []
    for key in ("bkash", "nagad", "rocket"):
        w = WALLETS[key]
        for label, rate, note in w["methods"]:
            rows.append((rate, w["name"], label, note))
    rows.sort(key=lambda r: r[0])
    lines = [f"💸 <b>Cash out ৳{_fmt(amount)} — cheapest first</b>\n"]
    for i, (rate, name, label, note) in enumerate(rows):
        fee = _fee(amount, rate)
        get = round(amount - fee, 2)
        medal = "🏆 " if i == 0 else ""
        lines.append(
            f"{medal}<b>{name} · {label}</b> — ৳{_fmt(rate)}/1k\n"
            f"  Fee ৳{_fmt(fee)} · you get ৳{_fmt(get)}"
        )
    best = rows[0]
    lines.append(
        f"\n🏆 Cheapest: {best[1]} {best[2]} — saves "
        f"৳{_fmt(_fee(amount, rows[-1][0]) - _fee(amount, best[0]))} "
        f"vs the priciest route."
    )
    lines.append(_limit_note(amount))
    lines.append("\n<i>Rates checked Dec 2026. Confirm in your app before a big cash-out.</i>")
    return "\n".join(x for x in lines if x)


async def _reply(update: Update, text: str) -> None:
    await update.message.reply_text(text, parse_mode="HTML")


async def _wallet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE, key: str) -> None:
    amount = _parse_amount(context.args[0]) if context.args else None
    if amount is None:
        if context.args:
            await _reply(update, f"❌ '{context.args[0]}' isn't an amount. Example: <code>/{key} 5000</code>")
            return
        await _reply(update, _rate_card())
        return
    await _reply(update, _wallet_reply(key, amount))


async def bkash_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _wallet_cmd(update, context, "bkash")


async def nagad_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _wallet_cmd(update, context, "nagad")


async def rocket_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _wallet_cmd(update, context, "rocket")


async def mfs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    amount = _parse_amount(context.args[0]) if context.args else None
    if amount is None:
        if context.args:
            await _reply(update, f"❌ '{context.args[0]}' isn't an amount. Example: <code>/mfs 5000</code>")
            return
        await _reply(update, _rate_card())
        return
    await _reply(update, _compare_reply(amount))


def register(app):
    app.add_handler(CommandHandler("bkash", bkash_cmd))
    app.add_handler(CommandHandler("nagad", nagad_cmd))
    app.add_handler(CommandHandler("rocket", rocket_cmd))
    app.add_handler(CommandHandler("mfs", mfs_cmd))
    app.add_handler(CommandHandler("cashout", mfs_cmd))
