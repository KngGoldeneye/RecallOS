import io,os,subprocess,time,pathlib,base64
from PIL import Image
from recallos import daemon,ocr,context
p=pathlib.Path("p.html").resolve()
p.write_text("<title>Booking</title><h2>Booking confirmed</h2><p>Your trip to Lisbon. Booking reference QX7RTM. Departure 14 March 09:35 from Gate B12, seat 21A.</p><p>You need 320 g arborio rice, 400 g chestnut mushrooms, 1 litre stock and 60 g parmesan.</p><p style='font:13px Segoe UI'>Invoice 10471 of 12/11/2026: total 1,118.20 EUR, IBAN ending 0815. Call 555-0117 before 11:10.</p><p style='font:14px Consolas'>pip install foo==2.11.0  # port 8101, id a1b2c3d4</p>")
subprocess.Popen([r"C:\Program Files\Google\Chrome\Application\chrome.exe","--no-first-run","--no-default-browser-check","--window-size=1000,700",p.as_uri()])
for _ in range(30):
    time.sleep(1)
    if context.current().title.startswith("Booking"): break
time.sleep(5)
im,_=daemon.grab(); im=im.crop((0,0,1000,700))
b=io.BytesIO(); im.save(b,"WEBP",quality=80,method=2); lossy=Image.open(b).convert("RGB")
enl=ocr._enlarge
def show(n,i):
    ocr._enlarge=lambda x:x
    t=ocr._windows(i); k=t.find("Booking conf",60); print("##",n,i.size); print(t[-900:])
for name,src in (("png",im),("webp",lossy)):
    for f in (1,1.5,2,3,4):
        show(f"{name} lanczos {f}",src.resize((int(src.width*f),int(src.height*f)),Image.LANCZOS))
for f in (2,3): show(f"webp gray bicubic {f}",lossy.convert("L").resize((1000*f,700*f),Image.BICUBIC))
c=im.crop((0,80,1000,420)); b=io.BytesIO(); c.save(b,"WEBP",lossless=True); print("B64",base64.b64encode(b.getvalue()).decode())
