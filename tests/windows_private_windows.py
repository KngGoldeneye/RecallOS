"""End-to-end check of private windows and pop-ups with real browsers on a real Windows desktop.

Private pages are bright magenta, so a single patch of it in any screenshot is a leak. The same page
is first visited normally: then its title and the browser's history say nothing about privacy.

Run by the CI workflow. It force-closes Chrome, Edge, Firefox and Notepad, so do not run it on a
desktop in use.
"""

import os
import subprocess
import sys
import time

from PIL import Image
from windows_tools import (
    PAGES,
    captures,
    check,
    chrome,
    close_programs,
    edge,
    failures,
    find,
    home,
    move,
    press,
    recallos,
    root,
    url,
    wait,
)

from recallos import context

# The page is the same, with the same title, in both windows. Only the private one has a "?".
PAGE = """<title>{title}</title><body style='background:#dfd'><h1>Opening hours</h1>
<p>Open Tuesday to Sunday</p><script>
if (location.search) document.body.style.background = '#f0f'
if (location.search == '?ask') setTimeout(() => alert('Please confirm'), 1500)</script>"""
firefox = [os.environ["ProgramFiles"] + r"\Mozilla Firefox\firefox.exe"]
for name in ("SkipTermsOfUse", "DontCheckDefaultBrowser"):  # no welcome screens
    subprocess.run(["reg", "add", r"HKLM\Software\Policies\Mozilla\Firefox", "/v", name, "/t",
                    "REG_DWORD", "/d", "1", "/f"], capture_output=True)
BROWSERS = [
    ("chrome", [*chrome], ["--incognito"]),
    ("edge", [*edge], ["--inprivate"]),
    ("firefox", [*firefox], ["-private-window"]),
]
for name, *_ in BROWSERS:
    PAGES[name] = PAGE.format(title=f"Museum {name}")
    PAGES[f"app-{name}"] = f"<title>App {name}</title><h1>Unread messages</h1>"


def in_front(title):
    return wait(lambda: context.current().title.startswith(title), 25)


def note(name, x, y, width, height):
    path = root / f"{name}.txt"
    path.write_text("Buy oranges and cinnamon")
    subprocess.Popen(["notepad.exe", str(path)])
    move(name, x, y, width, height)


def magenta(path):
    """How many pixels have the colour of the private pages."""
    with Image.open(path) as image:
        r, g, b = (c.point(lambda v, low=low: 255 * (v < 90 if low else v > 200))
                   for c, low in zip(image.convert("RGB").split(), (False, True, False),
                                     strict=True))
        both = Image.composite(r, Image.new("L", r.size), g)
        return Image.composite(both, Image.new("L", r.size), b).histogram()[255]


