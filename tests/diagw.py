import subprocess,time,ctypes
from windows_tools import *
from recallos import context, windows_private as wp, daemon, config
from recallos.db import Store
PAGES.update({n:f"<title>Page {n}</title><h1>{n}</h1>" for n in "abc"})
def show(label):
    h=user32.GetForegroundWindow(); 
    print("==",label,"|",context.current().title,"| name:",wp._accessible_name(h),"| id:",wp._taskbar_id(h),"| private",context.current().private,flush=True)
for n,c,p in (("chrome",chrome,"--incognito"),("edge",edge,"--inprivate")):
    base=[c[0],*c[1:3]]
    subprocess.Popen([*base,url+"a"]); time.sleep(8); show(n+" one tab")
    subprocess.Popen([*base,url+"b"]); time.sleep(4); show(n+" two tabs")
    subprocess.Popen([*base,url+"c"]); time.sleep(4); show(n+" three tabs")
    subprocess.Popen([*base,"--app="+url+"a"]); time.sleep(5); show(n+" app window")
    subprocess.Popen([*base,p,"--app="+url+"b"]); time.sleep(6); show(n+" private app window")
    subprocess.Popen([*base,"--new-window","chrome://settings"]); time.sleep(5); show(n+" settings")
    subprocess.Popen([*base,"--new-window"]); time.sleep(5); show(n+" new tab")
    subprocess.Popen([*base,"--guest",url+"c"]); time.sleep(6); show(n+" guest")
cfg=config.load(); s=Store(cfg.db_path,cfg.shots); c=daemon.Capturer(cfg,s)
t=time.time(); p=time.process_time()
for i in range(20): c.tick()
print("tick avg ms",(time.time()-t)*50,"cpu ms",(time.process_time()-p)*50)
for f in (context.current,lambda:context.hidden_areas(cfg),daemon.grab):
    t=time.time(); [f() for _ in range(10)]; print((time.time()-t)*100,"ms")
close_programs()
