"""Local dashboard server: stdlib only, bound to this computer unless you opt in to the home network."""
from __future__ import annotations

import hmac
import json
import mimetypes
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import config as C
from ..db import connect
from . import api

STATIC = Path(__file__).parent / "static"
COOKIE = "kitchen_session"


def token_for(cfg: dict) -> str:
    p = C.data_path(cfg, "ui_token")
    if p.exists():
        t = p.read_text().strip()
        if len(t) >= 24:
            return t
    t = secrets.token_urlsafe(24)
    p.write_text(t)
    return t


def make_handler(cfg_loader, token: str, port: int, lan: bool):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Kitchen"
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # quiet
            pass

        # ---- helpers
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                             "frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200, extra: dict | None = None):
            self._send(code, json.dumps(obj, default=str).encode(), "application/json; charset=utf-8", extra)

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            if lan:
                return True
            return host in ("localhost", "127.0.0.1", "[::1]")

        def _authed(self) -> bool:
            c = SimpleCookie(self.headers.get("Cookie") or "")
            return COOKIE in c and hmac.compare_digest(c[COOKIE].value, token)

        def _origin_ok(self) -> bool:
            o = self.headers.get("Origin")
            if not o:
                return True
            return urlparse(o).netloc == self.headers.get("Host")

        # ---- routing
        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

        def _route(self, method: str):
            if not self._host_ok():
                return self._json({"error": "bad host"}, 403)
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if "token" in q and hmac.compare_digest(q["token"], token):
                self._send(302, b"", "text/plain", {
                    "Location": u.path or "/",
                    "Set-Cookie": f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000"})
                return
            if u.path == "/hook/fridge":
                return self.fridge_hook(q)
            if u.path == "/oauth/google":
                return self.oauth_done(q)
            if u.path == "/api/backup/download" and self._authed():
                try:
                    f = api.backup_path(cfg_loader(), q.get("name", ""))
                except api.ApiError as e:
                    return self._json({"error": str(e)}, e.code)
                data = f.read_bytes()
                return self._send(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{f.name}"'})
            if u.path.startswith("/api/"):
                if not self._authed():
                    return self._json({"error": "Open the dashboard from the link in the Kitchen window."}, 401)
                if method != "GET" and not self._origin_ok():
                    return self._json({"error": "bad origin"}, 403)
                body = {}
                if method != "GET":
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 100_000:
                        return self._json({"error": "too large"}, 413)
                    if n:
                        try:
                            body = json.loads(self.rfile.read(n))
                        except ValueError:
                            return self._json({"error": "bad json"}, 400)
                host = self.headers.get("Host") or "localhost"
                body["_redirect"] = "http://localhost:" + (host.rsplit(":", 1)[1] if ":" in host else "80") + "/oauth/google"
                try:
                    return self._json(self.api(method, u.path[5:].strip("/"), q, body))
                except api.ApiError as e:
                    return self._json({"error": str(e)}, e.code)
                except Exception as e:  # never leak a traceback to the page
                    return self._json({"error": f"Something went wrong: {type(e).__name__}"}, 500)
            return self.static(u.path)

        def fridge_hook(self, q: dict):
            """A door sensor (or Home Assistant) calls this when the fridge door closes. The key is the proof."""
            cfg = cfg_loader()
            if cfg.get("_demo") or not hmac.compare_digest(q.get("key", ""), api.hook_key(cfg)):
                return self._json({"error": "not allowed"}, 403)
            if not cfg["fridge"]["enabled"]:
                return self._json({"ok": False, "reason": "off"}, 200)

            def job():
                from .. import fridge
                from ..notify import Notifier

                time.sleep(cfg["fridge"]["settle_s"])  # let the door finish closing and the shelves settle
                con = connect(cfg)
                try:
                    r = fridge.scan(cfg, con)
                    if r["ok"]:
                        fridge.suggest_all(cfg, con, Notifier(cfg))
                finally:
                    con.close()

            threading.Thread(target=job, daemon=True).start()
            self._json({"ok": True, "queued": True}, 202)

        def oauth_done(self, q: dict):
            """Google sends the browser back here after sign-in. The one-time `state` is the proof, not a cookie."""
            from .. import google

            cfg = cfg_loader()
            msg, ok = "", False
            if q.get("error"):
                msg = "Google sign-in was cancelled." if q["error"] == "access_denied" else "Google said: " + q["error"][:80]
            elif not q.get("state") or not q.get("code"):
                msg = "That page needs to be opened by Google after you sign in."
            else:
                con = connect(cfg)
                try:
                    name, email = google.finish_auth(cfg, con, q["state"], q["code"])
                    msg, ok = f"{name} is connected as {email}.", True
                except google.GoogleError as e:
                    msg = str(e)
                finally:
                    con.close()
            esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
            page = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                    f"<title>Kitchen</title><body style=\"font:17px/1.5 system-ui;margin:12vh auto;max-width:30rem;padding:0 1.5rem;"
                    f"color:#17323A\"><h1 style=\"font-weight:600\">{'Connected' if ok else 'Not connected'}</h1><p>{esc(msg)}</p>"
                    f"<p><a href=\"/#/google\" style=\"color:inherit\">Back to the dashboard</a></p>")
            self._send(200, page.encode(), "text/html; charset=utf-8")

        def static(self, path: str):
            if not self._authed():
                return self._send(401, _LOCKED.encode(), "text/html; charset=utf-8")
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            f = (STATIC / rel).resolve()
            if STATIC.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"Not found", "text/plain")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix == ".woff2":
                ctype = "font/woff2"
            self._send(200, f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text") or "javascript" in ctype else ""))

        # ---- API
        def api(self, method: str, route: str, q: dict, b: dict):
            cfg = cfg_loader()
            con = connect(cfg)
            try:
                return dispatch(cfg, con, method, route, q, b)
            finally:
                con.close()

    return Handler


_LOCKED = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Kitchen</title><body style="font:16px system-ui;margin:12vh auto;max-width:30rem;padding:0 1.5rem;color:#17323A">
<h1 style="font-weight:600">This page needs its private link</h1>
<p>Run <b>kitchen ui --open</b> on the laptop, or double-click the Kitchen shortcut on the desktop. It opens the dashboard
with the right link.</p></body>"""


def dispatch(cfg, con, method, route, q, b):
    parts = route.split("/")
    head = parts[0]
    if method == "GET":
        if head == "status":
            return api.status(cfg, con)
        if head == "health":
            return api.health_get(cfg, con)
        if head == "timeline":
            return api.timeline(cfg, con, q.get("day"))
        if head == "suggestions":
            return api.suggestions(con, q.get("status"), int(q.get("limit", 60)))
        if head == "lists":
            return {**api.lists_get(cfg), "_meta": api.lists_meta(cfg, con)}
        if head == "recipes":
            return api.recipes_get(cfg)
        if head == "people":
            return api.people(cfg, con)
        if head == "devices":
            return api.devices(cfg)
        if head == "insights":
            return api.insights(cfg, con)
        if head == "settings":
            return api.settings_get(cfg)
        if head == "activity":
            return api.activity(cfg, con)
        if head == "storage":
            return api.storage(cfg, con)
        if head == "fridge":
            return api.fridge_status(cfg, con)
        if head == "approvals":
            return api.approvals_status(cfg)
        if head == "phone":
            return api.phone_status(cfg, con)
        if head == "speech":
            return api.speech_status(cfg)
        if head == "spending":
            return api.spending(con)
        if head == "meals":
            return api.meals_ideas(cfg, con)
        if head == "away":
            return api.away_status(cfg, con)
        if head == "briefing":
            return api.briefing_preview(cfg, con)
        if head == "backup":
            return api.backup_info(cfg)
        if head == "google" and len(parts) == 2:
            if parts[1] == "status":
                return api.google_status(cfg, con)
            if parts[1] == "calendars":
                return api.google_calendars(cfg, con) if not cfg.get("_demo") else [
                    {"id": "primary", "name": "Sam", "primary": True}, {"id": "fam@group", "name": "Family", "primary": False}]
    else:
        if cfg.get("_demo") and head in ("settings", "wake", "tv", "device", "enroll", "forget", "privacy-delete", "restart", "train", "google", "recipes", "fridge", "approvals", "pin", "meals", "away", "backup", "speech", "phone"):
            raise api.ApiError("Changes are turned off in the sample preview.", 403)
        if head == "suggestions" and len(parts) == 3:
            return api.react(cfg, con, int(parts[1]), parts[2])
        if head == "lists" and len(parts) == 2:
            return api.list_edit(cfg, parts[1], b.get("op", ""), b.get("i"), b.get("text"), b.get("store"), b.get("aisle"), con=con, price=b.get("price"))
        if head == "recipes" and len(parts) == 2:
            if parts[1] == "save":
                return api.recipe_save(cfg, b)
            if parts[1] == "delete":
                return api.recipe_delete(cfg, b.get("name", ""))
            if parts[1] == "add":
                return api.recipe_add(cfg, con, b.get("name", ""), b.get("staples"))
        if head == "pause":
            return api.pause(cfg, b.get("minutes"))
        if head == "resume":
            return api.resume(cfg)
        if head == "enroll":
            return api.start_enroll(cfg, b.get("name", ""), int(b.get("seconds", 60)))
        if head == "forget":
            return api.forget_voice(cfg, con, b.get("name", ""))
        if head == "tv" and len(parts) == 2:
            if parts[1] == "test":
                return api.tv_test(cfg)
            if parts[1] == "add":
                return api.tv_add(cfg, b)
            if parts[1] == "remove":
                return api.remove_block(cfg, "tv.sources", b.get("name", ""))
        if head == "device" and len(parts) == 2:
            if parts[1] == "add":
                return api.device_add(cfg, b)
            if parts[1] == "remove":
                return api.remove_block(cfg, "commands.devices", b.get("name", ""))
        if head == "wake" and len(parts) == 2:
            if parts[1] == "set":
                return api.wake_set(cfg, b.get("phrase"), b.get("aliases"), b.get("enabled"))
            if parts[1] == "test":
                return api.wake_test(cfg, b.get("text", ""))
        if head == "meals" and parts[1:] == ["add"]:
            return api.meals_add(cfg, con, b.get("name", ""))
        if head == "speech":
            return api.speech_test(cfg) if parts[1:] == ["test"] else api.speech_set(cfg, b)
        if head == "away":
            sub = "/".join(parts[1:])
            if sub == "start":
                return api.away_start(cfg, con, b.get("until", ""))
            if sub == "stop":
                return api.away_stop(cfg, con)
            if sub == "devices":
                return api.away_devices(cfg, b.get("names") or [])
        if head == "backup" and parts[1:] == ["make"]:
            return api.backup_make(cfg)
        if head == "approvals":
            return api.approvals_save(cfg, b)
        if head == "phone":
            sub = "/".join(parts[1:])
            if sub == "code":
                return api.phone_code(cfg, con, str(b.get("person", "")))
            if sub == "remove":
                return api.phone_remove(cfg, con, str(b.get("id", "")))
            return api.phone_save(cfg, b)
        if head == "pin":
            return api.pin_set(cfg, b)
        if head == "fridge":
            sub = "/".join(parts[1:])
            if sub == "scan":
                return api.fridge_scan(cfg, con, b.get("camera"))
            if sub == "preview":
                return api.fridge_preview(cfg, b.get("camera"))
            if sub == "fix":
                return api.fridge_fix(cfg, con, b)
            if sub == "enable":
                return api.fridge_enable(cfg, bool(b.get("enabled")))
            if sub == "camera/add":
                return api.fridge_camera_add(cfg, b)
            if sub == "camera/remove":
                return api.remove_block(cfg, "fridge.cameras", b.get("name", ""))
        if head == "google" and len(parts) == 2:
            g = parts[1]
            if g == "client":
                return api.google_client(cfg, b.get("id"), b.get("secret"))
            if g == "connect":
                return api.google_connect(cfg, b.get("name", ""), b.get("_redirect", ""))
            if g == "disconnect":
                return api.google_disconnect(cfg, con, b.get("name", ""))
            if g == "share":
                return api.google_share(cfg, con, b.get("list", ""), b.get("people") or [])
            if g == "sync":
                return api.google_sync(cfg, con)
            if g == "calendar":
                return api.google_calendar_prefs(cfg, con, b)
            if g == "event":
                return api.google_event_add(cfg, con, int(b.get("id", 0)), b.get("when") or None)
        if head == "settings":
            return api.settings_set(cfg, b)
        if head == "train":
            return api.train_now(cfg, con)
        if head == "privacy-delete":
            return api.privacy_delete(cfg, con, b.get("what", ""), b.get("confirm") is True)
        if head == "restart":
            return api.restart_listener()
        if head == "health":
            return api.health_run(cfg, con, bool(b.get("deep")))
        if head == "setkey":
            return api.set_key(cfg, b.get("key", ""))
    raise api.ApiError("not found", 404)


def serve(cfg_loader=C.load, port: int = 8765, lan: bool = False, open_browser: bool = False, token: str | None = None):
    cfg = cfg_loader()
    token = token or token_for(cfg)
    bind = "0.0.0.0" if lan else "127.0.0.1"
    url = f"http://localhost:{port}/?token={token}"
    try:
        srv = ThreadingHTTPServer((bind, port), make_handler(cfg_loader, token, port, lan))
    except OSError:  # already running (for example from the logon task): just open it
        print("The dashboard is already running.")
        print("Open:", url)
        if open_browser:
            import webbrowser

            webbrowser.open(url)
        return url
    from . import approve

    if approve.start(cfg_loader):
        print("PIN approval page is running on port", cfg["approvals"]["port"], "(for approving unlocks from your phone).")
    from . import phone_server

    if phone_server.start(cfg_loader):
        print("Phone app connection is running on port", cfg["phone"]["port"])
    print("Kitchen dashboard is running.")
    print("Open:", url)
    if lan:
        print("Also reachable from your home network on port", port, "(use this computer's address with the same ?token=...)")
    print("Press Ctrl+C to stop.")
    if open_browser:
        import webbrowser

        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return url
