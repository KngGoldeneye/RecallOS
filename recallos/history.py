"""Find the URL behind a browser window.

On Linux and Windows a browser does not tell other programs its URL. Its window title is the
page title, though, so the exact URL can be looked up in the browser's own local history.
"""

import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

log = logging.getLogger("recallos")

# word in the app name -> (kind, folders under the per-user config folder)
_BROWSERS = {
    "chrome": ("chromium", ["google-chrome", "google-chrome-for-testing", "chromium",
                            "Google/Chrome/User Data"]),
    "chromium": ("chromium", ["chromium", "Chromium/User Data"]),
    "brave": ("chromium", ["BraveSoftware/Brave-Browser", "BraveSoftware/Brave-Browser/User Data"]),
    "msedge": ("chromium", ["microsoft-edge", "Microsoft/Edge/User Data"]),
    "vivaldi": ("chromium", ["vivaldi", "Vivaldi/User Data"]),
    "firefox": ("firefox", []),
    "gecko": ("firefox", []),
}
_SUFFIX = re.compile(
    r"( and \d+ more pages?)?( [-–—] [^-–—]+)?? [-–—] "
    r"(Google Chrome(?: for Testing)?|Chromium|Brave|Vivaldi|Microsoft\W*Edge"
    r"|Mozilla Firefox|Firefox)$")
_URL = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/[^\s|<>\"]*)?", re.I)


def is_browser(app: str) -> bool:
    return _browser(app) is not None


def hides_private(app: str) -> bool:
    """Whether this browser's private windows cannot be told apart by their title."""
    spec = _browser(app)
    return spec is not None and spec[0] == "chromium"


def _browser(app: str):
    app = app.lower()
    return next((spec for word, spec in _BROWSERS.items() if word in app), None)


def page_titles(window_title: str) -> list[str]:
    """Possible page titles; the longer one in case a ' - Name' part is not a profile name."""
    match = _SUFFIX.search(window_title)
    if not match:
        return []
    full = window_title[: match.start(3)].rstrip(" -–—")
    return list(dict.fromkeys([full, window_title[: match.start()]]))


def _files(kind: str, folders: list[str]) -> list[Path]:
    home = Path.home()
    if kind == "firefox":
        roots = [home / ".mozilla/firefox", home / "snap/firefox/common/.mozilla/firefox",
                 Path(os.environ.get("APPDATA", home)) / "Mozilla/Firefox/Profiles"]
        found = [p for r in roots for p in r.glob("*/places.sqlite")]
    else:
        bases = [Path(os.environ.get("LOCALAPPDATA", home))] if sys.platform == "win32" else [
            Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config"),
            home / "snap/chromium/common", *(home / ".var/app").glob("*/config")]
        found = [p for b in bases for f in folders for p in (b / f).glob("*/History")]
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def lookup(app: str, window_title: str) -> str:
    """The most recently visited URL whose page title is the one in the window title, or ''."""
    spec = _browser(app)
    titles = page_titles(window_title)
    if not spec or not titles:
        return ""
    kind, folders = spec
    sql = ("SELECT url FROM urls WHERE title = ? ORDER BY last_visit_time DESC LIMIT 1"
           if kind == "chromium" else
           "SELECT url FROM moz_places WHERE title = ? ORDER BY last_visit_date DESC LIMIT 1")
    try:
        paths = _files(kind, folders)
    except OSError as e:
        log.info("the browser's history could not be found: %r", e)
        return ""
    for path in paths:
        try:
            # The browser keeps its database locked, so read a short-lived private copy.
            with tempfile.TemporaryDirectory(prefix="recallos-") as tmp:
                copy = Path(tmp) / "history.db"
                shutil.copyfile(path, copy)
                for extra in ("-wal", "-journal"):
                    side = path.with_name(path.name + extra)
                    if side.exists():
                        shutil.copyfile(side, f"{copy}{extra}")
                with closing(sqlite3.connect(copy)) as con:
                    for title in titles:
                        row = con.execute(sql, (title,)).fetchone()
                        if row and row[0].startswith(("http://", "https://")):
                            return row[0]
        except (OSError, sqlite3.Error) as e:
            # It happens while the browser is writing. The caller tries again.
            log.info("the browser's history could not be read: %r", e)
    return ""


def from_text(text: str) -> str:
    """Best guess at the address bar from OCR text. May contain misread characters."""
    for line in text.splitlines()[:8]:
        for match in _URL.finditer(line):
            url = match.group()
            if "/" in url:
                return url if url.lower().startswith("http") else "https://" + url
    return ""
