"""Network category: /ip and /px.

    /ip 8.8.8.8            -> ASN, ISP, location + proxy/VPN signals
    /px 1.2.3.4:8080       -> check if proxies are alive + geolocation
    /px lite.flashproxy.io:6969:user:pass

/ip uses ip-api.com (free, no key) for geo/ASN/ISP and
proxycheck.io (free, no key) for proxy/VPN/type signals. Both
queried live; if the proxy check is unavailable the ip-api data
is still shown with a note. Reply to a message containing an IP
to look that IP up. Private/reserved IPs can't be looked up.

/px tests each proxy with a real request through it (http first,
then https via CONNECT), measures latency, and reports the egress
IP, location, org, risk score and which well-known sites load
through it ("gates" — reachability only, no payments or logins).
Hosts can be IPs or domain names (e.g. lite.flashproxy.io).
Max 10 proxies per command.
"""
import asyncio
import ipaddress
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

IP_RE = re.compile(
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b|"
    r"\b(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}\b")
IPAPI_FIELDS = ("status,message,country,countryCode,regionName,city,"
                "zip,lat,lon,timezone,isp,org,as,mobile,proxy,hosting,"
                "query")

# Public homepages checked through a live proxy. A ✅ only means
# the site loaded through the proxy — nothing is bought, logged
# into or submitted anywhere.
GATES = [
    ("Stripe", "https://stripe.com"),
    ("PayPal", "https://www.paypal.com"),
    ("Braintree", "https://www.braintreepayments.com"),
    ("Shopify", "https://www.shopify.com"),
    ("Clover", "https://www.clover.com"),
    ("NMI", "https://www.nmi.com"),
    ("Square", "https://squareup.com"),
    ("Authnet", "https://authorize.net"),
    ("Fastspring", "https://fastspring.com"),
    ("Adyen", "https://www.adyen.com"),
    ("CyberSource", "https://www.cybersource.com"),
    ("Google", "https://www.google.com"),
]

HOST_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")


def _requests():
    import requests
    return requests


def _flag(code):
    if not code or len(code) != 2:
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A"))
                   for c in code.upper())


def _lookup_ip(ip):
    """(geo_dict, proxy_dict_or_None, error_or_None)."""
    r = _requests()
    try:
        resp = r.get(f"http://ip-api.com/json/{ip}",
                     params={"fields": IPAPI_FIELDS}, timeout=15)
        geo = resp.json()
    except Exception as e:
        return None, None, f"ip-api.com unreachable: {e}"
    if geo.get("status") != "success":
        return None, None, geo.get("message", "Lookup failed")
    proxy = None
    try:
        resp = r.get(f"https://proxycheck.io/v2/{ip}",
                     params={"vpn": 1, "asn": 1}, timeout=15)
        data = resp.json()
        if data.get("status") == "ok":
            proxy = data.get(str(ip)) or data.get(ip)
    except Exception:
        proxy = None
    return geo, proxy, None


def _render_ip(ip, geo, proxy):
    lines = [f"🌐 <b>{ip}</b>",
             f"📍 {geo.get('city') or '—'}, "
             f"{geo.get('regionName') or ''} "
             f"{geo.get('country') or ''} "
             f"{_flag(geo.get('countryCode'))}".strip(),
             f"🗺 {geo.get('lat')}, {geo.get('lon')}"
             if geo.get("lat") is not None else None,
             f"🏢 ISP: {geo.get('isp') or '—'}",
             f"🏭 Org: {geo.get('org') or '—'}",
             f"🔌 ASN: {geo.get('as') or '—'}",
             f"🕐 Timezone: {geo.get('timezone') or '—'}",
             f"📮 ZIP: {geo.get('zip') or '—'}"]
    signals = []
    if geo.get("proxy"):
        signals.append("ip-api: proxy ⚠️")
    if geo.get("hosting"):
        signals.append("ip-api: hosting/datacenter ⚠️")
    if geo.get("mobile"):
        signals.append("ip-api: mobile network")
    if proxy:
        if proxy.get("proxy") == "yes":
            signals.append(
                f"proxycheck: PROXY ({proxy.get('type', '?')}) ⚠️")
        else:
            signals.append("proxycheck: not a proxy ✅")
        if str(proxy.get("vpn", "")).lower() == "yes":
            signals.append("proxycheck: VPN ⚠️")
    if signals:
        lines.append("🛡 " + " • ".join(signals))
    elif proxy is None:
        lines.append("🛡 Proxy check unavailable right now")
    else:
        lines.append("🛡 No proxy/VPN signals ✅")
    return "\n".join(l for l in lines if l)


