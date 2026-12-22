"""Contrat commun à tous les runners : un runner exécute UNE commande dans un environnement isolé et rend le résultat.
La passerelle ne fait jamais tourner de code utilisateur : elle délègue toujours à un runner."""
from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# États de disponibilité affichés tels quels (jamais de statut fictif)
AVAILABLE, UNAVAILABLE, MISCONFIGURED, STARTING = "available", "unavailable", "misconfigured", "starting"


@dataclass
class RunSpec:
    run_id: str
    session_id: str
    runtime: str                       # "python" | "node"
    argv: List[str]                    # commande exécutée dans /work
    files_tar: bytes = b""             # projet (tar de fichiers réguliers uniquement), extrait dans /work
    env: Dict[str, str] = field(default_factory=dict)
    stdin: str = ""
    kind: str = "exec"                 # check | exec | test | install
    timeout_s: int = 10
    memory_mb: int = 256
    cpus: float = 0.5
    max_processes: int = 64
    max_output_bytes: int = 262144
    max_file_bytes: int = 2 * 1024 * 1024
    disk_mb: int = 64
    tmp_mb: int = 32
    network: str = "none"              # "none" | "proxy" (installation via le proxy de dépendances uniquement)
    deps: str = "none"                 # "none" | "ro" | "rw" : volume de dépendances de la session, monté sur /deps
    proxy_url: str = ""
    install_network: str = ""

    def deps_key(self) -> str:
        return "d" + hashlib.sha256(self.session_id.encode()).hexdigest()[:20]

    def public(self) -> dict:
        return {"run_id": self.run_id, "runtime": self.runtime, "kind": self.kind, "timeout_s": self.timeout_s,
                "memory_mb": self.memory_mb, "cpus": self.cpus, "max_processes": self.max_processes,
                "network": self.network, "deps": self.deps}


@dataclass
class RunResult:
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    duration_s: float = 0.0
    timed_out: bool = False
    oom_killed: bool = False
    signal: Optional[int] = None
    output_limit_hit: bool = False
    runner_error: Optional[str] = None   # panne d'infrastructure : ce n'est PAS une erreur du code testé
    isolation: str = ""

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "RunResult":
        r = cls()
        for k in r.__dict__:
            if k in d:
                setattr(r, k, d[k])
        return r


@dataclass
class RunnerHealth:
    state: str
    detail: str = ""
    isolation: str = ""
    production_grade: bool = False
    languages: List[str] = field(default_factory=list)
    runtime: dict = field(default_factory=dict)
    latency_ms: Optional[int] = None

    @property
    def available(self) -> bool:
        return self.state == AVAILABLE

    def to_dict(self) -> dict:
        return {"state": self.state, "detail": self.detail, "isolation": self.isolation,
                "production_grade": self.production_grade, "languages": self.languages,
                "runtime": self.runtime, "latency_ms": self.latency_ms}


class Runner:
    name = "base"
    isolation_level = "none"
    production_grade = False

    def health(self) -> RunnerHealth:  # pragma: no cover
        raise NotImplementedError

    def run(self, spec: RunSpec) -> RunResult:  # pragma: no cover
        raise NotImplementedError

    def cleanup_session(self, session_id: str) -> None:
        """Supprime les volumes/dossiers de dépendances de la session."""

    def cleanup_all(self) -> None:
        """Supprime tout ce que ce runner a créé (arrêt du service)."""


class CachedHealth:
    """Évite de sonder l'infrastructure à chaque requête ; tant que la première sonde n'est pas finie : « starting »."""

    def __init__(self, probe, ttl: float = 5.0):
        self._probe, self._ttl = probe, ttl
        self._lock = threading.Lock()
        self._value: Optional[RunnerHealth] = None
        self._at = 0.0

    def get(self, force: bool = False) -> RunnerHealth:
        now = time.time()
        if not force and self._value is not None and now - self._at < self._ttl:
            return self._value
        if not self._lock.acquire(blocking=False):
            return self._value or RunnerHealth(STARTING, "première vérification du runner en cours")
        try:
            t0 = time.time()
            try:
                h = self._probe()
            except Exception as exc:  # une sonde ne doit jamais faire tomber le service
                h = RunnerHealth(UNAVAILABLE, f"sonde en échec ({type(exc).__name__})")
            if h.latency_ms is None:
                h.latency_ms = int((time.time() - t0) * 1000)
            self._value, self._at = h, time.time()
            return h
        finally:
            self._lock.release()


BASE_PATH = "/usr/local/bin:/usr/bin:/bin"


def base_env(spec: RunSpec, extra_path: str = "") -> Dict[str, str]:
    """Environnement du programme : construit à partir de RIEN (aucune variable du serveur n'est héritée)."""
    path = BASE_PATH + (":" + extra_path if extra_path else "")
    env = {
        "PATH": path, "HOME": "/work", "TMPDIR": "/tmp", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1", "CI": "1",
        "npm_config_cache": "/tmp/.npm", "npm_config_update_notifier": "false", "npm_config_fund": "false",
        "npm_config_audit": "false",
    }
    if spec.deps != "none":
        env["PYTHONPATH"] = "/deps/py"
        env["NODE_PATH"] = "/deps/node/node_modules"
    if spec.runtime == "node":
        env["NODE_OPTIONS"] = f"--max-old-space-size={max(32, int(spec.memory_mb * 0.7))}"
    env.update(spec.env or {})
    for k in [k for k in env if k.startswith("MCE_")]:
        del env[k]
    return env
