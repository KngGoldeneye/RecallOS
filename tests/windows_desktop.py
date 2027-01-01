"""End-to-end check on a real Windows desktop with real programs. Run by the CI workflow.

It opens Chrome, Edge and Notepad and closes them again, so do not run it on a desktop in use.
"""

import functools
import http.server
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from pathlib import Path

PAGES = {
    "audio": ("wavekit: DSP toolkit", "Low-latency filters and pitch detection"),
    "secret": ("Surprise party", "zanzibar incognito"),
    "secret2": ("Surprise gift", "zanzibar inprivate"),
}
root = Path(tempfile.mkdtemp()).resolve()
os.environ["RECALLOS_HOME"] = str(root / "home")
sys.stdout.reconfigure(encoding="utf-8")  # OCR can find any character
# RECALLOS_EXE: check the packaged program instead of the Python package.
RECALLOS = [os.environ["RECALLOS_EXE"]] if os.environ.get("RECALLOS_EXE") else [
    sys.executable, "-m", "recallos"]
failures = []


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}", flush=True)
    if not ok:
        failures.append(name)
        # Shown on the run's summary page.
        print(f"::error title={name}::{str(detail)[:900]!r}", flush=True)


def recallos(*args):
    done = subprocess.run([*RECALLOS, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60)
    print(f"$ recallos {' '.join(args)}\n{done.stdout}{done.stderr}", flush=True)
    return done


def program(*parts):
    for base in ("ProgramFiles", "ProgramFiles(x86)"):
        path = Path(os.environ[base], *parts)
        if path.exists():
            return str(path)
    raise SystemExit(f"{parts} not found")


web = root / "web"
web.mkdir()
for name, (title, text) in PAGES.items():
    (web / f"{name}.html").write_text(f"<title>{title}</title><h1>{title}</h1><p>{text}</p>")
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=web)
server = http.server.ThreadingHTTPServer(("127.0.0.1", 8123), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()

document = root / "shopping-list.txt"
document.write_text("Buy oranges and cinnamon")
recent = root / "travel-plan.txt"
recent.write_text("Train to Vienna")
# What Windows does when a file is opened from a file dialog.
link = Path(os.environ["APPDATA"], "Microsoft/Windows/Recent/travel-plan.txt.lnk")
subprocess.run(["powershell", "-NoProfile", "-Command",
                "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L);"
                "$s.TargetPath=$env:T;$s.Save()"],
               env={**os.environ, "L": str(link), "T": str(recent)}, check=True)

from recallos import context  # noqa: E402

found = context._recent_file("travel-plan.txt - Notepad")
check("recent file is found", found == str(recent), (found, str(recent)))

recallos("doctor")
check("starts", recallos("start").returncode == 0)
chrome = program("Google", "Chrome", "Application", "chrome.exe")
edge = program("Microsoft", "Edge", "Application", "msedge.exe")
url = "http://127.0.0.1:8123/"
quiet = ["--no-first-run", "--no-default-browser-check", "--window-size=1000,700"]
for title, *command in (
    ["wavekit", chrome, *quiet, url + "audio.html"],
    ["Surprise party", chrome, *quiet, "--incognito", url + "secret.html"],
    ["Surprise gift", edge, *quiet, "--inprivate", url + "secret2.html"],
    ["shopping-list", "notepad.exe", str(document)],
):
    subprocess.Popen(command)
    for _ in range(20):
        time.sleep(1)
        now = context.current()
        if now.title.startswith(title):
            break
    print("front window:", now, flush=True)
    time.sleep(7)
check("runs", "recording" in recallos("status").stdout)
for _ in range(20):  # a page is looked up in the browser's history for about a minute
    time.sleep(6)
    if " 0 for OCR" in recallos("status").stdout:
        break
check("stops", recallos("stop").returncode == 0)

# Start at sign-in: run the registered command the way Windows does, from another folder.
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
check("autostart turns on", recallos("autostart", "on").returncode == 0)
with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
    line = winreg.QueryValueEx(key, "RecallOS")[0]
print(line)
subprocess.Popen(line, cwd=os.environ["SystemRoot"])
for _ in range(20):
    time.sleep(1)
    status = recallos("status").stdout
    if "recording" in status:
        break
check("sign-in command starts recording", "recording" in status and "sign-in on" in status, status)
check("stops again", recallos("stop").returncode == 0)
with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APPROVED) as key:
    winreg.SetValueEx(key, "RecallOS", 0, winreg.REG_BINARY, b"\3" + b"\0" * 11)
check("sees Task Manager's switch", "disabled in Task" in recallos("autostart").stdout)
recallos("autostart", "on")
check("on overrides it", "sign-in: on" in recallos("autostart").stdout)
recallos("autostart", "off")
check("autostart turns off", "sign-in: off" in recallos("autostart").stdout)

for name in ("chrome", "msedge", "notepad"):
    subprocess.run(["taskkill", "/F", "/IM", f"{name}.exe"], capture_output=True)
link.unlink()

home = root / "home"
print((home / "daemon.log").read_text())
con = sqlite3.connect(home / "recall.db")
con.row_factory = sqlite3.Row
rows = [dict(r) for r in con.execute(
    "SELECT id, app, title, url, url_source, file_path, stage, text, shot FROM captures")]
con.close()
for r in rows:
    print({**r, "text": r["text"][:300]})
page = [r for r in rows if r["url"] == url + "audio.html"]
check("page has its exact URL", any(r["url_source"] == "history" for r in page), rows)
check("page text is read", any("pitch detection" in r["text"] for r in page), page)
note = [r for r in rows if r["title"].endswith("Notepad")]
check("file has its exact path", any(r["file_path"] == str(document) for r in note), rows)
check("file text is read", any("buy oranges and cinnamon" in r["text"].lower() for r in note), note)
check("private windows are not kept",
      not any("zanzibar" in r["text"] or "Surprise" in r["title"] for r in rows), rows)
check("search works", url + "audio.html" in recallos("search", "pitch", "detection").stdout)
check("forget works", recallos("forget", "--all", "-y").returncode == 0)
check("screenshots are deleted", not any((home / "shots").iterdir()))
sys.exit(1 if failures else 0)
