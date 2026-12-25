"""What the checks on a real Windows desktop share: display settings, windows and web pages."""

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

user32, dwmapi, shcore = (ctypes.WinDLL(n) for n in ("user32", "dwmapi", "shcore"))
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # real pixels
root = Path(tempfile.mkdtemp()).resolve()
home = root / "home"
os.environ["RECALLOS_HOME"] = str(home)
# RECALLOS_EXE: check the packaged program instead of the Python package.
RECALLOS = [os.environ["RECALLOS_EXE"]] if os.environ.get("RECALLOS_EXE") else [
    sys.executable, "-m", "recallos"]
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
    done = subprocess.run([*RECALLOS, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=90)
    print(f"$ recallos {' '.join(args)}\n{done.stdout}{done.stderr}", flush=True)
    return done


PAGES = {}  # name -> HTML, filled in by the check


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        page = PAGES.get(self.path.strip("/").split("?")[0], "")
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

def dark_share(image, box, holes=()):
    """The share of a box that is black, leaving out the holes."""
    grey = image.convert("L").crop(box)
    for hole in holes:
        grey.paste(0, tuple(v - box[i % 2] for i, v in enumerate(hole)))
    return sum(grey.histogram()[:24]) / (grey.width * grey.height)


KEYS = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "esc": 0x1B}


def press(*keys, pause=2.5):
    """Press keys together, as in press("ctrl", "s"), and wait for what they open."""
    codes = [KEYS.get(k) or ord(k.upper()) for k in keys]
    for code in codes:
        user32.keybd_event(code, 0, 0, 0)
    for code in reversed(codes):
        user32.keybd_event(code, 0, 2, 0)
    time.sleep(pause)


def captures():
    with closing(sqlite3.connect(home / "recall.db")) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute("SELECT * FROM captures ORDER BY id")]


def close_programs():
    for name in ("chrome", "msedge", "firefox", "notepad"):
        subprocess.run(["taskkill", "/F", "/IM", f"{name}.exe"], capture_output=True)
