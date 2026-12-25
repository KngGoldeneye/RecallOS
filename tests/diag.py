import ctypes, subprocess, sys
from ctypes import wintypes
print("awareness before mss:", end=" ")
a=ctypes.c_int(); ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(a)); print(a.value)
import mss
with mss.mss() as s: print(s.monitors)
ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(a)); print("after mss:", a.value)
class DEV(ctypes.Structure):
    _fields_=[("cb",wintypes.DWORD),("name",wintypes.WCHAR*32),("string",wintypes.WCHAR*128),("flags",wintypes.DWORD),("id",wintypes.WCHAR*128),("key",wintypes.WCHAR*128)]
i=0
while True:
    d=DEV(); d.cb=ctypes.sizeof(d)
    if not ctypes.windll.user32.EnumDisplayDevicesW(None,i,ctypes.byref(d),0): break
    print(i,d.name,d.string,hex(d.flags)); i+=1
