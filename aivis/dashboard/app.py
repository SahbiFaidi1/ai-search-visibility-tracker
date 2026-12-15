"""Flask dashboard over the SQLite store, with a "Run now" trigger and write-only key management.

Security model
  * Binds to 127.0.0.1 by default. Binding anywhere else requires an access token
    (--token / AIVIS_DASHBOARD_TOKEN); the CLI refuses to start without one.
  * Without a token, requests must carry a loopback Host header (blocks DNS rebinding).
  * Every state-changing request needs the per-session CSRF token and a same-origin Origin.
  * API keys can be set or deleted from the UI only when the server is bound to loopback,
    and are never returned: the API reports only whether a key is set and where.
  * --read-only disables Run now, deleting runs and key editing (for shared dashboards).
"""
from __future__ import annotations

import hmac
import os
import secrets as pysecrets
import threading
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from flask import Flask, abort, jsonify, redirect, render_template, request, session

from ..metrics import compare, compute_metrics, trend
from ..reporting import previous_run_id
from ..secrets import (delete_secret, keychain_available, known_values, redact, secret_source, set_secret,
                       shadowed_by_env, valid_name)
from ..store import Store

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def create_app(db_path: str | Path, config_path: Optional[str | Path] = None, *, token: Optional[str] = None,
               read_only: bool = False, bind_host: str = "127.0.0.1",
               allowed_hosts: Optional[list[str]] = None, allow_run: bool = True) -> Flask:
    here = Path(__file__).parent
    app = Flask(__name__, template_folder=str(here / "templates"), static_folder=str(here / "static"))
    app.config.update(
        SECRET_KEY=os.environ.get("AIVIS_SECRET_KEY") or pysecrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_NAME="aivis_session",
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    store = Store(db_path)
    cache: dict[str, dict[str, Any]] = {}
    job: dict[str, Any] = {"running": False, "done": 0, "total": 0, "run_id": None, "log": [], "error": None}
    job_lock = threading.Lock()
    hosts = LOOPBACK | {h.lower() for h in (allowed_hosts or [])}
    loopback_bind = bind_host in LOOPBACK
    can_edit_keys = loopback_bind and not read_only and config_path is not None
    can_run = config_path is not None and not read_only and allow_run

    static = here / "static"
    asset_v = str(int(max((static / f).stat().st_mtime for f in ("app.js", "style.css"))))

    # -- request guards ---------------------------------------------------------------------
    def _bearer_ok() -> bool:
        auth = request.headers.get("Authorization", "")
        return bool(token) and auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].encode(), token.encode())

    def _authed() -> bool:
        return not token or bool(session.get("auth")) or _bearer_ok()

    @app.before_request
    def guard():
        host = (urlparse("//" + (request.host or "")).hostname or "").lower()
        if not token and host not in hosts:
            abort(403, "unexpected Host header; start with --allowed-host or use a token")
        if request.endpoint in ("login", "static"):
            return None
        if not _authed():
            if request.path.startswith("/api/"):
                abort(401)
            return redirect("/login")
        # Cookie-based (browser) writes need same origin + CSRF token; bearer-token API clients do not.
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _bearer_ok():
            origin = request.headers.get("Origin")
            if origin and urlparse(origin).netloc != request.host:
                abort(403, "cross-origin request")
            sent = request.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(sent.encode(), session.get("csrf", "\x00").encode()):
                abort(403, "missing or invalid CSRF token")
        return None

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def _csrf() -> str:
        if "csrf" not in session:
            session["csrf"] = pysecrets.token_urlsafe(32)
        return session["csrf"]

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not token:
            return redirect("/")
        error = None
        if request.method == "POST":
            if hmac.compare_digest(request.form.get("token", "").encode(), token.encode()):
                session.clear()
                session["auth"] = True
                return redirect("/")
            error = "Wrong token."
        return render_template("login.html", error=error, asset_v=asset_v)

    # -- pages and read API -----------------------------------------------------------------
    def _list(name: str) -> Optional[list[str]]:
        vals = [v for v in request.args.get(name, "").split(",") if v]
        return vals or None

    def metrics_for(run_id: str, providers=None, topics=None, target=None) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            abort(404, f"run {run_id} not found")
        key = f"{run_id}:{run['status']}:{run.get('finished_at')}:{providers}:{topics}:{target}"
        if run["status"] == "running" or key not in cache:
            if len(cache) > 100:
                cache.clear()
            cache[key] = compute_metrics(run, store.answers(run_id), providers=providers, topics=topics, target=target)
        return cache[key]

    @app.get("/")
    def index():
        return render_template("index.html", asset_v=asset_v, csrf=_csrf())

    @app.get("/api/settings")
    def api_settings():
        return jsonify({"read_only": read_only, "can_run": can_run, "can_edit_keys": can_edit_keys,
                        "keychain": keychain_available(), "auth": bool(token)})

    @app.get("/api/runs")
    def api_runs():
        return jsonify(store.list_runs())

    @app.get("/api/run/<run_id>")
    def api_run(run_id: str):
        if run_id == "latest":
            run_id = store.latest_run_id() or ""
            if not run_id:
                return jsonify({"empty": True})
        filters = (_list("providers"), _list("topics"), request.args.get("target") or None)
        m = metrics_for(run_id, *filters)
        prev_id = previous_run_id(store, m["run"])
        delta = compare(m, metrics_for(prev_id, *filters)) if prev_id else None
        return jsonify({**m, "delta": delta})

    @app.get("/api/run/<run_id>/answers")
    def api_answers(run_id: str):
        if not store.get_run(run_id):
            abort(404)
        return jsonify(store.answers(run_id))

    @app.get("/api/answer/<int:answer_id>")
    def api_answer(answer_id: int):
        a = store.get_answer(answer_id)
        if not a:
            abort(404)
        return jsonify(a)

    @app.get("/api/trend")
    def api_trend():
        brand = request.args.get("brand")
        runs = [r for r in store.list_runs() if r["status"] in ("done", "aborted") and (not brand or r["brand"] == brand)]
        ms = [metrics_for(r["id"], _list("providers"), _list("topics"), request.args.get("target") or None)
              for r in runs[:30]]
        return jsonify(trend(ms) if ms else {"points": [], "series": {}, "target": None})

    @app.delete("/api/run/<run_id>")
    def api_delete(run_id: str):
        if read_only:
            abort(403, "read-only dashboard")
        if not store.get_run(run_id):
            abort(404)
        store.delete_run(run_id)
        cache.clear()
        return jsonify({"deleted": run_id})

    # -- keys (write-only) ------------------------------------------------------------------
    def _cfg():
        from ..config import load_config
        return load_config(config_path)

    def _key_names(cfg) -> list[str]:
        from ..config import DEFAULT_KEY_ENV
        names = cfg.required_secrets(include_disabled=True)
        for n in [*DEFAULT_KEY_ENV.values(), "DATAFORSEO_PASSWORD"]:
            if n and n not in names:
                names.append(n)
        return names

    @app.get("/api/keys")
    def api_keys():
        if config_path is None:
            return jsonify({"keys": [], "can_edit": False})
        cfg = _cfg()
        needed = set(cfg.required_secrets())
        out = []
        for name in _key_names(cfg):
            users = sorted({p.id.split(":")[0] for p in cfg.providers if name in p.secret_names and p.enabled})
            analyst = cfg.provider(cfg.analysis.provider) if cfg.analysis.provider else None
            if analyst and name in analyst.secret_names and analyst.id not in users:
                users.append("analyst" if analyst.id == "analyst" else f"analyst ({analyst.id})")
            out.append({"name": name, "source": secret_source(name, cfg.dotenv_path), "needed": name in needed,
                        "used_by": users})
        return jsonify({"keys": out, "can_edit": can_edit_keys, "keychain": keychain_available()})

    @app.post("/api/keys")
    def api_keys_set():
        if not can_edit_keys:
            abort(403, "key editing is only available on a local, writable dashboard")
        body = request.get_json(silent=True) or {}
        name, value = str(body.get("name", "")), str(body.get("value", ""))
        cfg = _cfg()
        if not valid_name(name) or name not in _key_names(cfg):
            abort(400, "unknown key name")
        shadowed = shadowed_by_env(name, cfg.dotenv_path)
        try:
            where = set_secret(name, value, str(body.get("store") or "auto"), cfg.dotenv_path)
        except (ValueError, RuntimeError) as e:
            return jsonify({"error": str(e)}), 400
        out = {"saved": name, "store": where}
        if shadowed:
            out["warning"] = (f"{name} is also set as an environment variable where the dashboard was started; "
                              "that value wins on the next start until you remove it.")
        return jsonify(out)

    @app.delete("/api/keys/<name>")
    def api_keys_delete(name: str):
        if not can_edit_keys:
            abort(403, "key editing is only available on a local, writable dashboard")
        cfg = _cfg()
        if not valid_name(name) or name not in _key_names(cfg):
            abort(400, "unknown key name")
        return jsonify({"deleted": name, "from": delete_secret(name, cfg.dotenv_path)})

    # -- Run now ----------------------------------------------------------------------------
    @app.get("/api/job")
    def api_job():
        with job_lock:
            return jsonify({**job, "log": job["log"][-15:], "can_run": can_run})

    @app.post("/api/job")
    def api_job_start():
        if not can_run:
            abort(403, "runs cannot be started from this dashboard")
        body = request.get_json(silent=True) or {}
        with job_lock:
            if job["running"]:
                return jsonify({"error": "a run is already in progress"}), 409
            job.update(running=True, done=0, total=0, run_id=None, log=[], error=None)

        def work() -> None:
            from ..runner import run_tracking

            def log(line: str) -> None:
                with job_lock:
                    job["log"].append(line)
                    if line.startswith("Run "):
                        job["run_id"] = line.split()[1].rstrip(":")

            def progress(done: int, total: int) -> None:
                with job_lock:
                    job["done"], job["total"] = done, total

            secrets: list[str] = []
            try:
                cfg = _cfg()
                secrets = known_values(cfg.required_secrets(include_disabled=True))
                run_tracking(cfg, providers=body.get("providers") or None, limit=body.get("limit") or None,
                             notes=body.get("notes") or "dashboard", log=log, store=store, on_progress=progress)
            except Exception as e:  # shown in the UI: scrub the actual key values, not just key-like strings
                with job_lock:
                    job["error"] = redact(f"{type(e).__name__}: {e}", secrets)
            finally:
                with job_lock:
                    job["running"] = False
                cache.clear()

        threading.Thread(target=work, daemon=True).start()
        return jsonify({"started": True})

    return app
