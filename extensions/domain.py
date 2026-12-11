"""Domain category: /dmn — WHOIS info for up to 10 domains.

WHOIS comes from RDAP (https://rdap.org/domain/<domain>), the
modern replacement for the WHOIS protocol — free, no key, and
the same data a classic whois lookup returns: registrar,
registration and expiration dates, status, and nameservers.
rdap.org redirects to each registry's authoritative RDAP server.

The older /domain command in extensions/utilities.py is kept
as-is; /dmn is the friend's command with multi-domain support.
"""
import asyncio
import re

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

RDAP = "https://rdap.org/domain/"
MAX_DOMAINS = 10

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,}$", re.IGNORECASE)


def _clean(raw: str) -> str:
    d = raw.strip().lower()
    d = re.sub(r"^https?://", "", d)
    d = d.split("/")[0].strip()
    return d


def _fetch(domain: str) -> dict:
    import requests
    import time
    last_exc = None
    for attempt in range(2):
        try:
            r = requests.get(
                RDAP + domain, timeout=25,
                headers={"Accept": "application/json"})
            break
        except Exception as e:
            last_exc = e
            time.sleep(1)
    else:
        # No response at all. In practice this happens most often
        # for unregistered domains (the registry's 404 never
        # arrives cleanly); it can also be a network blip, so the
        # message hedges instead of claiming either for certain.
        raise RuntimeError(
            f"{domain}: no WHOIS record found — the domain may "
            "not be registered. (If you're sure it exists, the "
            "lookup itself may have failed — try again.)"
        ) from last_exc
    if r.status_code == 404:
        raise RuntimeError(
            f"{domain}: no WHOIS record — the domain may not be "
            "registered.")
    if r.status_code != 200:
        raise RuntimeError(
            f"{domain}: RDAP returned HTTP {r.status_code}.")
    try:
        return r.json()
    except ValueError:
        raise RuntimeError(
            f"{domain}: RDAP returned an unreadable response."
        ) from None


def _registrar(data: dict):
    for ent in data.get("entities", []):
        if "registrar" in (ent.get("roles") or []):
            vcard = (ent.get("vcardArray") or [None, []])[1]
            for prop in vcard or []:
                if prop and prop[0] == "fn":
                    return prop[3]
    return None


def _event(data: dict, action: str):
    for ev in data.get("events", []):
        if ev.get("eventAction") == action:
            return (ev.get("eventDate") or "")[:10]
    return None


def _format(domain: str, data: dict) -> str:
    name = (data.get("ldhName") or domain).lower()
    lines = [f"🌐 {name}"]
    registrar = _registrar(data)
    if registrar:
        lines.append(f"Registrar: {registrar}")
    created = _event(data, "registration")
    if created:
        lines.append(f"Registered: {created}")
    expires = _event(data, "expiration")
    if expires:
        lines.append(f"Expires: {expires}")
    changed = _event(data, "last changed")
    if changed:
        lines.append(f"Last changed: {changed}")
    status = data.get("status") or []
    if status:
        lines.append("Status: " + ", ".join(status[:4]))
    ns = [n.get("ldhName") for n in data.get("nameservers", [])
          if n.get("ldhName")]
    if ns:
        lines.append("Nameservers: " + ", ".join(ns[:4]).lower())
    lines.append("Source: RDAP (WHOIS)")
    return "\n".join(lines)


def _lookup_all(domains):
    out = []
    for d in domains:
        try:
            out.append(_format(d, _fetch(d)))
        except RuntimeError as e:
            out.append(f"🌐 {d}\n❌ {e}")
    return out


async def dmn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /dmn <domain> [domain ...]\n"
            "Example: /dmn google.com\n\n"
            f"Up to {MAX_DOMAINS} domains in one command. Shows "
            "registrar, registration and expiration dates."
        )
        return
    domains = [_clean(a) for a in context.args]
    extra = len(domains) > MAX_DOMAINS
    domains = domains[:MAX_DOMAINS]
    bad = [d for d in domains if not DOMAIN_RE.match(d)]
    if bad:
        await update.message.reply_text(
            "❌ Not a valid domain: " + ", ".join(bad) + "\n"
            "Send bare domains like google.com — no http://, "
            "no paths."
        )
        return
    status = await update.message.reply_text(
        f"🌐 Looking up {len(domains)} domain"
        f"{'s' if len(domains) > 1 else ''}...")
    try:
        results = await asyncio.to_thread(_lookup_all, domains)
        text = "\n\n".join(results)
        if extra:
            text += (f"\n\n(Showing the first {MAX_DOMAINS} — send "
                     "fewer domains to see the rest.)")
        await status.edit_text(text)
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("dmn", dmn_cmd))
