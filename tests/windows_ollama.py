"""End-to-end check of the model features on a real Windows desktop with a real Ollama.

Run by the "ollama" CI workflow. It opens and force-closes Chrome, Edge and Notepad, so do not run
it on a desktop in use.
"""

import http.server
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

root = Path(tempfile.mkdtemp()).resolve()
home = root / "home"
os.environ["RECALLOS_HOME"] = str(home)
# RECALLOS_EXE: check the packaged program instead of the Python package.
RECALLOS = [os.environ["RECALLOS_EXE"]] if os.environ.get("RECALLOS_EXE") else [
    sys.executable, "-m", "recallos"]
os.environ["PYTHONIOENCODING"] = "utf-8"  # for the recallos commands started below
sys.stdout.reconfigure(encoding="utf-8")

from recallos import context  # noqa: E402

ART = """<svg width="900" height="520"><rect width="900" height="330" fill="skyblue"/>
<rect y="330" width="900" height="190" fill="green"/><circle cx="750" cy="90" r="60" fill="yellow"/>
<rect x="250" y="200" width="220" height="180" fill="firebrick"/>
<polygon points="230,200 360,90 490,200" fill="brown"/></svg>"""
PAGES = {
    "audio": ("GitHub - harmonia/wavekit: Real-time DSP toolkit for Rust",
              "Low-latency filters, resampling, pitch detection and noise suppression for"
              " microphones and synthesizers."),
    "recipe": ("Weeknight mushroom risotto",
               "Serves four. You need 320 g arborio rice, 400 g chestnut mushrooms, 1 litre"
               " vegetable stock and 60 g parmesan."),
    "flight": ("Booking confirmed",
               "Your trip to Lisbon. Booking reference QX7RTM. Departure 14 March 09:35 from"
               " Gate B12, seat 21A."),
    "art": ("Gallery", ART),
}
visits, failures = [], []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        name = self.path.strip("/").removesuffix(".html")
        visits.append(name)
        title, body = PAGES.get(name, ("", ""))
        self.send_response(200 if title else 404)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(f"<title>{title}</title><h2>{title}</h2><p>{body}</p>".encode())

    def log_message(self, *args):
        pass


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}", flush=True)
    if not ok:
        failures.append(name)
        print(f"::error title={name}::{str(detail)[:900]!r}", flush=True)


def recallos(*args):
    began = time.time()
    done = subprocess.run([*RECALLOS, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300)
    print(f"$ recallos {' '.join(args)}   ({time.time() - began:.0f} s)\n"
          f"{done.stdout}{done.stderr}", flush=True)
    return done


def wait(condition, seconds):
    for _ in range(seconds):
        if condition():
            return True
        time.sleep(1)
    return False


def rows(sql):
    with closing(sqlite3.connect(home / "recall.db")) as con:
        return con.execute(sql).fetchall()


def close_programs():
    for name in ("chrome", "msedge", "notepad"):
        subprocess.run(["taskkill", "/F", "/IM", f"{name}.exe"], capture_output=True)


def in_front(title):
    return lambda: context.current().title.startswith(title)


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # the browser was closed


server = Server(("127.0.0.1", 8123), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = "http://127.0.0.1:8123/"
chrome = Path(os.environ["ProgramFiles"], "Google/Chrome/Application/chrome.exe")
document = root / "packing-list.txt"
document.write_text("Tent, sleeping bag, torch and a warm jumper")

check("doctor is happy", "Everything is ready" in recallos("doctor").stdout)
check("starts", recallos("start").returncode == 0)
for name, (title, _) in PAGES.items():
    subprocess.Popen([chrome, "--no-first-run", "--no-default-browser-check",
                      "--window-size=1000,700", f"{url}{name}.html"])
    check(f"{name} is shown", wait(in_front(title), 30), context.current())
    time.sleep(7)
subprocess.Popen(["notepad.exe", str(document)])
check("document is shown", wait(in_front("packing-list"), 20), context.current())
time.sleep(25)  # browsers save their history with a delay

began = time.time()
check("everything is embedded", wait(
    lambda: not rows("SELECT 1 FROM captures WHERE stage < 2"), 400), recallos("status").stdout)
print(f"embedding took {time.time() - began:.0f} s more")
PICTURE = "SELECT 1 FROM captures WHERE title LIKE 'Gallery%' AND description LIKE '%house%'"
check("a picture is described", wait(lambda: rows(PICTURE), 900))
print(f"descriptions took {time.time() - began:.0f} s")
for row in rows("SELECT id, title, url, length(text), stage, description FROM captures"):
    print(row)
text = " ".join(r[0] for r in rows("SELECT text FROM captures WHERE title LIKE 'Booking%'"))
check("codes are read correctly", "Gate B12, seat 21A" in " ".join(text.split()), text)
recallos("stop")
print((home / "daemon.log").read_text(encoding="utf-8"))
close_programs()

out = recallos("search", "-n", "1", "something", "to", "cook", "for", "dinner")
check("search by meaning", url + "recipe.html" in out.stdout, out)
check("search uses the vectors", "keyword search only" not in out.stderr, out.stderr)
out = recallos("search", "-n", "1", "picture of a house and a sun")
check("search finds the picture", url + "art.html" in out.stdout, out)

visits.clear()
out = recallos("ask", "--open",
               "What was that GitHub repo I looked at today about audio processing?")
answer = out.stdout.split("\n\n")[0]
check("answer names the repo", "wavekit" in answer.lower(), out)
check("answer's page is reopened", wait(lambda: "audio" in visits, 40), visits)
close_programs()

out = recallos("ask", "When does my plane leave and which seat do I have?")
answer = out.stdout.split("\n\n")[0]
check("answer has the time and seat", "09:35" in answer and "21A" in answer, out)
listed = [line.strip() for line in out.stdout.split("Sources")[-1].splitlines() if "http" in line]
check("answer has the right source first", listed[:1] == [url + "flight.html"], out)
out = recallos("ask", "What is the phone number of my dentist?")
check("no invented answer", "Sources (" not in out.stdout, out)

out = recallos("search", "--open", "sleeping bag")
check("file is reopened", wait(in_front("packing-list"), 30), (out, context.current()))
close_programs()
sys.exit(1 if failures else 0)
