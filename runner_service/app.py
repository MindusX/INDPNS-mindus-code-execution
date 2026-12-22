"""Service runner indépendant : à déployer sur une machine/VM qui offre Docker (idéalement gVisor ou une microVM).
La passerelle (Hugging Face Space) l'appelle en HTTPS avec RUNNER_API_TOKEN. Ce service ne fait JAMAIS confiance aux limites
envoyées par la passerelle : il applique ses propres plafonds (RUNNER_MAX_*)."""
from __future__ import annotations

import base64
import binascii
import hmac
import logging
import os
import re
import threading
from typing import Optional

from flask import Flask, jsonify, request

from mindus_code_execution import schemas as S
from mindus_code_execution.config import Settings, load_settings
from mindus_code_execution.logging_setup import register_secrets, setup_logging
from mindus_code_execution.runners.base import AVAILABLE, MISCONFIGURED, Runner, RunnerHealth, RunSpec
from mindus_code_execution.runners.tarutil import validate_tar
from mindus_code_execution.security import sanitize_env

logger = logging.getLogger("mce.runner_service")

SpecSchema = S.Obj({
    "run_id": S.Field(S.Str(1, 64, r"[A-Za-z0-9_-]+"), required=True), "session_id": S.Field(S.Str(8, 64, r"[A-Za-z0-9_-]+"), required=True),
    "runtime": S.Field(S.Str(enum=("python", "node")), required=True), "argv": S.Field(S.Arr(S.Str(0, 20000), max_items=64, min_items=1), required=True),
    "env": S.Field(S.StrMap(S.Str(0, 2000), max_items=40)), "stdin": S.Field(S.Str(0, 200_000)),
    "kind": S.Field(S.Str(enum=("check", "exec", "test", "install"))), "timeout_s": S.Field(S.Int(1, 3600)),
    "memory_mb": S.Field(S.Int(16, 65536)), "cpus": S.Field(S.Num(0.1, 64)), "max_processes": S.Field(S.Int(4, 4096)),
    "max_output_bytes": S.Field(S.Int(1024, 16_000_000)), "max_file_bytes": S.Field(S.Int(1024, 512_000_000)),
    "disk_mb": S.Field(S.Int(8, 4096)), "tmp_mb": S.Field(S.Int(8, 2048)), "network": S.Field(S.Str(enum=("none", "proxy"))),
    "deps": S.Field(S.Str(enum=("none", "ro", "rw"))), "proxy_url": S.Field(S.Str(0, 500)), "install_network": S.Field(S.Str(0, 100)),
}, name="RunnerSpec")
RunBody = S.Obj({"spec": S.Field(SpecSchema, required=True), "files_tar_b64": S.Field(S.Str(0, 40_000_000), required=True)})
CleanBody = S.Obj({"session_id": S.Field(S.Str(8, 64, r"[A-Za-z0-9_-]+"), required=True)})


