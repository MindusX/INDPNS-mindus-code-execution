"""API Gateway (Flask). Aucune exécution de code utilisateur ici : la passerelle valide, authentifie, applique les quotas
et délègue au moteur, qui délègue au runner isolé."""
from __future__ import annotations

import logging
import mimetypes
import re
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from functools import wraps
from typing import Optional

from flask import Flask, Response, g, jsonify, request
from werkzeug.exceptions import HTTPException

from .. import schemas as S
from ..auth import KeyStore, bearer_token
from ..engine import Ctx, Engine
from ..errors import (ApiError, BadRequest, Forbidden, Misconfigured, NotFound, PayloadTooLarge, RateLimited, Unauthorized)
from ..logging_setup import log_fields, register_secrets, request_id_var, session_id_var, setup_logging
from ..metrics import Metrics
from ..openapi import SWAGGER_HTML, build_spec
from ..runners import build_runner
from ..runners.base import Runner
from ..security import SecurityEvents
from ..config import Settings, load_settings
from ..version import API_VERSION, __version__

logger = logging.getLogger("mce.gateway")
_RID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_USER = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
_MIME = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
         ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon",
         ".txt": "text/plain; charset=utf-8", ".woff2": "font/woff2", ".woff": "font/woff", ".map": "application/json"}


class RateLimiter:
    def __init__(self, per_minute: int):
        self.limit = per_minute
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> Optional[int]:
        now = time.time()
        with self._lock:
            q = self._hits[key]
            while q and q[0] < now - 60:
                q.popleft()
            if len(q) >= self.limit:
                return max(1, int(60 - (now - q[0])))
            q.append(now)
            if len(self._hits) > 5000:
                for k in [k for k, v in self._hits.items() if not v or v[-1] < now - 60]:
                    del self._hits[k]
        return None


