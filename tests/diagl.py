import subprocess,sys,time,tempfile
from windows_tools import *
from recallos import context, windows_private as wp
PAGES["p"]="<title>Page</title><h1>x</h1>"
L="de fr es es-419 it pt-BR pt-PT nl pl cs da sv nb fi hu ro tr ru uk el ar he fa ja ko zh-CN zh-TW th vi hi id bg hr sk sl lt lv et ca bn ta te mr gu kn ml sw am fil ms sr ur af".split()
L=L[int(sys.argv[1])::4]; bad=[]
for lang in L:
  for b,c,p in (("chrome",chrome,"--incognito"),("edge",edge,"--inprivate")):
    d=tempfile.mkdtemp()
    for priv in (False,True):
        subprocess.Popen([*c,f"--lang={lang}",f"--user-data-dir={d}",*([p] if priv else []),url+"p"]); r=None
        for _ in range(16):
            time.sleep(.5); r=context.current()
            if "Page" in r.title and (r.private or r.normal): break
        time.sleep(.5); r=context.current(); n=wp._accessible_name(context._win32()[0].GetForegroundWindow())
        v="private" if r.private else "normal" if r.normal else "unclear" if r.unclear else "unknown"
        ok=(v=="private") if priv else (v=="normal")
        danger=priv and v=="normal"
        if not ok: bad.append((lang,b,priv,v,n))
        print("DANGER" if danger else "ok" if ok else "weak",lang,b,"private" if priv else "normal","->",v,repr(n),flush=True)
    subprocess.run(["taskkill","/F","/IM",{"chrome":"chrome","edge":"msedge"}[b]+".exe"],capture_output=True); time.sleep(.5)
print("BAD",bad)
