"""What the user is looking at: active app, window title, URL and open file."""

import os
import re
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import history


@dataclass(frozen=True)
class Context:
    app: str = ""
    title: str = ""
    url: str = ""
    url_source: str = ""
    file_path: str = ""
    app_path: str = ""
    private: bool = False  # the browser itself says this is a private window
    normal: bool = False  # the browser itself says this is not a private window
    unclear: bool = False  # this cannot be told right now


# Always skipped, whatever the settings say. The words for private windows are a second line of
# defence: where the system tells, windows_private.py and the browser's history know better.
SKIP_APPS = ("1password", "bitwarden", "keepass", "lastpass", "dashlane", "keychain", "enpass",
             "nordpass", "protonpass", "proton pass", "loginwindow", "lockapp")
SKIP_TITLES = ("incognito", "inprivate", "private browsing", "private window")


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
        or ctx.unclear
        or any(x.lower() in app for x in [*SKIP_APPS, *cfg.exclude_apps])
        or any(x.lower() in title for x in [
            *SKIP_APPS, *SKIP_TITLES, *cfg.exclude_apps, *cfg.exclude_titles])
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
        # Terminals show the path of the program they run, which is not a document.
        if path.suffix and path.suffix.lower() != ".exe" and path.is_file():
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

@lru_cache
def _win32():
    """user32, kernel32 and dwmapi with the types that 64-bit handles need."""
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    dwmapi = ctypes.WinDLL("dwmapi")
    user32.GetForegroundWindow.restype = user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = user32.IsIconic.argtypes = [wintypes.HWND]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    dwmapi.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    return user32, kernel32, dwmapi


def _describe_window(window, with_file: bool) -> Context:
    import ctypes
    from ctypes import wintypes

    user32, kernel32, _ = _win32()
    buffer = ctypes.create_unicode_buffer(1024)
    user32.GetWindowTextW(window, buffer, 1024)
    title = " ".join(buffer.value.split())
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    app_path = file_path = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if handle:
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            app_path = buffer.value
        if with_file:
            file_path = _file_argument(handle, title)
        kernel32.CloseHandle(handle)
    if with_file:
        file_path = _path_in_title(title) or file_path or _recent_file(title)
    app = Path(app_path).name
    verdict = ""
    if history.is_browser(app):
        from . import windows_private
        verdict, name = windows_private.judge(window, title, history.hides_private(app))
        if verdict == "normal" and "edge" in app.lower():
            title = name  # without "and 2 more pages", which depends on the language
    return Context(app, title, file_path=file_path, app_path=app_path,
                   private=verdict == "private", normal=verdict == "normal",
                   unclear=verdict == "unclear")


def _main_window(window):
    """The window that a dialog or bubble belongs to, or the window itself.

    Such popups take the focus, but it is the page or document behind them that matters.
    """
    owner = _win32()[0].GetAncestor(window, 3) if window else None  # 3 = GA_ROOTOWNER
    return owner if owner and _frame(owner) else window  # some programs have a hidden owner


def _windows() -> Context:
    window = _main_window(_win32()[0].GetForegroundWindow())
    return _describe_window(window, with_file=True) if window else Context()


