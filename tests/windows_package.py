"""Checks that only make sense for the packaged Windows program. RECALLOS_EXE is its path."""

import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

from windows_tools import (
    captures,
    check,
    close_programs,
    failures,
    home,
    move,
    recallos,
    root,
    user32,
    wait,
)

exe = os.environ["RECALLOS_EXE"]
# As on a computer without Python: only Windows itself is on the PATH.
os.environ["PATH"] = os.path.expandvars(r"%SystemRoot%\System32;%SystemRoot%")
for name in [n for n in os.environ if n.upper().startswith("PYTHON") and n != "PYTHONIOENCODING"]:
    del os.environ[name]

check("shows its version", recallos("--version").stdout.startswith("RecallOS "))
doctor = recallos("doctor")
check("finds Tesseract and sqlite-vec", doctor.returncode == 0 and "OCR" not in doctor.stdout
      and "SQLite" not in doctor.stdout, doctor)


# --- a double-click opens a window that stays and asks ---
def double_click(*answers):
    process = subprocess.Popen(["explorer.exe", exe])
    process.wait()
    check("window opens", wait(lambda: running() == 1, 20), running())
    time.sleep(8)
    for answer in answers:
        for key in (*answer, "\r"):
            code = ord(key.upper())
            user32.keybd_event(code, 0, 0, 0)
            user32.keybd_event(code, 0, 2, 0)
        time.sleep(12)


def running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq recallos.exe", "/NH"],
                         capture_output=True, text=True).stdout
    return out.count("recallos.exe")


# Started through the desktop, it does not see our RECALLOS_HOME and uses its normal folder.
own_home = os.environ.pop("RECALLOS_HOME")
double_click("n", "")  # no, then Enter to close
check("window closes on Enter", wait(lambda: running() == 0, 10), running())
check("does not record without a yes", "not running" in recallos("status").stdout)
double_click("y", "n", "")  # record, but not at every sign-in
status = recallos("status").stdout
check("records after a yes", "recording" in status and "sign-in off" in status, status)
check("stops recording", recallos("stop").returncode == 0)
os.environ["RECALLOS_HOME"] = own_home

# --- the usual way, with Tesseract as a separate program ---
check("starts", recallos("start").returncode == 0)
document = root / "ticket.txt"
document.write_text("Leave from Gate B12, seat 21A")
subprocess.Popen(["notepad.exe", str(document)])
move("ticket", 100, 100, 600, 400)
check("text is read by Tesseract", wait(lambda: any(
    "Gate B12, seat 21A" in " ".join(r["text"].split()) for r in captures()), 60),
    [r["text"] for r in captures()])
check("search works", "ticket.txt" in recallos("search", "seat 21A").stdout)
# While it records, so some files may be in use.
check("all is read", wait(lambda: " 0 for OCR" in recallos("status").stdout, 60))
check("cleanup works", recallos("cleanup", "--older-than", "0m", "-y").returncode == 0)
check("text is still found", "ticket.txt" in recallos("search", "seat 21A").stdout)
shown = recallos("open", "--screenshot", "1")
check("deleted picture is explained", "was deleted" in shown.stderr, shown)
check("stops", recallos("stop").returncode == 0)
check("no program is left behind", wait(lambda: running() == 0, 20), running())
print((home / "daemon.log").read_text(encoding="utf-8"))
with closing(sqlite3.connect(home / "recall.db")) as con:
    check("database is sound", con.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
close_programs()
sys.exit(1 if failures else 0)
