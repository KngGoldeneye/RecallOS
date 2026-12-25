"""End-to-end check of 4K, and of monitors that come and go, on a real Windows desktop.

Run by the CI workflow. DISPLAY_TOOL is the deviceinstaller64.exe of the virtual monitor driver. The
check changes the display settings and force-closes Chrome, Edge and Notepad, so do not run it on a
desktop in use.
"""

import json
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
    dark_share,
    edge,
    failures,
    find,
    frame,
    home,
    monitors,
    move,
    place_monitor,
    recallos,
    root,
    set_scaling,
    url,
    user32,
    wait,
)

from recallos import daemon, ocr

WORDS = ("quarterly invoice from Marlow Printing covers train platform nine review budget garden"
         " window coffee ladder museum bridge winter paper kettle river orange summer").split()
DENSE = "".join(f"<p>{' '.join(WORDS[(i * 5 + j) % len(WORDS)] for j in range(40))}.</p>"
                for i in range(150))
PAGES.update({
    "dense": "<title>Dense page</title><body style='font:13px Segoe UI;columns:4'>"
             "<p>Leave from Gate B12, seat 21A.</p>" + DENSE,
    "trip": "<title>Trip details</title><h2>Trip</h2>"
            # below Chrome's bubble
            "<p style='margin-top:260px'>Leave from Gate B12, seat 21A.</p>",
    "after": "<title>After unplugging</title><h2>Alone</h2><p>Locker 4F opens with 7731.</p>",
    "again": "<title>Plugged in again</title><h2>Back</h2><p>Train R47 leaves at 18:52.</p>",
    "secret": "<title>Surprise gift</title>" + "<h1>zanzibar zanzibar zanzibar</h1>" * 12,
})
SECOND = r"\\.\DISPLAY2"


def plug(on):
    done = subprocess.run([os.environ["DISPLAY_TOOL"], "enableidd", "1" if on else "0"],
                          capture_output=True, text=True,
                          cwd=os.path.dirname(os.environ["DISPLAY_TOOL"]))
    print("plug in" if on else "unplug", done.returncode, flush=True)
    return wait(lambda: len(monitors()) == (2 if on else 1), 20)


def second_monitor(x, y, width, height, percent):
    place_monitor(SECOND, x, y, width, height)
    user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
    time.sleep(2)
    set_scaling(SECOND, percent)
    time.sleep(3)
    print("monitors:", monitors(), flush=True)
    return (x, y, x + width, y + height, percent) in monitors()


def last(title):
    rows = [r for r in captures() if r["title"].startswith(title)]
    return rows[-1] if rows else {"text": "", "areas": "[]", "shot": ""}


def text_of(title):
    return " ".join(last(title)["text"].split())


# --- 4K: is it sharp enough to read, and how long does it take? ---
subprocess.Popen([*chrome, url + "dense"])
move("Dense page", 0, 0, 900, 700)
for percent in (100, 150, 200):
    check(f"4K at {percent}% is set", second_monitor(1024, 0, 3840, 2160, percent), monitors())
    move("Dense page", 1024, 0, 3840, 2100)
    time.sleep(3)
    shot = daemon.grab()
    area = daemon.front_area(shot, frame("Dense page"))
    check(f"4K at {percent}%: scaling is known", area and area[4] == percent / 100, area)
    began = time.time()
    text = " ".join(ocr.read(shot.image.crop(area[:4]), scale=area[4]).split())
    words = [w.strip(".,") for w in text.split()]
    right = sum(w in WORDS for w in words)
    print(f"4K at {percent}%: {time.time() - began:.0f} s, {len(words)} words, {right} right,"
          f" picture {shot.image.size}", flush=True)
    check(f"4K at {percent}%: text is read", right > 0.95 * len(words) and len(words) > 1000,
          text[:600])
    check(f"4K at {percent}%: codes are read", "Gate B12, seat 21A" in text, text[:300])
close_programs()
# Chrome now shows its "Restore pages?" bubble, a window of its own that takes the focus.