def _cap(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def create_runner_app(settings: Optional[Settings] = None, runner: Optional[Runner] = None) -> Flask:
    settings = settings or load_settings()
    setup_logging(settings.log_level)
    token = settings.runner_api_token
    register_secrets([token])
    if runner is None:
        backend = (os.environ.get("RUNNER_SERVICE_BACKEND") or "docker").lower()
        if backend == "docker":
            from mindus_code_execution.runners.docker import DockerRunner
            runner = DockerRunner(settings)
        elif backend == "namespace" and os.environ.get("RUNNER_ALLOW_DEV_BACKEND") == "1":
            from mindus_code_execution.runners.namespace import NamespaceRunner
            runner = NamespaceRunner(settings)
        else:
            from mindus_code_execution.runners.factory import UnavailableRunner
            runner = UnavailableRunner(MISCONFIGURED, "RUNNER_SERVICE_BACKEND doit être « docker » (« namespace » exige RUNNER_ALLOW_DEV_BACKEND=1, développement uniquement)")
    caps = {"timeout": _cap("RUNNER_MAX_TIMEOUT", 300), "memory_mb": _cap("RUNNER_MAX_MEMORY_MB", 1024), "processes": _cap("RUNNER_MAX_PROCESSES", 256),
            "output": _cap("RUNNER_MAX_OUTPUT_KB", 1024) * 1024, "tar_mb": _cap("RUNNER_MAX_TAR_MB", 25), "disk_mb": _cap("RUNNER_MAX_DISK_MB", 512),
            "cpus": float(os.environ.get("RUNNER_MAX_CPUS", "2"))}
    sem = threading.BoundedSemaphore(_cap("RUNNER_MAX_CONCURRENT", 4))
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = caps["tar_mb"] * 2 * 1024 * 1024
    app.extensions["runner"] = runner

    def authed() -> bool:
        h = request.headers.get("Authorization", "")
        given = h[7:].strip() if h.lower().startswith("bearer ") else ""
        return bool(token) and hmac.compare_digest(given.encode(), token.encode())

    def err(status, code, msg):
        return jsonify({"ok": False, "error": {"code": code, "message": msg}}), status

    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.get("/runner/v1/health")
    def health():
        if not authed():
            return err(401, "unauthorized", "clé invalide")
        h: RunnerHealth = runner.health()
        d = h.to_dict()
        if not token:
            d.update(state=MISCONFIGURED, detail="RUNNER_API_TOKEN non défini")
        return jsonify(d)

    @app.post("/runner/v1/run")
    def run():
        if not authed():
            return err(401, "unauthorized", "clé invalide")
        data = request.get_json(silent=True)
        try:
            data = RunBody.validate(data)
            raw = base64.b64decode(data["files_tar_b64"], validate=True)
            validate_tar(raw, caps["tar_mb"] * 1024 * 1024)
            env = sanitize_env(data["spec"].get("env"), 40) if data["spec"].get("env") else {}
        except S.Invalid as e:
            return err(400, "invalid_request", "; ".join(f"{x['path']}: {x['message']}" for x in e.errors[:5]))
        except (binascii.Error, ValueError) as e:
            return err(400, "invalid_request", f"archive refusée : {e}")
        except Exception as e:  # sanitize_env lève des ApiError
            return err(422, "blocked_by_security", getattr(e, "message", "requête refusée"))
        sp = data["spec"]
        spec = RunSpec(run_id=sp["run_id"], session_id=sp["session_id"], runtime=sp["runtime"], argv=sp["argv"], files_tar=raw, env=env,
                       stdin=sp.get("stdin", ""), kind=sp.get("kind", "exec"),
                       timeout_s=min(sp.get("timeout_s", 10), caps["timeout"]), memory_mb=min(sp.get("memory_mb", 256), caps["memory_mb"]),
                       cpus=min(sp.get("cpus", 0.5), caps["cpus"]), max_processes=min(sp.get("max_processes", 64), caps["processes"]),
                       max_output_bytes=min(sp.get("max_output_bytes", 262144), caps["output"]), max_file_bytes=min(sp.get("max_file_bytes", 2 << 20), 64 << 20),
                       disk_mb=min(sp.get("disk_mb", 64), caps["disk_mb"]), tmp_mb=min(sp.get("tmp_mb", 32), 512), network=sp.get("network", "none"),
                       deps=sp.get("deps", "none"), proxy_url=sp.get("proxy_url", ""), install_network=sp.get("install_network", ""))
        if not sem.acquire(timeout=5):
            return err(429, "busy", "runner saturé")
        try:
            res = runner.run(spec)
        finally:
            sem.release()
        logger.info("run %s kind=%s exit=%s timed_out=%s", spec.run_id, spec.kind, res.exit_code, res.timed_out)
        return jsonify({"ok": True, "result": res.to_dict()})

    @app.post("/runner/v1/cleanup")
    def cleanup():
        if not authed():
            return err(401, "unauthorized", "clé invalide")
        try:
            d = CleanBody.validate(request.get_json(silent=True))
        except S.Invalid:
            return err(400, "invalid_request", "session_id invalide")
        runner.cleanup_session(d["session_id"])
        return jsonify({"ok": True})

    return app


app = None
if os.environ.get("RUNNER_SERVICE_AUTOSTART", "1") == "1" and __name__ != "__main__":
    try:
        app = create_runner_app()
    except Exception:  # pragma: no cover
        app = None
