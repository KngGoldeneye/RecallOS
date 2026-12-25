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
import time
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
    r"( and \d+ more pages?)?( [-–—] [^-–—]+)??\s?[-–—:]\s[\u200f\u201e]?"
    r"(Google Chrome(?: for Testing)?|Chromium|Brave|Vivaldi|Microsoft\W*Edge"
    r"|Mozilla Firefox|Firefox)[\u200f\u201c]?$")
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
    full = window_title[: match.start(3)].rstrip(" -–—:\u200f\u201e")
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


def lookup(app: str, window_title: str, web_app: bool = False) -> str:
    """The most recently visited URL whose page title is the one in the window title, or ''."""
    spec = _browser(app)
    titles = page_titles(window_title) or ([window_title] if web_app and window_title else [])
    if not spec or not titles:
        return ""
    kind, folders = spec
    try:
        for path in _files(kind, folders):
            for title in titles:
                url = _chromium(path, title) if kind == "chromium" else _firefox(path, title)
                if url.startswith(("http://", "https://")):
                    return url
    except (OSError, sqlite3.Error) as e:
        # It happens while the browser is writing. The caller tries again.
        log.info("the browser's history could not be read: %r", e)
    return ""


def _chromium(path: Path, title: str) -> str:
    wal = path.with_name(path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        with tempfile.TemporaryDirectory(prefix="recallos-") as tmp:
            return _query(_copy(path, tmp).as_uri(), title)
    # The browser keeps the file locked. "immutable" reads it all the same, without a copy: a
    # history can have 100 MB, and this happens for each new page.
    return _query(path.as_uri() + "?mode=ro&immutable=1", title)


def _query(uri: str, title: str) -> str:
    with closing(sqlite3.connect(uri, uri=True)) as con:
        row = con.execute("SELECT url FROM urls WHERE title = ? ORDER BY last_visit_time DESC"
                          " LIMIT 1", (title,)).fetchone()
    return row[0] if row else ""


def _copy(path: Path, folder: str) -> Path:
    copy = Path(folder) / "history.db"
    shutil.copyfile(path, copy)
    for extra in ("-wal", "-journal"):
        side = path.with_name(path.name + extra)
        if side.exists():
            shutil.copyfile(side, f"{copy}{extra}")
    return copy


_firefox_pages: dict[Path, tuple[float, dict[str, str]]] = {}  # file -> (read at, title -> URL)


def _firefox(path: Path, title: str) -> str:
    """Firefox keeps new pages in a second file, which can only be read with a copy of both.

    So all pages of the last days are read at once, and a missing one is looked for again only
    after a while.
    """
    read_at, pages = _firefox_pages.get(path, (0.0, {}))
    if title not in pages and time.time() - read_at > 45:
        with tempfile.TemporaryDirectory(prefix="recallos-") as tmp, \
                closing(sqlite3.connect(_copy(path, tmp))) as con:
            pages = dict(con.execute(
                "SELECT title, url FROM moz_places WHERE title != '' AND last_visit_date > ?"
                " ORDER BY last_visit_date", ((time.time() - 3 * 86400) * 1e6,)))
        _firefox_pages[path] = time.time(), pages
    return pages.get(title, "")


def from_text(text: str) -> str:
    """Best guess at the address bar from OCR text. May contain misread characters."""
    for line in text.splitlines()[:8]:
        for match in _URL.finditer(line):
            url = match.group()
            if "/" in url:
                return url if url.lower().startswith("http") else "https://" + url
    return ""