def create_app(settings: Optional[Settings] = None, runner: Optional[Runner] = None, start_janitor: bool = True) -> Flask:
    settings = settings or load_settings()
    setup_logging(settings.log_level)
    register_secrets(list(settings.all_user_keys) + list(settings.admin_keys) + [settings.runner_api_token])
    app = Flask(__name__)
    app.json.sort_keys = False
    app.config["MAX_CONTENT_LENGTH"] = int(settings.max_project_size_mb * 1.5 * 1024 * 1024) + 2 * 1024 * 1024
    keys = KeyStore(settings.all_user_keys, settings.admin_keys)
    metrics, events = Metrics(), SecurityEvents()
    engine = Engine(settings, runner or build_runner(settings), metrics, events)
    limiter = RateLimiter(settings.rate_limit_per_minute)
    app.extensions["mce"] = {"engine": engine, "keys": keys, "settings": settings, "metrics": metrics, "events": events}
    for p in settings.problems():
        log_fields(logger, logging.ERROR if p["blocking"] else logging.WARNING, f"configuration : {p['code']} — {p['message']}", code=p["code"])
    log_fields(logger, logging.INFO, "service démarré", version=__version__, env=settings.app_env, runner_backend=settings.runner_backend)

    if start_janitor:
        def janitor():
            while True:
                time.sleep(30)
                try:
                    n = engine.store.sweep()
                    if n:
                        log_fields(logger, logging.INFO, "sessions expirées nettoyées", count=n)
                except Exception:
                    logger.exception("janitor")
        threading.Thread(target=janitor, daemon=True, name="mce-janitor").start()

    # ------------------------------------------------------------------ cycle de requête
    @app.before_request
    def _begin():
        rid = request.headers.get("X-Request-Id", "")
        g.rid = rid if _RID.match(rid) else uuid.uuid4().hex[:16]
        g.t0 = time.time()
        g.principal = "-"
        request_id_var.set(g.rid)
        session_id_var.set("-")

    @app.after_request
    def _end(resp: Response):
        resp.headers["X-Request-Id"] = getattr(g, "rid", "-")
        if not request.path.startswith("/preview/") and request.path != "/docs":
            resp.headers.setdefault("Cache-Control", "no-store")
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("X-Frame-Options", "DENY")
            resp.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.path not in ("/health", "/healthz"):
            log_fields(logger, logging.INFO, "requête", method=request.method, path=request.path, status=resp.status_code,
                       ms=int((time.time() - getattr(g, "t0", time.time())) * 1000), principal=getattr(g, "principal", "-"))
        return resp

    def ok(result, status=200):
        return jsonify({"ok": True, "request_id": g.rid, "result": result}), status

    def fail(err: ApiError):
        body = {"ok": False, "request_id": g.rid, "error": err.to_dict()}
        resp = jsonify(body)
        resp.status_code = err.status
        for k, v in (err.headers or {}).items():
            resp.headers[k] = v
        return resp

    @app.errorhandler(ApiError)
    def _api_error(e: ApiError):
        return fail(e)

    @app.errorhandler(HTTPException)
    def _http_error(e: HTTPException):
        if e.code == 413:
            return fail(PayloadTooLarge("Requête trop volumineuse."))
        err = ApiError(e.description or e.name)
        err.status, err.code = e.code or 500, {404: "not_found", 405: "method_not_allowed", 415: "unsupported_media_type"}.get(e.code, "http_error")
        return fail(err)

    @app.errorhandler(Exception)
    def _unexpected(e: Exception):
        logger.exception("erreur interne")
        metrics.inc("internal_errors")
        return fail(ApiError("Erreur interne du service.", code="internal_error"))

    # ------------------------------------------------------------------ authentification / quotas
    def auth(admin: bool = False):
        def deco(fn):
            @wraps(fn)
            def wrapper(*a, **kw):
                blocking = settings.blocking_problems("service")
                if blocking:
                    raise Misconfigured("Service mal configuré : " + "; ".join(p["code"] for p in blocking) + " (voir /health/ready).")
                if admin and not keys.has_admins:
                    raise Forbidden("Routes d'administration désactivées (ADMIN_API_KEYS non défini).")
                token = bearer_token(request.headers.get("Authorization", ""), request.headers.get("X-API-Key", ""))
                who = keys.authenticate(token, want_admin=admin)
                if not who:
                    metrics.inc("auth_failures")
                    events.record("auth_failure", request.remote_addr or "", f"{request.method} {request.path}")
                    raise Unauthorized("Clé API absente ou invalide.", headers={"WWW-Authenticate": 'Bearer realm="mindus-code-execution"'})
                end_user = request.headers.get("X-End-User", "default")
                if not _USER.match(end_user):
                    raise BadRequest("En-tête X-End-User invalide (1 à 64 caractères : lettres, chiffres, . _ : @ -).")
                g.principal = who.name
                g.ctx = Ctx(g.rid, who.name, end_user)
                wait = limiter.check(g.ctx.owner)
                if wait:
                    metrics.inc("rate_limited")
                    raise RateLimited("Trop de requêtes : ralentissez.", headers={"Retry-After": str(wait)})
                return fn(*a, **kw)
            return wrapper
        return deco

    def body(schema) -> dict:
        if request.method in ("POST", "PUT") and not (request.is_json or request.get_data(cache=True)):
            data = {}
        else:
            data = request.get_json(silent=True)
            if data is None:
                raise BadRequest("Corps JSON invalide ou en-tête Content-Type: application/json manquant.")
        return S.parse(schema, data)

    # ------------------------------------------------------------------ santé / documentation
    @app.get("/health")
    @app.get("/healthz")
    def health():
        return jsonify({"status": "ok", "service": "mindus-code-execution", "version": __version__})

    @app.get("/health/ready")
    def ready():
        r = engine.ready()
        return jsonify({"ok": r["ready"], **r}), (200 if r["ready"] else 503)

    @app.get("/")
    def index():
        return jsonify({"service": "mindus-code-execution", "version": __version__, "api": f"/api/{API_VERSION}", "docs": "/docs",
                        "openapi": "/openapi.json", "health": "/health", "ready": "/health/ready"})

    @app.get("/openapi.json")
    def openapi_json():
        return jsonify(build_spec(settings.public_url))

    @app.get("/docs")
    def docs():
        resp = Response(SWAGGER_HTML, mimetype="text/html")
        resp.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'unsafe-inline' https://cdn.jsdelivr.net; "
                                                   "style-src 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://cdn.jsdelivr.net; "
                                                   "connect-src 'self'; frame-ancestors 'none'")
        return resp

    # ------------------------------------------------------------------ API v1
    P = f"/api/{API_VERSION}"

    @app.get(f"{P}/capabilities")
    @auth()
    def capabilities():
        return ok(engine.capabilities())

    @app.post(f"{P}/analyze")
    @auth()
    def analyze():
        return ok(engine.analyze(g.ctx, body(S.AnalyzeRequest)))

    @app.post(f"{P}/execute")
    @auth()
    def execute():
        return ok(engine.execute(g.ctx, body(S.ExecuteRequest)))

    @app.post(f"{P}/dependencies/install")
    @auth()
    def install():
        return ok(engine.install_dependencies(g.ctx, body(S.InstallRequest)))

    @app.post(f"{P}/tests/run")
    @auth()
    def tests_run():
        return ok(engine.run_tests(g.ctx, body(S.TestsRequest)))

    @app.post(f"{P}/validate")
    @auth()
    def validate():
        return ok(engine.validate(g.ctx, body(S.ValidateRequest)))

    @app.post(f"{P}/errors/analyze")
    @auth()
    def errors_analyze():
        return ok(engine.analyze_errors(g.ctx, body(S.ErrorsRequest)))

    @app.post(f"{P}/preview")
    @auth()
    def preview():
        return ok(engine.preview(g.ctx, body(S.PreviewRequest)), 201)

    @app.post(f"{P}/cleanup")
    @auth()
    def cleanup():
        return ok(engine.cleanup(g.ctx, body(S.CleanupRequest)))

    @app.get(f"{P}/sessions/<sid>")
    @auth()
    def session_get(sid):
        return ok(engine.session_info(g.ctx, _sid(sid)))

    @app.get(f"{P}/sessions/<sid>/report")
    @auth()
    def session_report(sid):
        return ok(engine.report(g.ctx, _sid(sid)))

    @app.put(f"{P}/sessions/<sid>/files")
    @auth()
    def session_files(sid):
        return ok(engine.put_files(g.ctx, _sid(sid), body(S.PutFilesRequest)))

    @app.delete(f"{P}/sessions/<sid>")
    @auth()
    def session_delete(sid):
        return ok(engine.cleanup(g.ctx, {"scope": "session", "session_id": _sid(sid)}))

    @app.get(f"{P}/admin/health")
    @auth(admin=True)
    def admin_health():
        return ok(engine.admin_health(keys))

    def _sid(sid: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", sid or ""):
            raise NotFound("Session introuvable ou expirée.")
        return sid

    # ------------------------------------------------------------------ aperçu statique (CSP stricte, jeton aléatoire, expiration)
    @app.get("/preview/<pid>/<token>/<path:rel>")
    def preview_serve(pid, token, rel):
        rec = engine.previews.get(pid, token)
        if not rec:
            return Response("Aperçu introuvable ou expiré.", status=404, mimetype="text/plain")
        from ..security import normalize_path
        try:
            path = normalize_path(rel)
        except ValueError:
            return Response("Chemin invalide.", status=400, mimetype="text/plain")
        data = rec["files"].get(path)
        if data is None:
            return Response("Fichier introuvable dans l'aperçu.", status=404, mimetype="text/plain")
        ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
        resp = Response(data, mimetype=(_MIME.get(ext) or "application/octet-stream").split(";")[0],
                        content_type=_MIME.get(ext) or "application/octet-stream")
        fa = settings.preview_frame_ancestors or "'self'"
        resp.headers["Content-Security-Policy"] = (
            "sandbox allow-scripts allow-forms allow-popups; default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' data: blob:; connect-src 'none'; form-action 'none'; "
            f"base-uri 'none'; frame-ancestors {fa}")
        resp.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
                             "Cross-Origin-Resource-Policy": "same-origin"})
        return resp

    return app