check("starts", recallos("start").returncode == 0)
for name, command, private in BROWSERS:
    title, page = f"Museum {name}", url + name
    # --- a normal window, with a pop-up ---
    subprocess.Popen([*command, page])
    check(f"{name}: normal window opens", in_front(title), context.current())
    time.sleep(6)
    press("ctrl", "s", pause=1)
    check(f"{name}: dialog opens", wait(lambda: find("Save As"), 30))
    time.sleep(6)
    print("save as, normal:", context.current(), flush=True)
    check(f"{name}: normal window is not taken for private",
          not context.current().private, context.current())
    press("esc")
    # --- it stays readable behind another program ---
    note(f"front-{name}", 560, 420, 420, 240)
    time.sleep(6)
    if private != ["-private-window"]:
        # --- a page that never reaches the history, and one without the browser's name ---
        subprocess.Popen(command)
        check(f"{name}: empty tab opens", in_front("New"), context.current())
        time.sleep(5)
        subprocess.Popen([command[0], f"--app={url}app-{name}"])
        check(f"{name}: web app opens", in_front(f"App {name}"), context.current())
        check(f"{name}: web app is not taken for private", context.current().normal,
              context.current())
        time.sleep(5)
    time.sleep(12)  # the browser saves its history, so that it knows this page
    # --- the same page in a private window, with all kinds of pop-ups ---
    subprocess.Popen([*command, *private, page + "?private"])
    time.sleep(8)
    check(f"{name}: private window is recognised",
          in_front(title) and context.current().private, context.current())
    time.sleep(4)  # until now, the window before it may have been saved once more
    before = max(r["id"] for r in captures())
    for what, keys in (("save as", ("ctrl", "s")), ("find", ("ctrl", "f")),
                       ("print", ("ctrl", "p")), ("menu", ("alt", "f"))):
        press(*keys, pause=5)
        now = context.current()
        print(f"{what}, private:", now, flush=True)
        check(f"{name}: {what} belongs to the private window",
              now.private or not now.title, now)
        press("esc")
        press("esc", pause=1)
    if private != ["-private-window"]:
        subprocess.Popen([command[0], *private, f"--app={page}?private"])
        time.sleep(7)
        now = context.current()
        check(f"{name}: private web app is recognised", now.private, now)
    subprocess.Popen([*command, *private, page + "?ask"])
    time.sleep(9)
    now = context.current()
    print("alert, private:", now, flush=True)
    check(f"{name}: message belongs to the private window", now.private or now.unclear, now)
    press("esc")
    check(f"{name}: nothing was saved meanwhile", captures()[-1]["id"] <= before,
          [(r["id"], r["title"]) for r in captures() if r["id"] > before])
    # --- a normal program in front of it ---
    note(f"list-{name}", 350, 250, 420, 260)
    time.sleep(6)
    # --- its own dialog ---
    press("ctrl", "shift", "s", pause=6)
    print("save as, notepad:", context.current(), flush=True)
    check(f"{name}: dialog belongs to the document",
          context.current().title.startswith(f"list-{name}"), context.current())
    close_programs()
    time.sleep(3)

wait(lambda: " 0 for OCR" in recallos("status").stdout, 110)
recallos("stop")
log = (home / "daemon.log").read_text(encoding="utf-8")
print(log)
check("no errors in the log", "ERROR" not in log and "Traceback" not in log, log)
rows = captures()
leaks = {}
for r in rows:
    count = magenta(home / "shots" / r["shot"])
    print(r["id"], r["title"], r["url"], count, r["text"].replace("\n", " | ")[:160])
    if count:
        leaks[r["id"]] = (r["title"], count)
check("no private page in any screenshot", not leaks, leaks)
for name, *_ in BROWSERS:
    mine = [r for r in rows if r["title"].startswith(f"Museum {name}")]
    check(f"{name}: normal page is kept with its URL",
          any(r["url"] == url + name for r in mine), [(r["title"], r["url"]) for r in mine])
    check(f"{name}: its pop-up is kept under the page's title",
          any("Save As" in r["text"] or "File name" in r["text"] for r in mine),
          [r["text"] for r in mine])
    check(f"{name}: normal page is readable behind a program", any(
        r["title"].startswith(f"front-{name}") and "Opening hours" in r["text"] for r in rows),
        [r["text"] for r in rows if r["title"].startswith(f"front-{name}")])
    if name != "firefox":
        check(f"{name}: web app is kept", any(
            r["title"] == f"App {name}" and "Unread messages" in r["text"]
            and r["url"].endswith(f"/app-{name}") for r in rows),
            [(r["title"], r["url"], r["text"]) for r in rows if "App" in r["title"]])
        check(f"{name}: page without history is kept",
              any(r["title"].lower().startswith("new tab") for r in rows))
    check(f"{name}: private address is not kept", not any("?" in r["url"] for r in rows),
          [r["url"] for r in rows])
    check(f"{name}: program in front of it is kept",
          any(r["title"].startswith(f"list-{name}") and "oranges" in r["text"] for r in rows))
sys.exit(1 if failures else 0)
