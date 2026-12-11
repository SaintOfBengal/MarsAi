"""File-to-Link companion server for /fdl.

The friend's bot generates its download links from a hosted
service (a Heroku app in the screenshot). A Telegram bot cannot
make a public download link on its own — Telegram's own file
URL needs the bot token in it, and sharing that would leak the
token. So this is the honest equivalent: a tiny web server that
stores files the bot uploads and serves them back at public
links.

Standard library only — no extra packages to install.

Endpoints:
- POST /upload — body = raw file bytes. Headers: X-File-Name,
  X-Secret (must match FILE_LINK_SECRET when it is set).
  Returns JSON: {"download": ..., "stream": ..., "name": ...,
  "size": ...}. The download URL is /dl/<id>?code=<code>; the
  stream URL is the same with "=stream" appended to the code
  (same style as the friend's bot).
- GET /dl/<id>?code=<code> — serves the file as a download.
  With =stream it serves inline with Range support, so video
  players can stream it.

Storage: ./files/ next to this script. Files expire after
FILE_LINK_TTL_HOURS (default 24) and the total is capped at
FILE_LINK_MAX_TOTAL_MB (default 500, oldest deleted first).
Single files are capped at FILE_LINK_MAX_MB (default 20 — the
Telegram bot download limit anyway).

Deploy (Railway, same project as the bot):
1. Add a second service from the same repo, start command:
   python filelink_server.py
2. Set its variables: FILE_LINK_SECRET to a random secret,
   FILE_LINK_PUBLIC_URL to the service's public domain
   (e.g. https://your-app.up.railway.app).
3. In the bot's variables set FILE_LINK_BASE_URL to that same
   public domain and FILE_LINK_SECRET to the same secret.
4. Restart both. /fdl will then return real links.

Run locally for testing: python filelink_server.py
(then FILE_LINK_BASE_URL=http://127.0.0.1:8080).
"""
import hashlib
import hmac
import json
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "files")
os.makedirs(BASE_DIR, exist_ok=True)

MAX_FILE_MB = int(os.environ.get("FILE_LINK_MAX_MB", "20"))
MAX_TOTAL_MB = int(os.environ.get("FILE_LINK_MAX_TOTAL_MB", "500"))
TTL_HOURS = int(os.environ.get("FILE_LINK_TTL_HOURS", "24"))
SECRET = os.environ.get("FILE_LINK_SECRET", "")
PORT = int(os.environ.get("PORT", "8080"))


def _mime(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return {
        "mp4": "video/mp4", "webm": "video/webm",
        "mov": "video/quicktime", "mkv": "video/x-matroska",
        "mp3": "audio/mpeg", "ogg": "audio/ogg",
        "wav": "audio/wav", "m4a": "audio/mp4",
        "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "png": "image/png", "gif": "image/gif",
        "webp": "image/webp", "pdf": "application/pdf",
        "zip": "application/zip",
    }.get(ext, "application/octet-stream")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # keep the log quiet

    # -- helpers -------------------------------------------------
    def _meta_path(self, fid: str) -> str:
        return os.path.join(BASE_DIR, fid + ".json")

    def _data_path(self, fid: str) -> str:
        return os.path.join(BASE_DIR, fid)

    def _send(self, code: int, body: bytes, ctype: str = "text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sweep(self):
        """Delete expired files; enforce the total-size cap."""
        now = time.time()
        entries = []
        for name in os.listdir(BASE_DIR):
            if not name.endswith(".json"):
                continue
            mpath = os.path.join(BASE_DIR, name)
            try:
                with open(mpath) as f:
                    meta = json.load(f)
                entries.append((meta, mpath))
            except Exception:
                continue
        total = 0
        for meta, mpath in entries:
            dpath = self._data_path(meta["id"])
            if now - meta.get("created", now) > TTL_HOURS * 3600:
                for p in (mpath, dpath):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            else:
                total += meta.get("size", 0)
        if total > MAX_TOTAL_MB * 1024 * 1024:
            entries.sort(key=lambda e: e[0].get("created", 0))
            for meta, mpath in entries:
                if total <= MAX_TOTAL_MB * 1024 * 1024:
                    break
                dpath = self._data_path(meta["id"])
                total -= meta.get("size", 0)
                for p in (mpath, dpath):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    # -- upload --------------------------------------------------
    def do_POST(self):
        if urlparse(self.path).path != "/upload":
            self._send(404, b"not found")
            return
        if SECRET and self.headers.get("X-Secret") != SECRET:
            self._send(403, b"forbidden")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_FILE_MB * 1024 * 1024:
            self._send(413, b"file too large")
            return
        name = (self.headers.get("X-File-Name") or "file.bin")[:120]
        body = self.rfile.read(length)
        fid = secrets.token_hex(8)
        code = secrets.token_hex(16)
        with open(self._data_path(fid), "wb") as f:
            f.write(body)
        meta = {"id": fid, "code": code, "name": name,
                "size": len(body), "created": time.time()}
        with open(self._meta_path(fid), "w") as f:
            json.dump(meta, f)
        self._sweep()
        public = os.environ.get("FILE_LINK_PUBLIC_URL", "").rstrip("/")
        base = public or f"http://{self.headers.get('Host')}"
        dl = f"{base}/dl/{fid}?code={code}"
        payload = json.dumps({
            "download": dl,
            "stream": dl + "=stream",
            "name": name,
            "size": len(body),
        }).encode()
        self._send(200, payload, "application/json")

    # -- download / stream ---------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        if not u.path.startswith("/dl/"):
            self._send(404, b"not found")
            return
        fid = u.path[len("/dl/"):]
        if not fid or "/" in fid or ".." in fid:
            self._send(404, b"not found")
            return
        try:
            with open(self._meta_path(fid)) as f:
                meta = json.load(f)
        except Exception:
            self._send(404, b"not found")
            return
        code = (parse_qs(u.query).get("code") or [""])[0]
        stream = code.endswith("=stream")
        if stream:
            code = code[:-len("=stream")]
        if not hmac.compare_digest(code, meta["code"]):
            self._send(403, b"forbidden")
            return
        dpath = self._data_path(fid)
        try:
            size = os.path.getsize(dpath)
        except OSError:
            self._send(404, b"not found")
            return
        start, end, status = 0, size - 1, 200
        range_hdr = self.headers.get("Range") or ""
        if range_hdr.startswith("bytes="):
            try:
                spec = range_hdr[6:].split("-")
                start = int(spec[0]) if spec[0] else 0
                end = int(spec[1]) if spec[1] else size - 1
                end = min(end, size - 1)
                if 0 <= start <= end:
                    status = 206
            except ValueError:
                start, end, status = 0, size - 1, 200
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", _mime(meta["name"]))
        disp = "inline" if stream else "attachment"
        self.send_header(
            "Content-Disposition",
            f'{disp}; filename="{meta["name"]}"')
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header(
                "Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(dpath, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


if __name__ == "__main__":
    print(f"File-to-Link server on port {PORT} (files in {BASE_DIR})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
