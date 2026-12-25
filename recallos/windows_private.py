"""Ask Windows whether a browser window is a private one.

The visible title does not say so in Chrome, and only in the user's language elsewhere. But:
- Chrome and Edge add it to the name they give to screen readers, as in
  "Page - Google Chrome (Incognito)".
- Firefox gives its private windows a taskbar identity of their own.
"""

import ctypes
import re
import uuid
from ctypes import wintypes

_BROWSER = r"(Chrome|Chrome (for Testing|Beta|Dev|Canary)|Chromium|Edge|Brave|Vivaldi)"
# The word in brackets depends on the language, but it directly follows the browser's name. (Chrome
# and Edge were tried in 53 languages.) After a profile name, as in "Google Chrome - Max (Work)",
# brackets mean nothing.
_BRACKETS = r"\s*[(\uff08][^()\uff08\uff09]+[)\uff09]\s*$"
_seen: set[int] = set()  # windows known to be private; a dialog can replace the name for a while


def judge_name(name: str, title: str, web_app: bool) -> str:
    """What the name for screen readers says about a window of a Chrome-type browser.

    'private', 'normal', 'unclear' (look again later) or '' (it cannot tell).
    """
    if not name:
        return ""
    # Some languages put the browser's name in quotes, or marks for the text direction around it.
    name, title = (re.sub("[\u201e\u201c\u201d\"\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
                   for text in (name, title))
    if web_app:  # an installed web app, whose name is just its title, and not the browser's
        if name == title:
            return "normal"
        return "private" if re.search(_BRACKETS, name) else "unclear"
    if re.search(_BROWSER + _BRACKETS, name):
        return "private"
    if re.search(_BROWSER + r"\s*$", name):
        return "normal"
    # While a page shows a message, the name is something like "example.com says".
    return "" if re.search(_BROWSER, name) else "unclear"


def judge(window: int, title: str, chrome_type: bool) -> tuple[str, str]:
    """(what is known about the privacy of a browser window, its name for screen readers)."""
    user32 = ctypes.WinDLL("user32")
    _seen.intersection_update([w for w in _seen if user32.IsWindow(wintypes.HWND(w))])
    if window in _seen:
        return "private", ""
    ctypes.WinDLL("ole32").CoInitialize(None)  # does nothing if done before
    taskbar_id, name = _taskbar_id(window), ""
    if taskbar_id.endswith("PrivateBrowsingAUMID") or taskbar_id.endswith("GuestProfile"):
        verdict = "private"
    elif chrome_type:
        name = _accessible_name(window)
        # "Chrome._crx_abc" for an installed app, "Chrome.example.com_/" for a page as an app
        web_app = "_crx_" in taskbar_id or "_/" in taskbar_id
        verdict = judge_name(name, title, web_app)
    else:
        verdict = "" if title else "unclear"
    if verdict == "private":
        _seen.add(window)
    return verdict, name


class _Variant(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
                ("value", ctypes.c_void_p), ("more", ctypes.c_void_p)]


class _PropertyKey(ctypes.Structure):
    _fields_ = [("group", ctypes.c_byte * 16), ("id", wintypes.DWORD)]


def _guid(text: str):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(pointer, index: int, types=(), args=()) -> int:
    """Call the method at this index of a COM object."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])(
        pointer, *args)


def _accessible_name(window: int) -> str:
    accessible = ctypes.c_void_p()
    if ctypes.WinDLL("oleacc").AccessibleObjectFromWindow(
            wintypes.HWND(window), ctypes.c_ulong(0xFFFFFFFC),  # the window's client area
            _guid("618736e0-3c3d-11cf-810c-00aa00389b71"), ctypes.byref(accessible)):
        return ""
    text = ctypes.c_void_p()
    itself = _Variant(3)  # an integer, 0
    _call(accessible, 10, (_Variant, ctypes.c_void_p), (itself, ctypes.byref(text)))  # get_accName
    _call(accessible, 2)  # Release
    if not text.value:
        return ""
    name = ctypes.wstring_at(text.value)
    ctypes.WinDLL("oleaut32").SysFreeString(text)
    return name


def _taskbar_id(window: int) -> str:
    store = ctypes.c_void_p()
    if ctypes.WinDLL("shell32").SHGetPropertyStoreForWindow(
            wintypes.HWND(window), _guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"),
            ctypes.byref(store)):
        return ""
    key = _PropertyKey(_guid("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"), 5)  # AppUserModel.ID
    value = _Variant()
    _call(store, 5, (ctypes.c_void_p, ctypes.c_void_p),
          (ctypes.byref(key), ctypes.byref(value)))  # GetValue
    _call(store, 2)  # Release
    text = ctypes.wstring_at(value.value) if value.type == 31 and value.value else ""
    ctypes.WinDLL("ole32").PropVariantClear(ctypes.byref(value))
    return text
