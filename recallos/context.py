"""What the user is looking at: active app, window title, URL and open file."""

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class Context:
    app: str = ""
    title: str = ""
    url: str = ""
    url_source: str = ""
    file_path: str = ""
    app_path: str = ""
    private: bool = False  # the browser itself says this is a private window


def current() -> Context:
    try:
        if sys.platform == "darwin":
            return _macos()
        if sys.platform == "win32":
            return _windows()
        return _x11()
    except (OSError, subprocess.SubprocessError, ValueError):
        return Context()


def excluded(ctx: Context, cfg) -> bool:
    app, title = ctx.app.lower(), ctx.title.lower()
    if not (app or title):
        return cfg.require_window_info
    return (
        ctx.private
        or any(x.lower() in app for x in cfg.exclude_apps)
        or any(x.lower() in title for x in [*cfg.exclude_apps, *cfg.exclude_titles])
        or url_excluded(ctx.url, cfg)
    )


def url_excluded(url: str, cfg) -> bool:
    return any(x.lower() in url.lower() for x in cfg.exclude_urls)


def _run(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=5).stdout


def _path_in_title(title: str) -> str:
    """Some editors and viewers show the full path in the title."""
    for match in re.finditer(r"(?:~?/|[A-Za-z]:\\)[^\0]*", title):
        text = re.split(r" [-–—|] ", match.group())[0].rstrip(" *)]")
        path = Path(text).expanduser()
        if path.is_file():
            return str(path)
    return ""


# --- macOS ---

_MAC_FRONT = """
tell application "System Events"
    set p to first application process whose frontmost is true
    set appName to name of p
    set appPath to ""
    set winName to ""
    set doc to ""
    try
        set appPath to POSIX path of application file of p
    end try
    try
        set winName to name of window 1 of p
    end try
    try
        set doc to value of attribute "AXDocument" of window 1 of p
    end try
    if doc is missing value then set doc to ""
    if winName is missing value then set winName to ""
end tell
return appName & linefeed & appPath & linefeed & doc & linefeed & winName
"""
_MAC_CHROMIUM = {"Google Chrome", "Chromium", "Brave Browser", "Microsoft Edge", "Vivaldi", "Opera"}


def _macos() -> Context:
    out = _run("osascript", "-e", _MAC_FRONT).rstrip("\n").split("\n", 3)
    if len(out) < 4:
        return Context()
    app, app_path, doc, title = out
    title = " ".join(title.split())
    url = file_path = ""
    private = False
    if app in _MAC_CHROMIUM:
        reply = _run("osascript", "-e",
                     f'tell application "{app}" to return (mode of front window) & linefeed'
                     " & (URL of active tab of front window)").strip().split("\n")
        private = reply[0] == "incognito"
        url = reply[1] if len(reply) > 1 else ""
    elif app == "Safari":
        url = _run("osascript", "-e",
                   'tell application "Safari" to return URL of front document').strip()
    elif doc.startswith("file://"):
        file_path = unquote(urlsplit(doc).path)
    url = url if url.startswith(("http://", "https://")) else ""
    return Context(app, title, url, "browser" if url else "", file_path, app_path, private)


# --- Linux (X11) ---

def _x11() -> Context:
    if not shutil.which("xdotool"):
        return Context()
    window = (_run("xdotool", "getactivewindow") or _run("xdotool", "getwindowfocus")).strip()
    if not window:
        return Context()
    title = " ".join(_run("xdotool", "getwindowname", window).split())
    pid = _run("xdotool", "getwindowpid", window).strip()
    app = app_path = file_path = ""
    if pid.isdigit():
        proc = Path("/proc") / pid
        try:
            app = (proc / "comm").read_text().strip()
            app_path = os.readlink(proc / "exe")
            cwd = Path(os.readlink(proc / "cwd"))
            for arg in (proc / "cmdline").read_bytes().split(b"\0")[1:]:
                path = cwd / os.fsdecode(arg)
                if arg and path.name in title and path.is_file():
                    file_path = str(path)
                    break
        except OSError:
            pass  # process ended, or belongs to another user
    return Context(app, title, file_path=file_path or _path_in_title(title), app_path=app_path)


# --- Windows ---

def _windows() -> Context:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    window = user32.GetForegroundWindow()
    if not window:
        return Context()
    buffer = ctypes.create_unicode_buffer(1024)
    user32.GetWindowTextW(window, buffer, 1024)
    title = " ".join(buffer.value.split())
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    app_path = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if handle:
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            app_path = buffer.value
        kernel32.CloseHandle(handle)
    app = Path(app_path).name
    return Context(app, title, file_path=_path_in_title(title), app_path=app_path)
