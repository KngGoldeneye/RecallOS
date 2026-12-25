"""End-to-end check with three monitors of different size and scaling on a real Windows desktop.

Run by the CI workflow, which adds two virtual monitors first. It changes the display settings and
force-closes Chrome, Edge and Notepad, so do not run it on a desktop in use.
"""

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

SMALL = "<p style='font:12px Segoe UI'>Invoice 10471 from Marlow Printing, due Thursday</p>"
PAGES.update({
    "trip": "<title>Trip details</title><h2>Trip</h2><p>Leave from Gate B12, seat 21A.</p>" + SMALL,
    "secret": "<title>Surprise gift</title><body style='background:#fff'>"
              + "<h1>zanzibar zanzibar zanzibar</h1>" * 12,
    "table": "<title>Timetable</title><h2>Timetable</h2>"
             "<p>Train R47 leaves Platform 9 at 18:52.</p>" + SMALL,
})

MAIN, LEFT, RIGHT = r"\\.\DISPLAY1", r"\\.\DISPLAY2", r"\\.\DISPLAY3"
place_monitor(LEFT, -1920, -200, 1920, 1080)
place_monitor(RIGHT, 1024, 100, 2560, 1440)
print("applied:", user32.ChangeDisplaySettingsExW(None, None, None, 0, None))
time.sleep(3)
set_scaling(RIGHT, 150)
time.sleep(3)
print("monitors:", monitors())
check("the desktop is as wanted", monitors() == [
    (-1920, -200, 0, 880, 100), (0, 0, 1024, 768, 100), (1024, 100, 3584, 1540, 150)], monitors())

document = root / "shopping-list.txt"
document.write_text("Buy oranges and cinnamon")
subprocess.Popen([*edge, "--inprivate", url + "secret"])
move("Surprise gift", 700, 300, 1300, 700)  # half on the main monitor, half on the scaled one
other = root / "travel-plan.txt"
other.write_text("Night train to Vienna")
subprocess.Popen(["notepad.exe", str(other)])
move("travel-plan", -500, 200, 460, 300)
# On top of the console window of the CI machine, which is full of text.
subprocess.Popen(["notepad.exe", str(document)])
move("shopping-list", 20, 40, 560, 300)

check("starts", recallos("start").returncode == 0)
subprocess.Popen([*chrome, url + "trip"])
move("Trip details", -1800, -100, 900, 700)
time.sleep(8)
first = {"private": frame("Surprise gift"), "active": frame("Trip details"),
         "origin": (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77))}

# Change the scaling while recording, and cover part of the private window.
set_scaling(LEFT, 125)
time.sleep(3)
print("monitors:", monitors())
check("the scaling changed", (-1920, -200, 0, 880, 125) in monitors(), monitors())
check("test windows do not cover each other",
      frame("Trip details")[2] < frame("travel-plan")[0],
      (frame("Trip details"), frame("travel-plan")))
subprocess.Popen([*chrome, url + "table"])
move("Timetable", 1500, 500, 1400, 900)
time.sleep(8)
second = {"private": frame("Surprise gift"), "active": frame("Timetable"),
          "origin": first["origin"]}
began = time.time()
time.sleep(20)  # browsers save their history with a delay
check("everything is read", wait(lambda: "0 for OCR" in recallos("status").stdout, 100))
print(f"reading took {time.time() - began:.0f} s at most")
recallos("stop")
print((home / "daemon.log").read_text(encoding="utf-8"))
close_programs()

rows = captures()
for r in rows:
    print({k: r.get(k) for k in ("id", "title", "url", "areas", "front_chars")}, "\n   ",
          r["text"].replace("\n", " | ")[:900])

for label, title, places, codes in (
    ("first", "Trip details", first, "Gate B12, seat 21A"),
    ("second", "Timetable", second, "Train R47 leaves Platform 9 at 18:52"),
):
    mine = [r for r in rows if r["title"].startswith(title)]
    check(f"{label}: is captured with its URL", mine and mine[-1]["url"].startswith(url), rows)
    if not mine:
        continue
    text = " ".join(mine[-1]["text"].split())
    check(f"{label}: codes are read", codes in text, text)
    check(f"{label}: small text is read",
          "Invoice 10471 from Marlow Printing, due Thursday" in text, text)
    check(f"{label}: other windows are read", "Night train to Vienna" in text, text)
    check(f"{label}: active window comes first",
          text.find(codes) < text.find("Night train"), text)
    path = home / "shots" / mine[-1]["shot"]
    with Image.open(path) as image:
        print("screenshot", image.size, path.stat().st_size // 1000, "kB")
        shift = places["origin"] * 2
        private, active = (tuple(v - s for v, s in zip(places[k], shift, strict=True))
                           for k in ("private", "active"))
        dark = dark_share(image, private, [active])
        check(f"{label}: private window is black to its edges", dark > 0.999, dark)
        check(f"{label}: active window is not black", dark_share(image, active) < 0.5,
              dark_share(image, active))
first_row = " ".join(rows[0]["text"].split())
check("active window is read although it overlaps another",
      rows[0]["title"].startswith("shopping-list") and "Buy oranges and cinnamon" in first_row,
      first_row)
check("no private text anywhere", not any(
    "zanzibar" in r["text"].lower() or "Surprise" in r["title"] for r in rows), rows)
sys.exit(1 if failures else 0)