async def ip_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = None
    if context.args:
        target = context.args[0]
    elif update.message.reply_to_message:
        rep = update.message.reply_to_message
        text = rep.text or rep.caption or ""
        m = IP_RE.search(text)
        if m:
            target = m.group(0)
    if not target:
        await update.message.reply_text(
            "Usage: /ip 8.8.8.8\nAccepts IPv4 or IPv6. "
            "Reply to a message containing an IP address.")
        return
    try:
        parsed = ipaddress.ip_address(target)
    except ValueError:
        await update.message.reply_text(
            f"❌ {target} is not a valid IP address.")
        return
    if parsed.is_private or parsed.is_loopback or parsed.is_link_local \
            or parsed.is_reserved or parsed.is_multicast:
        await update.message.reply_text(
            "❌ That's a private/reserved IP — public lookups only 🙂")
        return
    status = await update.message.reply_text("⏳ Looking it up...")
    try:
        geo, proxy, err = await asyncio.to_thread(_lookup_ip,
                                                  str(parsed))
    except Exception as e:
        await status.edit_text(f"❌ Error: {e}")
        return
    if err:
        await status.edit_text(f"❌ {err}")
        return
    await status.edit_text(_render_ip(str(parsed), geo, proxy),
                           parse_mode="HTML")


def _parse_proxy(spec):
    """(proxy_url, label) or raises ValueError.

    Host can be an IPv4/IPv6 address or a domain name.
    Accepts host:port and host:port:username:password.
    """
    parts = spec.strip().split(":")
    if len(parts) == 2:
        host, port = parts
        auth = ""
    elif len(parts) == 4:
        host, port, user, pwd = parts
        auth = f"{user}:{pwd}@"
    else:
        raise ValueError(
            "use host:port or host:port:username:password")
    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        is_ip = False
        if not HOST_RE.match(host):
            raise ValueError(f"{host} is not a valid IP or hostname")
    try:
        port_n = int(port)
    except ValueError:
        raise ValueError(f"port {port} is not a number")
    if not 1 <= port_n <= 65535:
        raise ValueError(f"port {port_n} out of range")
    return f"http://{auth}{host}:{port_n}", spec.strip(), is_ip


def _risk_label(risk):
    try:
        n = int(risk)
    except (TypeError, ValueError):
        return None
    if n <= 33:
        return f"Low ({n}/100) 🟢"
    if n <= 66:
        return f"Medium ({n}/100) 🟡"
    return f"High ({n}/100) 🔴"


def _check_gate(args):
    name, url, proxies = args
    r = _requests()
    try:
        resp = r.get(url, proxies=proxies, timeout=5,
                     headers={"User-Agent": "Mozilla/5.0"},
                     stream=True)
        resp.close()
        return name, resp.status_code < 400
    except Exception:
        return name, False


def _check_one(spec):
    """Result dict for one proxy spec."""
    try:
        url, label, is_ip = _parse_proxy(spec)
    except ValueError as e:
        return {"label": spec, "ok": False, "reason": str(e)}
    if not is_ip:
        host = spec.strip().split(":")[0]
        try:
            socket.gethostbyname(host)
        except Exception:
            return {"label": label, "ok": False,
                    "reason": f"could not resolve hostname {host}"}
    r = _requests()
    proxies = {"http": url, "https": url}
    last_err = "connection failed"
    for scheme in ("http://", "https://"):
        start = time.time()
        try:
            resp = r.get(
                f"{scheme}ip-api.com/json/?fields=status,query,"
                "country,city",
                proxies=proxies, timeout=10)
            ms = int((time.time() - start) * 1000)
            data = resp.json()
            if data.get("status") != "success":
                return {"label": label, "ok": False,
                        "reason": "proxy answered but lookup failed"}
            result = {"label": label, "ok": True, "ms": ms,
                      "ip": data.get("query"),
                      "city": data.get("city"),
                      "country": data.get("country")}
            # Geo + org + risk for the egress IP.
            try:
                geo, proxy, _err = _lookup_ip(data.get("query"))
                if geo:
                    result["city"] = geo.get("city") or result["city"]
                    result["country"] = (geo.get("country")
                                         or result["country"])
                    result["org"] = geo.get("org") or geo.get("isp")
                if proxy:
                    result["risk"] = _risk_label(proxy.get("risk"))
            except Exception:
                pass
            # Gates: which well-known sites load through it.
            with ThreadPoolExecutor(max_workers=6) as pool:
                gates = list(pool.map(
                    _check_gate,
                    [(name, gurl, proxies) for name, gurl in GATES]))
            result["gates"] = gates
            return result
        except Exception as e:
            err = type(e).__name__
            if "ConnectTimeout" in err or "Timeout" in err:
                err = "timed out"
            elif "ProxyError" in err or "ConnectionError" in err:
                err = "connection failed"
            last_err = err
    return {"label": label, "ok": False, "reason": last_err}