def use_real_pixels():
    """Tell Windows that this process handles display scaling itself.

    Otherwise window positions are given in scaled units that do not match the screenshot.
    """
    if sys.platform == "win32":
        import ctypes
        # -4 = per monitor, version 2
        ctypes.WinDLL("user32").SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def monitor_scale(left: int, top: int) -> float | None:
    """The display scaling (1.5 = 150%) of the monitor at this position, where known."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32, shcore = ctypes.WinDLL("user32"), ctypes.WinDLL("shcore")
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    shcore.GetDpiForMonitor.argtypes = [
        wintypes.HMONITOR, ctypes.c_int, ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(wintypes.UINT)]
    x, y = wintypes.UINT(), wintypes.UINT()
    monitor = user32.MonitorFromPoint(wintypes.POINT(left, top), 2)  # 2 = nearest
    if shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(x), ctypes.byref(y)):
        return None
    return x.value / 96


def _frame(window) -> tuple[int, int, int, int] | None:
    """The visible frame of a window, without its shadow. None if it is not on screen."""
    import ctypes
    from ctypes import wintypes

    user32, _, dwmapi = _win32()
    if not user32.IsWindowVisible(window) or user32.IsIconic(window):
        return None
    cloaked, rect = wintypes.DWORD(), wintypes.RECT()
    dwmapi.DwmGetWindowAttribute(window, 14, ctypes.byref(cloaked), 4)  # on another desktop
    if cloaked.value or dwmapi.DwmGetWindowAttribute(
            window, 9, ctypes.byref(rect), ctypes.sizeof(rect)):
        return None
    if rect.left >= rect.right or rect.top >= rect.bottom:
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def active_frame() -> tuple[int, int, int, int] | None:
    """Where the active window is on the screen, if the system tells."""
    if sys.platform != "win32":
        return None
    window = _main_window(_win32()[0].GetForegroundWindow())
    return _frame(window) if window else None


def hidden_areas(cfg) -> list[tuple[tuple[int, int, int, int], bool]]:
    """Which screen areas to black out, as steps of (rectangle, black?) to apply in order.

    Private windows can be visible beside or behind the active one. Only Windows tells where
    other windows are; elsewhere this is empty.
    """
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = _win32()[0]
    windows = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(window, _):
        windows.append(window)
        return True

    user32.EnumWindows(visit, 0)  # front to back
    active = _main_window(user32.GetForegroundWindow())
    steps = []
    for window in windows:
        box = _frame(window)
        if box is None:
            continue
        if _main_window(window) == active:  # the active window or one of its popups
            ctx = replace(_describe_window(window, with_file=False), unclear=False)
            steps.append((box, excluded(ctx, cfg)))
        elif _hide_in_background(_describe_window(window, with_file=False), cfg):
            steps.append((box, True))
    # Paint back to front, so the active window covers what is behind it. Other windows do not
    # uncover anything: an invisible overlay would otherwise reveal a private window below it.
    steps.reverse()
    return steps if any(black for _, black in steps) else []


def _hide_in_background(ctx: Context, cfg) -> bool:
    if not (ctx.app or ctx.title):
        return False  # system surfaces without a name
    # A background browser window cannot be checked against the history afterwards, as only the
    # active window is recorded. It is captured when it becomes the active one.
    if history.is_browser(ctx.app) and (not ctx.title or cfg.exclude_urls):
        return True  # just opened, or its address may be an excluded one
    return excluded(ctx, cfg) or (
        history.hides_private(ctx.app) and not ctx.normal and not cfg.keep_unverified_pages)


def _title_names(title: str, path: Path) -> bool:
    """Whether a window title such as '*report.docx - Word' is about this file."""
    title = title.lstrip("*\u25cf ").lower()
    return any(
        name and re.match(re.escape(name.lower()) + r"\*?( [-\u2013\u2014] |  |$)", title)
        for name in (path.name, path.stem))


def _file_argument(process, title: str) -> str:
    """The file a program was started with, for example by a double-click."""
    import ctypes
    from ctypes import wintypes

    class UnicodeString(ctypes.Structure):
        _fields_ = [("length", wintypes.USHORT), ("size", wintypes.USHORT),
                    ("text", ctypes.c_void_p)]

    ntdll, shell32 = ctypes.WinDLL("ntdll"), ctypes.WinDLL("shell32")
    kernel32 = ctypes.WinDLL("kernel32")
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG)]
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(70000)
    needed = wintypes.ULONG()
    if ntdll.NtQueryInformationProcess(  # 60 = ProcessCommandLineInformation
            process, 60, buffer, len(buffer), ctypes.byref(needed)):
        return ""
    line = UnicodeString.from_buffer(buffer)
    if not line.text or not line.length:
        return ""
    count = ctypes.c_int()
    argv = shell32.CommandLineToArgvW(
        ctypes.wstring_at(line.text, line.length // 2), ctypes.byref(count))
    if not argv:
        return ""
    paths = [Path(argv[i]) for i in range(1, count.value)]
    kernel32.LocalFree(argv)
    return next((str(p) for p in paths
                 if p.is_absolute() and _title_names(title, p) and p.is_file()), "")


def _recent_file(title: str) -> str:
    """The file in Windows' own list of recently opened files that the title names."""
    folder = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Recent"
    links = []
    for link in folder.glob("*.lnk"):
        # The link is called 'report.docx.lnk', or 'report.lnk' when extensions are hidden.
        if _title_names(title, Path(link.stem)):
            links.append((link.stat().st_mtime, link))
    for _, link in sorted(links, reverse=True):
        target = link_target(link.read_bytes())
        if target and _title_names(title, Path(target)) and Path(target).is_file():
            return target
    return ""


def link_target(data: bytes) -> str:
    """The local path inside a .lnk file (MS-SHLLINK), or ''."""
    def string(offset: int, wide: bool) -> str:
        if wide:
            end = offset
            while data[end : end + 2] not in (b"\0\0", b""):
                end += 2
            return data[offset:end].decode("utf-16-le", "replace")
        return data[offset : data.index(b"\0", offset)].decode(
            "mbcs" if sys.platform == "win32" else "latin-1", "replace")

    try:
        flags = struct.unpack_from("<I", data, 20)[0]
        start = 76
        if flags & 1:  # skip the item list
            start += 2 + struct.unpack_from("<H", data, start)[0]
        if not flags & 2:
            return ""
        _, header, info, _, base, _, suffix = struct.unpack_from("<7I", data, start)
        if not info & 1:  # not on a local drive
            return ""
        wide = header >= 0x24
        if wide:
            base, suffix = struct.unpack_from("<2I", data, start + 28)
        return string(start + base, wide) + string(start + suffix, wide)
    except (struct.error, ValueError):
        return ""
