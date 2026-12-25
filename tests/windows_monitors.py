"""End-to-end check with three monitors of different size and scaling on a real Windows desktop.

Run by the CI workflow, which adds two virtual monitors first. It changes the display settings and
force-closes Chrome, Edge and Notepad, so do not run it on a desktop in use.
"""

import ctypes
import http.server
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from ctypes import wintypes
from pathlib import Path

from PIL import Image

user32, dwmapi, shcore = (ctypes.WinDLL(n) for n in ("user32", "dwmapi", "shcore"))
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # real pixels
root = Path(tempfile.mkdtemp()).resolve()
home = root / "home"
os.environ["RECALLOS_HOME"] = str(home)
os.environ["PYTHONIOENCODING"] = "utf-8"
sys.stdout.reconfigure(encoding="utf-8")
failures = []


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}", flush=True)
    if not ok:
        failures.append(name)
        print(f"::error title={name}::{str(detail)[:900]!r}", flush=True)


def wait(condition, seconds):
    for _ in range(seconds):
        if condition():
            return True
        time.sleep(1)
    return False


# --- display settings ---

class DevMode(ctypes.Structure):
    _fields_ = [
        ("name", wintypes.WCHAR * 32), ("spec", wintypes.WORD), ("driver", wintypes.WORD),
        ("size", wintypes.WORD), ("extra", wintypes.WORD), ("fields", wintypes.DWORD),
        ("x", wintypes.LONG), ("y", wintypes.LONG), ("orientation", wintypes.DWORD),
        ("fixed", wintypes.DWORD), ("color", wintypes.SHORT), ("duplex", wintypes.SHORT),
        ("yres", wintypes.SHORT), ("tt", wintypes.SHORT), ("collate", wintypes.SHORT),
        ("form", wintypes.WCHAR * 32), ("logpixels", wintypes.WORD), ("bits", wintypes.DWORD),
        ("width", wintypes.DWORD), ("height", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("frequency", wintypes.DWORD), ("rest", wintypes.DWORD * 8)]


def place_monitor(device, x, y, width, height):
    mode = DevMode()
    mode.size = ctypes.sizeof(mode)
    sizes, i = set(), 0
    while user32.EnumDisplaySettingsW(device, i, ctypes.byref(mode)):
        sizes.add((mode.width, mode.height))
        i += 1
    if (width, height) not in sizes:
        print(f"{device} has no {width}x{height}, only {sorted(sizes)}")
    user32.EnumDisplaySettingsW(device, -1, ctypes.byref(mode))
    mode.x, mode.y, mode.width, mode.height = x, y, width, height
    mode.fields = 0x20 | 0x80000 | 0x100000  # position, width, height
    # 1 = save, 0x10000000 = apply later together with the others
    result = user32.ChangeDisplaySettingsExW(
        device, ctypes.byref(mode), None, 0x10000001, None)
    print(device, (x, y, width, height), "result", result)


class Luid(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]


class Header(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("size", wintypes.UINT), ("adapter", Luid),
                ("id", wintypes.UINT)]


class SourceName(ctypes.Structure):
    _fields_ = [("header", Header), ("name", wintypes.WCHAR * 32)]


class GetScale(ctypes.Structure):
    _fields_ = [("header", Header), ("min", ctypes.c_int), ("cur", ctypes.c_int),
                ("max", ctypes.c_int)]


class SetScale(ctypes.Structure):
    _fields_ = [("header", Header), ("rel", ctypes.c_int)]


STEPS = [100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500]


def set_scaling(device, percent):
    """What the Settings app does; there is no documented call for it."""
    paths, modes = wintypes.UINT(), wintypes.UINT()
    user32.GetDisplayConfigBufferSizes(2, ctypes.byref(paths), ctypes.byref(modes))
    path_buffer = ctypes.create_string_buffer(72 * paths.value)
    mode_buffer = ctypes.create_string_buffer(64 * modes.value)
    user32.QueryDisplayConfig(2, ctypes.byref(paths), path_buffer, ctypes.byref(modes),
                              mode_buffer, None)
    for i in range(paths.value):
        adapter = Luid.from_buffer_copy(path_buffer, 72 * i)
        source = wintypes.UINT.from_buffer_copy(path_buffer, 72 * i + 8).value

        def request(kind, number, adapter=adapter, source=source):
            r = kind()
            r.header = Header(number, ctypes.sizeof(kind), adapter, source)
            return r

        name = request(SourceName, 1)
        user32.DisplayConfigGetDeviceInfo(ctypes.byref(name))
        if name.name != device:
            continue
        now = request(GetScale, -3)
        user32.DisplayConfigGetDeviceInfo(ctypes.byref(now))
        change = request(SetScale, -4)
        change.rel = STEPS.index(percent) + now.min  # counted from the recommended step
        print(device, f"scaling {percent}%", "result",
              user32.DisplayConfigSetDeviceInfo(ctypes.byref(change)))
        return
    print(device, "is not active")


def monitors():
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def visit(monitor, _, rect, __):
        x, y = wintypes.UINT(), wintypes.UINT()
        shcore.GetDpiForMonitor(wintypes.HMONITOR(monitor), 0, ctypes.byref(x), ctypes.byref(y))
        r = rect.contents
        found.append((r.left, r.top, r.right, r.bottom, round(x.value / 0.96)))
        return True

    user32.EnumDisplayMonitors(None, None, visit, 0)
    return sorted(found)


# --- windows ---

def find(title):
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(window, _):
        text = ctypes.create_unicode_buffer(300)
        user32.GetWindowTextW(wintypes.HWND(window), text, 300)
        if text.value.startswith(title) and user32.IsWindowVisible(wintypes.HWND(window)):
            found.append(window)
        return True

    user32.EnumWindows(visit, 0)
    return wintypes.HWND(found[0]) if found else None


def frame(title):
    rect = wintypes.RECT()
    dwmapi.DwmGetWindowAttribute(find(title), 9, ctypes.byref(rect), 16)
    return rect.left, rect.top, rect.right, rect.bottom


def move(title, x, y, width, height):
    if not wait(lambda: find(title), 30):
        raise SystemExit(f"{title} did not open")
    time.sleep(1)
    for _ in range(3):  # programs resize themselves when the scaling changes under them
        # 0x14 = keep the order of windows, do not activate
        user32.SetWindowPos(find(title), None, x, y, width, height, 0x14)
        time.sleep(0.5)
    print(f"{title}: {frame(title)}")


def recallos(*args):
    done = subprocess.run([sys.executable, "-m", "recallos", *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=90)
    print(f"$ recallos {' '.join(args)}\n{done.stdout}{done.stderr}", flush=True)
    return done


SMALL = "<p style='font:12px Segoe UI'>Invoice 10471 from Marlow Printing, due Thursday</p>"
PAGES = {
    "trip": "<title>Trip details</title><h2>Trip</h2><p>Leave from Gate B12, seat 21A.</p>" + SMALL,
    "secret": "<title>Surprise gift</title><body style='background:#fff'>"
              + "<h1>zanzibar zanzibar zanzibar</h1>" * 12,
    "table": "<title>Timetable</title><h2>Timetable</h2>"
             "<p>Train R47 leaves Platform 9 at 18:52.</p>" + SMALL,
}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        page = PAGES.get(self.path.strip("/"), "")
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(page.encode())

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # the browser was closed


server = Server(("127.0.0.1", 8123), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = "http://127.0.0.1:8123/"
quiet = ["--no-first-run", "--no-default-browser-check", "--new-window"]
chrome = [os.environ["ProgramFiles"] + r"\Google\Chrome\Application\chrome.exe", *quiet]
edge = [os.environ["ProgramFiles(x86)"] + r"\Microsoft\Edge\Application\msedge.exe", *quiet]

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
move("Trip details", -1800, -100, 1000, 700)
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
check("everything is read", wait(lambda: "0 for OCR" in recallos("status").stdout, 60))
print(f"reading took {time.time() - began:.0f} s at most")
recallos("stop")
print((home / "daemon.log").read_text(encoding="utf-8"))
for name in ("chrome", "msedge", "notepad"):
    subprocess.run(["taskkill", "/F", "/IM", f"{name}.exe"], capture_output=True)

with closing(sqlite3.connect(home / "recall.db")) as con:
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("SELECT * FROM captures ORDER BY id")]
for r in rows:
    print({k: r.get(k) for k in ("id", "title", "url", "areas", "front_chars")}, "\n   ",
          r["text"].replace("\n", " | ")[:900])


def dark_share(image, box, holes=()):
    """The share of a box that is black, leaving out the holes."""
    grey = image.convert("L").crop(box)
    for hole in holes:
        grey.paste(0, tuple(v - box[i % 2] for i, v in enumerate(hole)))
    return sum(grey.histogram()[:24]) / (grey.width * grey.height)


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
