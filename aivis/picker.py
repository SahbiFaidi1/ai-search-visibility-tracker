"""A small local page to choose models: what is connected, which models each connection offers, which are on.

It only listens on this computer (127.0.0.1), needs the random token in its link, shows no key and accepts none."""
from __future__ import annotations

import hmac
import json
import secrets as pysecrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

from . import connections as con
from .config import ConfigError, load_config

PAGE = (Path(__file__).resolve().parent / "examples" / "models.html")


def state(config_path: Path) -> dict[str, Any]:
    choice: dict[str, Any] = {"engines": {}, "analyst": None}
    brand = None
    if config_path.exists():
        cfg = load_config(config_path)
        choice, brand = con.current_choice(cfg), cfg.brand.name
    else:
        try:
            choice = json.loads(con.pending_path(config_path).read_text())
        except (OSError, ValueError):
            pass
    return {"brand": brand, "connections": [{**s, "analyst_default": con.CONNECTIONS[s["id"]]["analyst"]}
                                            for s in con.all_status(fresh=True)], **choice}


def make_server(config_path: Path, on_save: Optional[Callable[[], None]] = None, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    token = pysecrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def _send(self, code: int, body: bytes, ctype: str, nonce: str = "") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", f"default-src 'none'; connect-src 'self'; frame-ancestors 'none'; "
                             f"base-uri 'none'; form-action 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        def _allowed(self, given: str) -> bool:
            # The Host check stops other websites from reaching this server through DNS rebinding.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost") and hmac.compare_digest(given.encode(), token.encode())

        def do_GET(self) -> None:
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/":
                if not self._allowed(q.get("t", "")):
                    return self._send(403, b"This link has expired. Open a new one with: aivis models", "text/plain")
                nonce = pysecrets.token_urlsafe(16)
                return self._send(200, PAGE.read_text().replace("__NONCE__", nonce).encode(), "text/html; charset=utf-8", nonce)
            if not self._allowed(self.headers.get("X-Token") or ""):
                return self._json({"error": "forbidden"}, 403)
            try:
                if u.path == "/api/state":
                    return self._json(state(config_path))
                if u.path == "/api/models":
                    return self._json(con.list_models(q.get("connection", ""), q.get("q", ""), limit=60))
            except (ValueError, ConfigError) as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:                       # e.g. the provider refused the key; its text may quote it
                return self._json({"error": f"Could not load the models ({type(e).__name__} {getattr(e, 'code', '')})."}, 502)
            return self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            if not self._allowed(self.headers.get("X-Token") or ""):
                return self._json({"error": "forbidden"}, 403)
            size = int(self.headers.get("Content-Length") or 0)
            if self.path not in ("/api/save", "/api/test") or size > 100_000:
                return self._json({"error": "not found"}, 404)
            try:
                d = json.loads(self.rfile.read(size))
                if self.path == "/api/test":
                    return self._json(con.test_login(str(d.get("connection"))))
                res = con.save_choice(config_path, d.get("engines") or {}, d.get("analyst"))
            except (ValueError, KeyError, AttributeError, TypeError, ConfigError) as e:
                return self._json({"error": str(e)}, 400)
            if on_save:
                on_save()
            return self._json(res)

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/?t={token}"


def start(config_path: Path, on_save: Optional[Callable[[], None]] = None) -> tuple[ThreadingHTTPServer, str]:
    srv, url = make_server(config_path, on_save)
    threading.Thread(target=srv.serve_forever, name="aivis-models-page", daemon=True).start()
    return srv, url
