# Util Hub — Telegram Utilities Bot

A modular Telegram bot with a paginated inline-button menu — 27 categories, same layout as the Util Hub screenshots: Page 1 Address, Ai, Converter, Coupon, Crypto, Decoder, Domain, Downloaders, Education, File · Page 2 Github, Image, Info, Mail, Mediainfo, Network, Ocr, Pdf, Qrcode, Scanner · Page 3 Sticker, Style, Thumbnail, Time, Transcriber, Translator, Youtube.

**Structure — no more single file:**
```
main.py                  ← run this: python main.py
extensions/
  menu.py                ← /start + the 27-button menu
  downloaders.py         ← /fb /ig /yt /song /dl /x etc.
  media.py               ← send a photo / video / file / voice → details
  text.py                ← /qr /short /tr /b64e /b64d /style
  utilities.py           ← /id /crypto /github /time /ip /domain /convert /kang
  ai.py                  ← /ai (free factual lookup, no key)
  common.py              ← shared downloader / ffmpeg code (no register)
token.txt                ← your token, stays put
requirements.txt
railway.json / nixpacks.toml  ← start command is python main.py
```

**Adding a category = just drop a new file in `extensions/`** with a `register(app)` function. `main.py` auto-loads it — menu first, downloaders last, everything else in between. Do not edit `main.py` or any other file to add one.

> `bot.py` is frozen — do not edit it. `util_hub.py` is the old single-file backup — do not edit it either. Only `main.py` + `extensions/` are edited from now on.

## 1. Get a token (2 minutes)

1. Open `@BotFather` in Telegram → `/newbot` → give it a name.
2. Copy the token it gives you.
3. **Use a NEW token for Util Hub.** Do not reuse the test bot's token — one token can only run one bot at a time, or the two bots will fight each other.

## 2. Test on Android first — VSCodroid (POCO F6)

No PC needed. VSCodroid is the real VS Code workbench on Android.

1. Open VSCodroid → `Open Folder` → your project folder, e.g. `Pyroid`, and copy the whole folder in: `main.py` + the `extensions/` folder + `requirements.txt`. Copying only `main.py` will fail — its imports live in `extensions/`.
2. Turn off auto-format / Prettier for this project — it breaks Python indentation and causes `SyntaxError: expected 'except' or 'finally'`.
3. In the terminal:
   ```bash
   pip install -r requirements.txt
   ```
   This installs `python-telegram-bot`, `yt-dlp`, `qrcode`, `requests` and `imageio-ffmpeg` (ffmpeg for MP3 / video merging — VSCodroid does not bundle ffmpeg).
   > Do NOT `pip install telegram` — that is a different, old package and breaks `from telegram import Update`.
4. **Token — paste it once, never again.** Create a file named `token.txt` in the same folder, with just the token inside it. `main.py` reads it automatically. After that, replacing `main.py` / `extensions/` with updated versions never wipes your token.
   - Token order in the code: the `TOKEN =` line in `main.py` first, then the `TELEGRAM_BOT_TOKEN` env var, then `token.txt`.
   - Never share `token.txt` or push it to GitHub (`.gitignore` already blocks `token.txt` and `.env`). If a token ever leaks, go to `@BotFather` → `/revoke` for a new one.
5. Check the files compile, then run it:
   ```bash
   python -m py_compile main.py extensions/*.py
   python main.py
   ```
6. In Telegram, send `/start` to your bot and test:
   ```
   /yt https://youtu.be/6eWW-PJBV0w
   /pn https://pin.it/1yT99CDbH
   /song Shape of You
   /dl https://x.com/user/status/...
   /x https://x.com/user/status/...
   /yt 720 lofi beats
   ```
   Also try sending a photo, a video, a PDF and a voice message — the bot now replies with their details instead of staying silent.

> VSCodroid / phone closed or asleep = bot stops. This is testing only. For 24/7, deploy it (step 3).

