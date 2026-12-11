"""Github category: /git — download a public repo as a ZIP.

Uses GitHub's public endpoints. A token is optional but strongly
recommended (see extensions/common.py github_token()): without one
GitHub allows only 60 API requests/hour per IP, and a mobile
carrier shares one IP between many people, so it is exhausted
constantly. With a free token in api/github_key.txt (no scopes
needed for public data) the limit is 5,000/hour.
- https://api.github.com/repos/{owner}/{repo} for the default
  branch, stars, forks, and size. If it ever rate-limits, the bot
  falls back to trying "main" then "master".
- https://codeload.github.com/{owner}/{repo}/zip/refs/heads/
  {branch} for the ZIP itself.

The ZIP is streamed with a hard cap (Telegram bots can only
send files up to 50 MB), so huge repos are refused honestly
instead of eating memory. Private repos return 404 without a
key and are reported as "not found or private".

The older /github user/repo info command in
extensions/utilities.py is kept as-is.
"""
import asyncio
import io
import re
import zipfile

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

API = "https://api.github.com/repos/{owner}/{repo}"
CODELOAD = "https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch}"
MAX_ZIP = 49 * 1024 * 1024  # Telegram bot send limit is 50 MB


def _parse_repo(text: str):
    """Returns (owner, repo, url_branch_or_None) from a GitHub URL
    or user/repo shorthand.

    Accepts the full mess users paste: plain repo URLs, /tree/ and
    /blob/ links (branch is taken from them), and other repo pages
    (/issues, /pulls, /releases... — the extra path is ignored and
    only owner/repo is used)."""
    text = text.strip()
    m = re.match(
        r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?(?:/(.*))?$",
        text, re.IGNORECASE)
    if m:
        owner = m.group(1)
        repo = m.group(2)
        rest = (m.group(3) or "").strip("/")
        branch = None
        if rest:
            parts = rest.split("/")
            if parts[0] in ("tree", "blob") and len(parts) > 1:
                if parts[0] == "tree":
                    # Branch names can contain slashes: the whole
                    # rest of a /tree/ path is the branch.
                    branch = "/".join(parts[1:])
                else:
                    # /blob/<branch>/<file...> — only the first
                    # segment after blob is the branch.
                    branch = parts[1]
        return owner, repo, branch
    if re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", text):
        owner, repo = text.split("/", 1)
        return owner, repo.rstrip(".git"), None
    return None


def _repo_info(owner: str, repo: str):
    """Repo metadata from the GitHub API, or None if the API is
    unavailable (rate limit etc.). Raises RuntimeError for a
    missing/private repo."""
    import requests
    from extensions.common import github_headers
    try:
        r = requests.get(
            API.format(owner=owner, repo=repo),
            headers=github_headers(),
            timeout=20)
    except Exception as e:
        raise RuntimeError(
            "GitHub didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 404:
        raise RuntimeError(
            f"Repo {owner}/{repo} not found — check the name, or "
            "it may be private.")
    if r.status_code == 403:
        return None  # rate-limited: caller falls back to main/master
    if r.status_code != 200:
        return None
    try:
        d = r.json()
    except ValueError:
        return None
    if d.get("private"):
        raise RuntimeError(
            f"Repo {owner}/{repo} is private — I can only download "
            "public repos.")
    return d


def _download_zip(owner: str, repo: str, branch: str) -> bytes:
    """Stream the ZIP, aborting over the size cap. Raises
    RuntimeError for a missing branch."""
    import requests
    from extensions.common import github_headers
    try:
        r = requests.get(
            CODELOAD.format(owner=owner, repo=repo, branch=branch),
            headers=github_headers(),
            stream=True, timeout=120)
    except Exception as e:
        raise RuntimeError(
            "GitHub didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 404:
        raise RuntimeError(
            f"Branch '{branch}' doesn't exist in {owner}/{repo}.")
    if r.status_code != 200:
        raise RuntimeError(
            f"GitHub returned an error ({r.status_code}). Try again.")
    buf = io.BytesIO()
    total = 0
    try:
        for chunk in r.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_ZIP:
                raise RuntimeError(
                    f"That repo's ZIP is over 50 MB — Telegram bots "
                    "can't send files that big.")
            buf.write(chunk)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"Download failed: {e}") from e
    data = buf.getvalue()
    if data[:2] != b"PK":
        raise RuntimeError(
            "GitHub didn't return a ZIP file. Try again.")
    return data


def _git_fetch(url: str, branch_arg: str):
    """Returns (zip_bytes, owner, repo, branch, info_or_None).
    Branch priority: explicit argument > branch in the URL
    (/tree/<branch>) > the repo's default branch."""
    parsed = _parse_repo(url)
    if not parsed:
        raise RuntimeError(
            "I couldn't read that repo link. Send a GitHub URL "
            "like https://github.com/user/repo (or user/repo).")
    owner, repo, url_branch = parsed
    info = _repo_info(owner, repo)
    branch = branch_arg or url_branch
    guessed_default = False
    if not branch:
        branch = (info or {}).get("default_branch") or "main"
        guessed_default = True
    try:
        data = _download_zip(owner, repo, branch)
    except RuntimeError as e:
        # Default-branch guess was wrong: try the other common one.
        if guessed_default and "doesn't exist" in str(e):
            fallback = "master" if branch == "main" else "main"
            data = _download_zip(owner, repo, fallback)
            branch = fallback
        else:
            raise
    return data, owner, repo, branch, info


async def git_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /git <repo>\n"
            "Example: /git https://github.com/user/repo\n"
            "Example: /git https://github.com/user/repo dev\n\n"
            "Downloads any public GitHub repository as a ZIP "
            "archive. You can also send user/repo instead of a "
            "full link — and links with extra parts work too, "
            "like /tree/main or a file page."
        )
        return
    url = context.args[0]
    branch_arg = context.args[1] if len(context.args) > 1 else ""
    status = await update.message.reply_text(
        f"📦 Downloading {url}...")
    try:
        data, owner, repo, branch, info = await asyncio.to_thread(
            _git_fetch, url, branch_arg)
        name = f"{repo}-{branch}.zip"
        caption = f"📦 {owner}/{repo} ({branch})"
        if info:
            caption += (f"\n⭐ {info.get('stargazers_count', '?')}  •  "
                        f"🍴 {info.get('forks_count', '?')}")
            desc = (info.get("description") or "").strip()
            if desc:
                caption += f"\n{desc[:150]}"
        caption += f"\n📁 ZIP: {len(data) / 1024:.1f} KB"
        await status.delete()
        await update.message.reply_document(
            document=io.BytesIO(data), filename=name, caption=caption)
    except Exception as e:
        await status.edit_text(f"❌ {e}")


def register(app):
    app.add_handler(CommandHandler("git", git_cmd))
