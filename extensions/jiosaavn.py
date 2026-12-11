"""JioSaavn client: search songs and get best-quality download URLs.

JioSaavn is the best free source for Bangla/Indian music at 320 kbps
(AAC) — far better than YouTube's 160 kbps Opus. Free, no API key.
The download URL is DES-encrypted (key b'38346591', ECB) and is
decrypted here with a pure-Python DES (stdlib only, no new dep).

API (unofficial, reverse-engineered from jiosaavn.com):
- Search:  GET https://www.jiosaavn.com/api.php?__call=search.getResults&q=<q>&p=1&n=5&api_version=4&_format=json&_marker=0&ctx=web6dot0
- Details: GET https://www.jiosaavn.com/api.php?__call=song.getDetails&pids=<id>&api_version=4&_format=json&_marker=0&ctx=web6dot0
The decrypted media URL ends in _96.mp4; swap it to _320.mp4 (when
the song's 320kbps flag is true) or _160.mp4 for the best quality.
Verified live: Priyotoma decrypts to a real 320 kbps AAC file.
"""
import base64
import os

import requests

_SAAVN_API = "https://www.jiosaavn.com/api.php"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/120.0 Safari/537.36"}

# --- Pure-Python DES (ECB decryption), stdlib only -----------------
# Standard DES tables. Verified against pycryptodome: decrypting
# Priyotoma's encrypted_media_url gives the exact same URL.
_IP = [58,50,42,34,26,18,10,2,60,52,44,36,28,20,12,4,
       62,54,46,38,30,22,14,6,64,56,48,40,32,24,16,8,
       57,49,41,33,25,17,9,1,59,51,43,35,27,19,11,3,
       61,53,45,37,29,21,13,5,63,55,47,39,31,23,15,7]
_FP = [40,8,48,16,56,24,64,32,39,7,47,15,55,23,63,31,
       38,6,46,14,54,22,62,30,37,5,45,13,53,21,61,29,
       36,4,44,12,52,20,60,28,35,3,43,11,51,19,59,27,
       34,2,42,10,50,18,58,26,33,1,41,9,49,17,57,25]
_E = [32,1,2,3,4,5,4,5,6,7,8,9,8,9,10,11,12,13,12,13,14,15,16,17,
      16,17,18,19,20,21,20,21,22,23,24,25,24,25,26,27,28,29,28,29,30,31,32,1]
_P = [16,7,20,21,29,12,28,17,1,15,23,26,5,18,31,10,
      2,8,24,14,32,27,3,9,19,13,30,6,22,11,4,25]
_PC1 = [57,49,41,33,25,17,9,1,58,50,42,34,26,18,10,2,59,51,43,35,27,
        19,11,3,60,52,44,36,63,55,47,39,31,23,15,7,62,54,46,38,30,22,
        14,6,61,53,45,37,29,21,13,5,28,20,12,4]
_PC2 = [14,17,11,24,1,5,3,28,15,6,21,10,23,19,12,4,26,8,16,7,27,20,13,2,
        41,52,31,37,47,55,30,40,51,45,33,48,44,49,39,56,34,53,46,42,50,36,29,32]
_SHIFTS = [1,1,2,2,2,2,2,2,1,2,2,2,2,2,2,1]
_SBOX = [
 [14,4,13,1,2,15,11,8,3,10,6,12,5,9,0,7,
  0,15,7,4,14,2,13,1,10,6,12,11,9,5,3,8,
  4,1,14,8,13,6,2,11,15,12,9,7,3,10,5,0,
  15,12,8,2,4,9,1,7,5,11,3,14,10,0,6,13],
 [15,1,8,14,6,11,3,4,9,7,2,13,12,0,5,10,
  3,13,4,7,15,2,8,14,12,0,1,10,6,9,11,5,
  0,14,7,11,10,4,13,1,5,8,12,6,9,3,2,15,
  13,8,10,1,3,15,4,2,11,6,7,12,0,5,14,9],
 [10,0,9,14,6,3,15,5,1,13,12,7,11,4,2,8,
  13,7,0,9,3,4,6,10,2,8,5,14,12,11,15,1,
  13,6,4,9,8,15,3,0,11,1,2,12,5,10,14,7,
  1,10,13,0,6,9,8,7,4,15,14,3,11,5,2,12],
 [7,13,14,3,0,6,9,10,1,2,8,5,11,12,4,15,
  13,8,11,5,6,15,0,3,4,7,2,12,1,10,14,9,
  10,6,9,0,12,11,7,13,15,1,3,14,5,2,8,4,
  3,15,0,6,10,1,13,8,9,4,5,11,12,7,2,14],
 [2,12,4,1,7,10,11,6,8,5,3,15,13,0,14,9,
  14,11,2,12,4,7,13,1,5,0,15,10,3,9,8,6,
  4,2,1,11,10,13,7,8,15,9,12,5,6,3,0,14,
  11,8,12,7,1,14,2,13,6,15,0,9,10,4,5,3],
 [12,1,10,15,9,2,6,8,0,13,3,4,14,7,5,11,
  10,15,4,2,7,12,9,5,6,1,13,14,0,11,3,8,
  9,14,15,5,2,8,12,3,7,0,4,10,1,13,11,6,
  4,3,2,12,9,5,15,10,11,14,1,7,6,0,8,13],
 [4,11,2,14,15,0,8,13,3,12,9,7,5,10,6,1,
  13,0,11,7,4,9,1,10,14,3,5,12,2,15,8,6,
  1,4,11,13,12,3,7,14,10,15,6,8,0,5,9,2,
  6,11,13,8,1,4,10,7,9,5,0,15,14,2,3,12],
 [13,2,8,4,6,15,11,1,10,9,3,14,5,0,12,7,
  1,15,13,8,10,3,7,4,12,5,6,11,0,14,9,2,
  7,11,4,1,9,12,14,2,0,6,10,13,15,3,5,8,
  2,1,14,7,4,10,8,13,15,12,9,0,3,5,6,11],
]


