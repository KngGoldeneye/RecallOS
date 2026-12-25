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

# The word in brackets depends on the language, but it directly follows the browser's name. After a
# profile name, as in "Google Chrome - Max (Work)", brackets mean nothing.
_PRIVATE_NAME = re.compile(
    r"(Chrome|Chrome (for Testing|Beta|Dev|Canary)|Chromium|Edge|Brave|Vivaldi)"
    r"\s*[(\uff08][^()\uff08\uff09]+[)\uff09]\s*$")
_seen: set[int] = set()  # windows known to be private; a dialog can replace the name for a while


def name_is_private(name: str) -> bool:
    """Whether a name for screen readers ends in something like 'Google Chrome (Incognito)'."""
    return bool(_PRIVATE_NAME.search(name))


def name_is_unclear(name: str) -> bool:
    """Whether a Chrome-type browser gives another name than usual, such as '... says'.

    It does while a page shows a message, and then the name does not tell if it is private.
    """
    return bool(name) and not re.search(r"Chrome|Chromium|Edge|Brave|Vivaldi", name)


def is_unclear(window: int, title: str, chrome_type: bool) -> bool:
    """Whether it cannot be told right now if this main window of a browser is private."""
    return not title or (chrome_type and name_is_unclear(_accessible_name(window)))


def is_private(window: int) -> bool:
    user32 = ctypes.WinDLL("user32")
    _seen.intersection_update([w for w in _seen if user32.IsWindow(wintypes.HWND(w))])
    if window in _seen:
        return True
    ctypes.WinDLL("ole32").CoInitialize(None)  # does nothing if done before
    if _taskbar_id(window).endswith("PrivateBrowsingAUMID") or name_is_private(
            _accessible_name(window)):
        _seen.add(window)
        return True
    return False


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