def _render_px(results):
    lines = ["『 𝖯𝗋𝗈𝗑𝗒 𝖢𝗁𝖾𝖼𝗄 』"]
    alive = 0
    for i, res in enumerate(results, 1):
        lines.append("")
        lines.append(f"『 𝖯𝗋𝗈𝗑𝗒 {i} 』")
        lines.append(f"𝖯𝗋𝗈𝗑𝗒 ➜ {res['label']}")
        if not res["ok"]:
            lines.append(f"𝖲𝗍𝖺𝗍𝗎𝗌 ➜ 𝖣𝖾𝖺𝖽 ❌ ({res['reason']})")
            continue
        alive += 1
        lines.append("𝖲𝗍𝖺𝗍𝗎𝗌 ➜ 𝖶𝗈𝗋𝗄𝗂𝗇𝗀 ✅")
        lines.append(f"𝖯𝗂𝗇𝗀 ➜ {res['ms']} ms")
        lines.append(f"𝖨𝖯 ➜ {res.get('ip') or '—'}")
        loc = ", ".join(p for p in (res.get("city"),
                                    res.get("country")) if p) or "—"
        lines.append(f"𝖫𝗈𝖼𝖺𝗍𝗂𝗈𝗇 ➜ {loc}")
        lines.append(f"𝖮𝗋𝗀 ➜ {res.get('org') or '—'}")
        if res.get("risk"):
            lines.append(f"𝖱𝗂𝗌𝗄 ➜ {res['risk']}")
        gates = res.get("gates") or []
        if gates:
            live = sum(1 for _, ok in gates if ok)
            parts = "  ".join(f"{name} {'✅' if ok else '❌'}"
                              for name, ok in gates)
            lines.append(f"𝖦𝖺𝗍𝖾𝗌 ➜ {parts}")
            lines.append(f"𝖫𝗂𝗏𝖾 ➜ {live}/{len(gates)}")
    lines.append("")
    lines.append("𝖡𝗈𝗍 𝖡𝗒 ➜ #MarsAI")
    lines.append("")
    lines.append("𝖲𝗎𝗆𝗆𝖺𝗋𝗒 ➜")
    lines.append(f"𝖳𝗈𝗍𝖺𝗅 𝖢𝗁𝖾𝖼𝗄𝖾𝖽 ➜ {len(results)}")
    lines.append(f"𝖠𝗅𝗂𝗏𝖾 ➜ {alive} 🟢")
    lines.append(f"𝖣𝖾𝖺𝖽 ➜ {len(results) - alive} 🔴")
    return "\n".join(lines)


async def px_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = " ".join(context.args) if context.args else ""
    specs = [s for s in re.split(r"[\s,]+", raw) if s]
    if not specs:
        await update.message.reply_text(
            "Usage: /px 1.2.3.4:8080 5.6.7.8:3128:user:pass\n"
            "Supports host:port and host:port:username:password. "
            "Multiple proxies separated by spaces or newlines.")
        return
    if len(specs) > 10:
        await update.message.reply_text(
            "Max 10 proxies per check — using the first 10 🙂")
        specs = specs[:10]
    status = await update.message.reply_text(
        f"⏳ Checking {len(specs)} prox{'y' if len(specs) == 1 else 'ies'}...")
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = await loop.run_in_executor(
            pool, lambda: list(pool.map(_check_one, specs)))
    await status.edit_text(_render_px(results))


def register(app):
    app.add_handler(CommandHandler("ip", ip_cmd))
    app.add_handler(CommandHandler("px", px_cmd))