def _permute(block, table, in_bits):
    out = 0
    for pos in table:
        out = (out << 1) | ((block >> (in_bits - pos)) & 1)
    return out


def _subkeys(key_bytes):
    key = int.from_bytes(key_bytes, "big")
    cd = _permute(key, _PC1, 64)
    c, d = cd >> 28, cd & 0xFFFFFFF
    keys = []
    for shift in _SHIFTS:
        c = ((c << shift) | (c >> (28 - shift))) & 0xFFFFFFF
        d = ((d << shift) | (d >> (28 - shift))) & 0xFFFFFFF
        keys.append(_permute((c << 28) | d, _PC2, 56))
    return keys


def _f(r, subkey):
    x = _permute(r, _E, 32) ^ subkey
    out = 0
    for i in range(8):
        chunk = (x >> (42 - 6 * i)) & 0x3F
        row = ((chunk & 0x20) >> 4) | (chunk & 1)
        col = (chunk >> 1) & 0xF
        out = (out << 4) | _SBOX[i][row * 16 + col]
    return _permute(out, _P, 32)


def des_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    """Decrypt DES-ECB data (PKCS7 padded). Pure Python, stdlib only."""
    keys = _subkeys(key)
    out = bytearray()
    for i in range(0, len(data), 8):
        block = int.from_bytes(data[i:i + 8], "big")
        x = _permute(block, _IP, 64)
        l, r = x >> 32, x & 0xFFFFFFFF
        for j in range(15, -1, -1):  # decryption: subkeys reversed
            l, r = r, l ^ _f(r, keys[j])
        out += _permute((r << 32) | l, _FP, 64).to_bytes(8, "big")
    pad = out[-1] if out else 0
    if 1 <= pad <= 8:
        out = out[:-pad]
    return bytes(out)


# --- JioSaavn API -------------------------------------------------

def search_songs(query: str, limit: int = 5):
    """Blocking: search JioSaavn. Returns a list of song dicts:
    {id, title, artist, album, duration}. Empty list if no match."""
    params = {"__call": "search.getResults", "q": query, "p": 1,
              "n": limit, "api_version": 4, "_format": "json",
              "_marker": 0, "ctx": "web6dot0"}
    r = requests.get(_SAAVN_API, params=params, headers=_UA, timeout=25)
    r.raise_for_status()
    out = []
    for item in r.json().get("results", []):
        if item.get("type") != "song":
            continue
        mi = item.get("more_info", {}) or {}
        artist = ""
        am = mi.get("artistMap", {}) or {}
        pa = am.get("primary_artists") or []
        if pa and isinstance(pa, list):
            artist = pa[0].get("name", "")
        out.append({
            "id": item.get("id", ""),
            "title": item.get("title", ""),
            "artist": artist,
            "album": mi.get("album", ""),
            "duration": int(mi.get("duration", 0) or 0),
        })
    return out


