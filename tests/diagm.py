import subprocess,time,sys,pathlib
from recallos import context,daemon,ocr,config,cli
def sh(*a):
    r=subprocess.run(a,capture_output=True,text=True,timeout=60); print("$",a[:3],r.returncode,r.stdout[:600],r.stderr[:400],flush=True)
sh("sw_vers"); cli.main(["doctor"])
t=time.time(); print(context.current(),f"{time.time()-t:.2f}s")
p=pathlib.Path("ticket.txt").resolve(); p.write_text("Leave from Gate B12, seat 21A")
sh("open","-a","TextEdit",str(p)); time.sleep(6)
sh("osascript","-e",context._MAC_FRONT)
print(context.current())
s=daemon.grab(); print(s.image.size,s.origin,s.areas,s.image.getextrema()); s.image.save("shot.png")
t=time.time(); print(repr(ocr.read(s.image,"apple",scale=s.areas[0][4])[:1500]),f"{time.time()-t:.1f}s")
page=pathlib.Path("page.html").resolve(); page.write_text("<title>Trip page</title><h1>Train R47 at 18:52</h1>")
import http.server,threading
h=http.server.ThreadingHTTPServer(("127.0.0.1",8123),http.server.SimpleHTTPRequestHandler); threading.Thread(target=h.serve_forever,daemon=True).start()
for app,extra in (("Google Chrome",["--args","--no-first-run","--no-default-browser-check"]),("Safari",[])):
    sh("open","-a",app,"http://127.0.0.1:8123/page.html",*extra); time.sleep(12); print(app,context.current(),flush=True)
sh("open","-na","Google Chrome","--args","--incognito","http://127.0.0.1:8123/page.html"); time.sleep(8); print("incognito",context.current())
s=daemon.grab(); print(repr(ocr.read(s.image,"apple",scale=s.areas[0][4])[:800]))