## Downloaders — the 11 commands

Tap **Downloaders** in the menu, or use the commands directly. Send a link, or a search term for `/song` / `/yt`.

| Command | What it does |
|---|---|
| `/dl <link>` | Any supported link — bot auto-detects the site |
| `/fb <link>` | Facebook posts, reels, watch links, share links |
| `/fbp <profile link>` | Facebook profile picture (cover photo is usually blocked by Facebook) |
| `/ig <link>` | Instagram posts, reels, carousels, stories, profile media |
| `/li <link>` | Public LinkedIn post video / photos |
| `/pn <link>` | Pinterest video, highest quality — image pins send the image instead |
| `/song <name or link>` | YouTube search → MP3 audio |
| `/tdl <link>` | Threads posts, single + multi-video carousels |
| `/tik <link>` | TikTok video, no watermark, highest quality |
| `/x <link>` | Twitter/X videos and images |
| `/yt [720\|1080] <link or search>` | YouTube video MP4, up to 1080p (default 1080) |

Plain text also works: just send a link or a search term and the bot grabs it.

Other commands that already work without a key: `/qr`, `/crypto btc`, `/github torvalds`, `/time`, `/tr en|bn hello`, `/b64e` / `/b64d`, `/style`, `/ip`, `/domain`, `/convert 100 USD BDT`, `/thumb`, `/info`, `/audio`, `/ai`, `/kang` (reply to a sticker). Sending a photo, video, GIF, file, audio, voice message or sticker also gets a reply with its details now.

Ai, Ocr, Transcriber, Pdf and Mail have menu + help only for now — they need a paid/free API key to work fully. (Sending a PDF does show its name, size and type.)

## 3. Deploy for 24/7 — Railway

1. Push **only** these files to GitHub:
   ```
   main.py  extensions/  requirements.txt  railway.json  nixpacks.toml  .gitignore
   ```
   Never push `token.txt` or `.env`. Do not push `util_hub.py` or `bot.py` — they are the old / frozen versions.
2. In Railway, connect the GitHub repo. `railway.json` + `nixpacks.toml` already start `python main.py` and install ffmpeg — no start command to type.
3. In Railway → Variables, set `TELEGRAM_BOT_TOKEN` to the **new** Util Hub token from step 1.

**Honest limits:** Railway Free is $5/month credit, not lifetime — the bot stops when the credit runs out. Oracle Cloud Always Free is the closest to lifetime (real VPS, 2 OCPU / 12GB ARM), but it needs a card, approval + capacity, and idle VMs can be reclaimed if usage stays under 20% for 7 days.

## Limits & troubleshooting

- Telegram bots cannot send files over 50 MB — `/yt` 1080p auto-drops to lower quality if the file is too big.
- Instagram + Facebook often block downloads without cookies, or time out on slow phone net. If YouTube works and Facebook doesn't, it is a Facebook-side block, not a bot crash — the bot replying at all means the Telegram part is working.
- `ffmpeg not found` on `/song` / `/audio`: run `pip install imageio-ffmpeg`, then restart the bot. The code auto-finds system ffmpeg first, then the `imageio-ffmpeg` one, and falls back to the original audio format if ffmpeg is still missing.
- `Requested format is not available`: the old filesize filter is gone — the bot now tries best video+audio up to 1080p → `best` → low quality, and only checks the 50 MB limit after downloading.
- `SyntaxError: expected 'except' or 'finally'`: your copy got corrupted (duplicate file or Prettier formatting). Delete duplicates, re-download fresh copies, do not format them, then run `python -m py_compile main.py extensions/*.py` — silence means they are good.
- `Couldn't download it. Check if the link is public`: the link is private, deleted, or the site blocked the request — try a public link.
- `ModuleNotFoundError: No module named 'extensions...'` / imports fail: you copied only `main.py`. Copy the whole `extensions/` folder next to it and run from the project folder.