# --- unplug the monitor that the active window is on, while recording ---
second_monitor(1024, 0, 3840, 2160, 150)
check("starts", recallos("start").returncode == 0)
subprocess.Popen([*edge, "--inprivate", url + "secret"])
move("Surprise gift", 3000, 200, 1500, 900)
subprocess.Popen([*chrome, url + "trip"])
move("Trip details", 1200, 100, 1500, 900)
time.sleep(9)
check("unplugged", plug(False), monitors())
time.sleep(7)
user32.ShowWindow(find("Surprise gift"), 4)  # Windows minimised it; 4 = show, do not activate
move("Surprise gift", 200, 150, 780, 550)
print("after unplugging:", frame("Trip details"), frame("Surprise gift"), flush=True)
subprocess.Popen([*chrome, url + "after"])
move("After unplugging", 30, 30, 700, 500)
time.sleep(8)
places = frame("Surprise gift"), frame("After unplugging")
print("private and active:", places)

# --- plug it in again, left of the main one, so that the picture starts elsewhere ---
check("plugged in", plug(True), monitors())
check("4K left of the main monitor", second_monitor(-3840, 0, 3840, 2160, 200), monitors())
subprocess.Popen([*chrome, url + "again"])
move("Plugged in again", -3600, 100, 1800, 1200)
time.sleep(9)

# --- a loose cable ---
for _ in range(3):
    plug(False)
    time.sleep(1)
    plug(True)
    time.sleep(1)
document = root / "still-alive.txt"
document.write_text("Buy oranges and cinnamon")
subprocess.Popen(["notepad.exe", str(document)])
check("last window opens", wait(lambda: find("still-alive"), 30))
time.sleep(20)  # browsers save their history with a delay

check("still recording", "recording" in recallos("status").stdout)
check("everything is read", wait(
    lambda: not [r for r in captures() if r["stage"] == 0], 120), recallos("status").stdout)
recallos("stop")
log = (home / "daemon.log").read_text(encoding="utf-8")
print(log)
check("no errors in the log", "ERROR" not in log and "Traceback" not in log, log)
close_programs()
for r in captures():
    with Image.open(home / "shots" / r["shot"]) as image:
        print(r["id"], "all black" if image.convert("L").getextrema()[1] < 8 else "", r["url"])
    print("  ", r["title"], [a[:5] for a in json.loads(r["areas"])],
          r["text"].replace("\n", " | ")[:250])

trips = [r["text"] for r in captures() if r["title"].startswith("Trip details")]
check("before: 4K window is read", any("Gate B12, seat 21A" in t for t in trips), trips)
# A later picture, taken while the monitor was plugged in again, may show only the wallpaper.
texts = [r["text"] for r in captures() if r["title"].startswith("After unplugging")]
check("unplugged: window is read", any("Locker 4F opens with 7731" in t for t in texts), texts)
check("plugged in again: window is read", "Train R47 leaves at 18:52" in text_of("Plugged in"),
      text_of("Plugged in"))
check("loose cable: window is read", "Buy oranges and cinnamon" in text_of("still-alive"),
      text_of("still-alive"))
for title, count in (("Trip details", 2), ("After unplugging", 1), ("Plugged in", 2)):
    sizes = [len(json.loads(r["areas"])) - 1 for r in captures() if r["title"].startswith(title)]
    check(f"{title}: {count} monitor(s) in the picture", count in sizes, sizes)
alone = [r for r in captures() if r["title"].startswith("After unplugging")
         and len(json.loads(r["areas"])) == 2]  # the window and one monitor
check("picture of the monitor that is left", alone)
for alone in alone[-1:]:
    with Image.open(home / "shots" / alone["shot"]) as image:
        private, active = places
        dark = dark_share(image, private, [active])
        check("private window on the monitor that is left is black", dark > 0.999, dark)
check("pages behind a bubble keep their title",
      not any("Restore" in r["title"] for r in captures()), [r["title"] for r in captures()])
check("no private text anywhere", not any(
    "zanzibar" in r["text"].lower() or "Surprise" in r["title"] for r in captures()))
sys.exit(1 if failures else 0)
