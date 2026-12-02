"""The phone side of PIN approval. A separate, tiny web server that serves only /approve/<one-time id>, so the
dashboard itself can stay on this computer. Everything is checked again on the server: the link must be live and
unused, and the PIN must be right. Nothing about the household is shown on this page except the one request."""
from __future__ import annotations

import json
import logging
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import approvals
from .. import config as C

log = logging.getLogger("kitchen.approve")
ID = re.compile(r"^/approve/([A-Za-z0-9_-]{16,40})(/deny)?$")
CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"

PAGE = """<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta name=robots content=noindex><title>Approve</title>
<style>
:root{color-scheme:light dark;--bg:#EFF2F0;--ink:#17323A;--ink2:#52666C;--line:#C9D3D0;--accent:#17323A;--bad:#B3261E;--good:#00775F}
@media (prefers-color-scheme:dark){:root{--bg:#0F1B1F;--ink:#E6EEEC;--ink2:#9DB0B3;--line:#2B3D42;--accent:#E6EEEC;--bad:#FF8A80;--good:#3DD6B0}}
body{margin:0;background:var(--bg);color:var(--ink);font:18px/1.45 system-ui,sans-serif}
main{max-width:26rem;margin:0 auto;padding:7vh 1.5rem 3rem}
h1{font-size:1.5rem;margin:0 0 .4rem}p{margin:.4rem 0;color:var(--ink2)}b{color:var(--ink)}
input{width:100%;box-sizing:border-box;font:inherit;font-size:1.6rem;letter-spacing:.35em;text-align:center;padding:14px;margin:18px 0 12px;border:2px solid var(--line);border-radius:12px;background:transparent;color:var(--ink)}
input:focus{outline:3px solid #7DB4FF;outline-offset:2px}
button{font:inherit;font-weight:600;width:100%;min-height:52px;border-radius:999px;border:2px solid var(--accent);margin-top:10px;cursor:pointer}
#go{background:var(--accent);color:var(--bg)}#no{background:transparent;color:var(--ink)}
button:disabled{opacity:.5}.msg{margin-top:18px;font-weight:600}.bad{color:var(--bad)}.good{color:var(--good)}
</style><main>
<h1 id=h>Enter your PIN</h1><p id=what></p><p id=left></p>
<form id=f autocomplete=off><input id=pin type=password inputmode=numeric pattern="[0-9]*" maxlength=12 autocomplete=off aria-label="PIN">
<button id=go type=submit>Approve</button><button id=no type=button>It wasn't me, cancel</button></form>
<p class=msg id=msg role=status aria-live=polite></p></main>
<script>
const id=location.pathname.split("/").pop(), $=s=>document.getElementById(s);
let secs=0;
function done(t,good){ $("f").hidden=true; $("h").textContent=good?"Done":"Not done"; $("msg").textContent=t; $("msg").className="msg "+(good?"good":"bad"); $("left").textContent=""; }
async function post(path,body){ const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body||{})}); return r.json(); }
(async()=>{
  const r=await fetch("/approve/"+id+"/info"); const j=await r.json();
  if(!j.live){ $("what").textContent=""; done(j.message||"This request is no longer open.",false); return; }
  $("what").innerHTML=""; const b=document.createElement("b"); b.textContent="Someone asked to "+j.what+"."; $("what").append(b," Only approve it if it was you.");
  secs=j.seconds; const t=setInterval(()=>{ secs--; $("left").textContent=secs>0?secs+" seconds left":""; if(secs<=0){clearInterval(t);done("This request has expired. Ask again.",false);} },1000);
  $("pin").focus();
})();
$("f").addEventListener("submit",async e=>{ e.preventDefault(); $("go").disabled=true; const j=await post("/approve/"+id,{pin:$("pin").value}); $("pin").value="";
  if(j.ok) done(j.message,true); else if(/no longer|expired|locked|Too many/i.test(j.message)) done(j.message,false); else { $("msg").textContent=j.message; $("msg").className="msg bad"; $("go").disabled=false; $("pin").focus(); } });
$("no").addEventListener("click",async()=>{ const j=await post("/approve/"+id+"/deny"); done(j.message,false); });
</script></html>"""


def make_handler(cfg_loader):
    class H(BaseHTTPRequestHandler):
        server_version = "Kitchen"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: dict, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path.endswith("/info"):
                m = ID.match(path[: -len("/info")])
                if not m:
                    return self._json({"live": False, "message": "This request is no longer open."}, 404)
                info = approvals.info(cfg_loader(), m.group(1))
                if not info or not info["live"]:
                    return self._json({"live": False, "message": "This request is no longer open or has expired."})
                return self._json({"live": True, "what": info["what"], "seconds": info["seconds"]})
            if ID.match(path):
                return self._send(200, PAGE.encode(), "text/html")
            self._send(404, b"Not found", "text/plain")

        def do_POST(self):
            m = ID.match(self.path.split("?")[0])
            if not m:
                return self._send(404, b"Not found", "text/plain")
            n = int(self.headers.get("Content-Length") or 0)
            if n > 300:
                return self._json({"ok": False, "message": "Bad request."}, 413)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json({"ok": False, "message": "Bad request."}, 400)
            cfg = cfg_loader()
            if m.group(2):
                return self._json(approvals.deny(cfg, m.group(1)))
            pin = str(body.get("pin", ""))[:12]
            try:
                return self._json(approvals.approve(cfg, m.group(1), pin))
            except Exception as e:  # never leak details to a phone
                log.exception("approval failed")
                return self._json({"ok": False, "message": "Something went wrong. Nothing was done."}, 500)

    return H


def start(cfg_loader=C.load) -> ThreadingHTTPServer | None:
    """Start the phone page in the background if approvals are turned on. Returns the server, or None."""
    cfg = cfg_loader()
    if not cfg["approvals"]["enabled"]:
        return None
    port = int(cfg["approvals"]["port"])
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(cfg_loader))
    except OSError:
        log.info("approval page: port %s is already in use (probably already running)", port)
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("approval page on port %s", port)
    return srv