def song_media_url(song_id: str):
    """Blocking: best download URL for a song id.
    Returns (url, quality_label), e.g. ('https://..._320.mp4',
    '320 kbps'). Raises on failure."""
    params = {"__call": "song.getDetails", "pids": song_id,
              "api_version": 4, "_format": "json", "_marker": 0,
              "ctx": "web6dot0"}
    r = requests.get(_SAAVN_API, params=params, headers=_UA, timeout=25)
    r.raise_for_status()
    songs = r.json().get("songs", [])
    if not songs:
        raise RuntimeError("Song not found on JioSaavn.")
    mi = songs[0].get("more_info", {}) or {}
    enc = mi.get("encrypted_media_url", "")
    if not enc:
        raise RuntimeError("No download URL from JioSaavn.")
    url = des_ecb_decrypt(base64.b64decode(enc), b"38346591")
    url = url.decode("utf-8", "ignore")
    if not url.startswith("http"):
        raise RuntimeError("Could not decode JioSaavn URL.")
    has_320 = str(mi.get("320kbps", "")).lower() == "true"
    if has_320 and "_96.mp4" in url:
        return url.replace("_96.mp4", "_320.mp4"), "320 kbps"
    if "_96.mp4" in url:
        return url.replace("_96.mp4", "_160.mp4"), "160 kbps"
    return url, "JioSaavn"


_BAD_VERSION_WORDS = ("karaoke", "instrumental", "cover", "remix",
                      "8d", "lofi", "slowed", "sped up", "reverb")


# Words that carry no meaning when matching a song title/artist.
_STOP_WORDS = {"by", "the", "a", "an", "song", "official", "lyrics",
               "music", "video", "audio", "full", "hd", "hq", "new"}


def _split_title_artist(query: str):
    """Split 'Title by Artist' into (title, artist)."""
    import re
    parts = re.split(r"\s+by\s+", query, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return query.strip(), ""


def _words(text: str):
    import re
    return set(w for w in re.findall(r"[a-z0-9]+", text.lower())
               if w not in _STOP_WORDS)


def best_song(query: str):
    """Blocking: search and return the top song's media URL.
    Returns (title, artist, url, quality, duration_sec) or None
    if no good match or the URL can't be resolved.
    The TITLE is what must match (most of its words, after
    dropping stop words like 'by'/'the'/'song'). The artist is
    only a tiebreaker — the user may have the wrong artist, or
    there may be several versions, so a strong title match alone
    is enough. Skips karaoke / cover / instrumental / remix
    versions unless the query asks for one. If JioSaavn only has
    those (or nothing matching well), returns None so the caller
    can fall back to YouTube (which usually has the original)."""
    import math
    title_q, artist_q = _split_title_artist(query)
    twords = _words(title_q)
    awords = _words(artist_q)
    if not twords and not awords:
        return None
    # The title must match well (75% of its words). A single-word
    # title just needs that one word.
    need = max(1, math.ceil(len(twords) * 0.75)) if twords else 0
    qlow = query.lower()
    songs = search_songs(query, limit=5)
    scored = []
    for s in songs:
        title_low = s["title"].lower()
        artist_low = s["artist"].lower()
        if any(w in title_low and w not in qlow
               for w in _BAD_VERSION_WORDS):
            continue
        tscore = sum(1 for w in twords if w in title_low)
        ascore = sum(1 for w in awords
                     if w in artist_low or w in title_low)
        scored.append((tscore, ascore, s))
    # Best title match first, then best artist match.
    scored.sort(key=lambda t: (-t[0], -t[1]))
    for tscore, ascore, s in scored:
        if tscore < need:
            continue
        # A single short/common title word (e.g. 'Sailor') is not
        # distinctive enough on its own — when the query names an
        # artist, that artist must match too, or we'd send the
        # wrong song. A long distinctive word (e.g. 'Priyotoma')
        # is enough by itself even if the artist is wrong.
        if (len(twords) == 1 and awords and ascore < 1
                and len(next(iter(twords))) < 8):
            continue
        try:
            url, quality = song_media_url(s["id"])
        except Exception:
            continue
        return (s["title"], s["artist"], url, quality,
                int(s.get("duration", 0) or 0))
    return None


def download_file(url: str, dest: str):
    """Blocking: download a URL to dest (streamed). Raises on
    failure or an empty file. Retries once on a network error,
    and allows up to 5 minutes — a 15 MB file on a slow mobile
    connection needs the time."""
    last_error = None
    for attempt in range(2):
        try:
            with requests.get(url, stream=True, timeout=300,
                              headers=_UA) as r:
                r.raise_for_status()
                with open(dest, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            fh.write(chunk)
            if os.path.exists(dest) and os.path.getsize(dest) > 0:
                return
            last_error = RuntimeError(
                "Download finished but the file is empty.")
        except Exception as e:
            last_error = e
    raise last_error
