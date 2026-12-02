"""The Kitchen phone app's connection point. JSON only, bearer-token auth (except pairing), small requests.
It's separate from the dashboard so the dashboard can stay on this computer."""
from __future__ import annotations

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import config as C
from .. import phone
from ..db import connect

log = logging.getLogger("kitchen.phone.http")
MAX_BODY = 1024
MAX_WAIT = 25
_hits: dict[str, list[float]] = {}
_lock = threading.Lock()


def limited(key: str, n: int, per: float, now: float | None = None) -> bool:
    """True if `key` has already made n requests in the last `per` seconds (and otherwise records this one)."""
    now = now if now is not None else time.time()
    with _lock:
        hits = [t for t in _hits.get(key, []) if now - t < per]
        if len(hits) >= n:
            _hits[key] = hits
            return True
        hits.append(now)
        _hits[key] = hits
        if len(_hits) > 500:
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > per]:
                _hits.pop(k, None)
    return False


def make_handler(cfg_loader):
    class H(BaseHTTPRequestHandler):
        server_version = "Kitchen"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _json(self, obj: dict, code: int = 200) -> None:
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _device(self, con):
            h = self.headers.get("Authorization", "")
            return phone.auth(con, h[7:].strip()) if h.startswith("Bearer ") else None

        def _body(self) -> dict | None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if n > MAX_BODY:
                return None
            try:
                d = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return None
            return d if isinstance(d, dict) else None

        def do_GET(self):
            path, _, query = self.path.partition("?")
            q = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
            cfg = cfg_loader()
            con = connect(cfg)
            try:
                d = self._device(con)
                if d is None:
                    return self._json({"ok": False, "message": "Not paired."}, 401)
                if path == "/v1/ping":
                    return self._json({"ok": True, "person": d["person"], "household": cfg.get("ui", {}).get("household", "")})
                if path == "/v1/messages":
                    try:
                        since = int(q.get("since", "0"))
                        wait = max(0, min(MAX_WAIT, int(q.get("wait", "0"))))
                    except ValueError:
                        return self._json({"ok": False, "message": "Bad request."}, 400)
                    end = time.time() + wait
                    while True:
                        msgs = phone.fetch(con, d, since)
                        if msgs or time.time() >= end:
                            return self._json({"ok": True, "messages": msgs})
                        time.sleep(1)
                return self._json({"ok": False, "message": "Not found."}, 404)
            except (BrokenPipeError, ConnectionResetError):
                return None
            except Exception:
                log.exception("phone GET failed")
                return self._json({"ok": False, "message": "Something went wrong."}, 500)
            finally:
                con.close()

        def do_POST(self):
            path = self.path.split("?")[0]
            body = self._body()
            if body is None:
                return self._json({"ok": False, "message": "Bad request."}, 400)
            cfg = cfg_loader()
            con = connect(cfg)
            try:
                if path == "/v1/pair":
                    if limited("pair:" + self.client_address[0], 10, 600):
                        return self._json({"ok": False, "message": "Too many tries. Wait a few minutes."}, 429)
                    try:
                        r = phone.pair(cfg, con, str(body.get("code", ""))[:20], str(body.get("name", "Phone")))
                    except PermissionError as e:
                        return self._json({"ok": False, "message": str(e)}, 403)
                    return self._json({"ok": True, **r})
                d = self._device(con)
                if d is None:
                    return self._json({"ok": False, "message": "Not paired."}, 401)
                if path == "/v1/act":
                    if limited("act:" + d["id"], 30, 60):
                        return self._json({"ok": False, "message": "Slow down."}, 429)
                    try:
                        mid = int(body.get("id"))
                    except (TypeError, ValueError):
                        return self._json({"ok": False, "message": "Bad request."}, 400)
                    return self._json(phone.act(cfg, con, d, mid, str(body.get("action", ""))[:20], str(body.get("pin", ""))[:12]))
                return self._json({"ok": False, "message": "Not found."}, 404)
            except Exception:
                log.exception("phone POST failed")
                return self._json({"ok": False, "message": "Something went wrong. Nothing was done."}, 500)
            finally:
                con.close()

    return H


class _Server(ThreadingHTTPServer):
    daemon_threads = True


def start(cfg_loader=C.load) -> ThreadingHTTPServer | None:
    cfg = cfg_loader()
    if not cfg["phone"]["enabled"]:
        return None
    port = int(cfg["phone"]["port"])
    try:
        srv = _Server(("0.0.0.0", port), make_handler(cfg_loader))
    except OSError:
        log.info("phone port %s already in use (probably already running)", port)
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("phone connection on port %s", port)
    return srv
