import ctypes, subprocess, time, os, uuid
from ctypes import wintypes
from windows_tools import *
from recallos import context
import windows_tools as w
PAGES.update({"both":"<title>Both ways</title><h1>zanzibar</h1><script>if(location.search)setTimeout(()=>alert('hello popup'),3000)</script>"})
ff=[os.environ["ProgramFiles"]+r"\Mozilla Firefox\firefox.exe"]
ole=ctypes.WinDLL("ole32"); ole.CoInitialize(None)
acc=ctypes.WinDLL("oleacc"); oa=ctypes.WinDLL("oleaut32"); shell=ctypes.WinDLL("shell32")
class VAR(ctypes.Structure): _fields_=[("vt",ctypes.c_ushort),("a",ctypes.c_ushort*3),("v",ctypes.c_longlong),("w",ctypes.c_longlong)]
def guid(s): return (ctypes.c_byte*16).from_buffer_copy(uuid.UUID(s).bytes_le)
def call(p,i,*types): 
    vt=ctypes.cast(p,ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT if False else ctypes.c_long,ctypes.c_void_p,*types)(vt[i])
def msaa(h,obj):
    p=ctypes.c_void_p(); iid=guid("618736e0-3c3d-11cf-810c-00aa00389b71")
    r=acc.AccessibleObjectFromWindow(wintypes.HWND(h),ctypes.c_ulong(obj&0xffffffff),iid,ctypes.byref(p))
    if r or not p: return f"err {r}"
    s=ctypes.c_void_p(); v=VAR(3,(0,0,0),0,0)
    call(p,10,VAR,ctypes.POINTER(ctypes.c_void_p))(p,v,ctypes.byref(s)); out=ctypes.wstring_at(s.value) if s.value else None
    call(p,2)(p); return out
class PK(ctypes.Structure): _fields_=[("g",ctypes.c_byte*16),("pid",wintypes.DWORD)]
def aumid(h):
    p=ctypes.c_void_p()
    r=shell.SHGetPropertyStoreForWindow(wintypes.HWND(h),guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"),ctypes.byref(p))
    if r: return f"err {r}"
    k=PK(guid("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"),5); v=VAR()
    call(p,5,ctypes.POINTER(PK),ctypes.POINTER(VAR))(p,ctypes.byref(k),ctypes.byref(v)); call(p,2)(p)
    return ctypes.wstring_at(v.v) if v.vt==31 else v.vt
def dump(label):
    print("=====",label,flush=True); fg=user32.GetForegroundWindow(); hs=[]
    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def v(h,_): hs.append(h); return True
    user32.EnumWindows(v,0)
    user32.GetAncestor.restype=wintypes.HWND
    for h in hs:
        f=context._frame(h)
        if not f: continue
        c=context._describe_window(h,False)
        if c.app.lower() not in ("chrome.exe","msedge.exe","firefox.exe","notepad.exe"): continue
        cls=ctypes.create_unicode_buffer(100); user32.GetClassNameW(wintypes.HWND(h),cls,100)
        t=time.time(); m=msaa(h,-4); dt=time.time()-t
        print("  ","*" if h==fg else " ",h,"root",user32.GetAncestor(wintypes.HWND(h),3),cls.value,f,repr(c.title),"| client:",repr(m),f"{dt*1000:.0f}ms","| window:",repr(msaa(h,0)),"| aumid:",aumid(h),flush=True)
    print("   current:",context.current().title,flush=True)
VK={"ctrl":0x11,"alt":0x12,"esc":0x1b}
def keys(*ks):
    ks=[VK.get(k,ord(k.upper()) if len(k)==1 else 0) for k in ks]
    for k in ks: user32.keybd_event(k,0,0,0)
    for k in ks[::-1]: user32.keybd_event(k,0,2,0)
    time.sleep(3)
for name,cmd,priv in (("chrome",chrome,"--incognito"),("edge",edge,"--inprivate"),("firefox",ff,"-private-window")):
    for p in (False,True):
        c=[*cmd,*( [priv] if p else []),url+"both"]
        subprocess.Popen(c); time.sleep(12 if name=="firefox" else 8); dump(f"{name} private={p}")
        keys("ctrl","s"); dump(f"{name} private={p} save as"); keys("esc")
        keys("ctrl","f"); dump(f"{name} private={p} find"); keys("esc")
        keys("alt","f"); dump(f"{name} private={p} menu"); keys("esc"); keys("esc")
        subprocess.Popen(c[:-1]+[url+"both?1"]); time.sleep(9); dump(f"{name} private={p} alert"); keys("esc")
        subprocess.run(["taskkill","/F","/IM",{"chrome":"chrome","edge":"msedge","firefox":"firefox"}[name]+".exe"],capture_output=True); time.sleep(2)
