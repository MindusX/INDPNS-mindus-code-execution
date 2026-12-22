"""Configuration par variables d'environnement. Aucune clé n'a de valeur par défaut ; rien de secret n'est exposé."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Tuple

DEV, PROD = "development", "production"
RUNNER_BACKENDS = ("none", "docker", "remote", "namespace")
KEY_MIN_LEN_PROD = 24
VALID_CHECKS = ("analysis", "execution", "tests")


def _int(env: Mapping[str, str], name: str, default: int, lo: int = 0, hi: int = 10**9) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(lo, min(hi, int(raw)))
    except ValueError:
        return default


def _float(env: Mapping[str, str], name: str, default: float, lo: float = 0.0, hi: float = 1e6) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(lo, min(hi, float(raw)))
    except ValueError:
        return default


def _bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = (env.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _list(env: Mapping[str, str], name: str) -> List[str]:
    return [p.strip() for p in (env.get(name) or "").replace("\n", ",").split(",") if p.strip()]


@dataclass(frozen=True)
class Settings:
    app_env: str = DEV
    port: int = 7860
    public_url: str = ""
    log_level: str = "INFO"
    # --- authentification (jamais affichée)
    api_keys: Tuple[str, ...] = field(default=(), repr=False)
    forge_token: str = field(default="", repr=False)
    admin_keys: Tuple[str, ...] = field(default=(), repr=False)
    # --- runner
    runner_backend: str = "none"
    runner_endpoint: str = ""
    runner_api_token: str = field(default="", repr=False)
    runner_timeout_margin: int = 15
    docker_bin: str = "docker"
    docker_runtime: str = ""
    docker_python_image: str = "mindus-ce-python:1"
    docker_node_image: str = "mindus-ce-node:1"
    docker_install_network: str = ""
    docker_seccomp_profile: str = ""
    # --- limites
    execution_timeout: int = 10
    max_execution_timeout: int = 60
    default_memory_mb: int = 256
    max_memory_mb: int = 512
    default_cpu: float = 0.5
    max_cpu: float = 1.0
    max_file_size_mb: int = 2
    max_project_size_mb: int = 10
    max_files: int = 300
    max_processes: int = 64
    max_output_kb: int = 256
    max_disk_mb: int = 64
    # --- sessions / quotas
    max_concurrent_sessions: int = 50
    max_sessions_per_user: int = 5
    max_concurrent_runs: int = 2
    run_queue_wait_seconds: int = 20
    session_ttl_seconds: int = 1800
    rate_limit_per_minute: int = 120
    max_repair_attempts: int = 5
    project_time_budget_seconds: int = 900
    required_checks: Tuple[str, ...] = ("analysis", "execution")
    # --- réseau / dépendances
    network_access_enabled: bool = False
    dependency_proxy_url: str = ""
    dependency_pip_index_url: str = ""
    dependency_npm_registry_url: str = ""
    dependency_allowlist: Tuple[str, ...] = ()
    dependency_denylist: Tuple[str, ...] = ()
    max_dependencies: int = 60
    install_timeout: int = 180
    # --- aperçu
    preview_ttl_seconds: int = 900
    preview_public_url: str = ""
    preview_frame_ancestors: str = "'self'"

    @property
    def production(self) -> bool:
        return self.app_env == PROD

    @property
    def pip_index_url(self) -> str:
        if self.dependency_pip_index_url:
            return self.dependency_pip_index_url
        base = self.dependency_proxy_url
        return base if base.rstrip("/").endswith("/simple") else (base + "/simple" if base else "")

    @property
    def npm_registry_url(self) -> str:
        return self.dependency_npm_registry_url or self.dependency_proxy_url

    @property
    def all_user_keys(self) -> Tuple[str, ...]:
        keys = list(self.api_keys)
        if self.forge_token:
            keys.append(f"forge:{self.forge_token}")
        return tuple(keys)

    def problems(self) -> List[dict]:
        """Problèmes de configuration, sans aucune valeur secrète. blocking=True : le service refuse de travailler."""
        out: List[dict] = []

        def add(code, msg, blocking, scope="service"):
            out.append({"code": code, "message": msg, "blocking": blocking, "scope": scope})

        if self.app_env not in (DEV, PROD):
            add("APP_ENV_INVALID", "APP_ENV doit valoir 'development' ou 'production'.", True)
        if not self.all_user_keys:
            add("API_KEYS_MISSING", "Définir API_KEYS et/ou MINDUS_FORGE_API_TOKEN (au moins une clé).", True)
        if self.production:
            for label, k in self._named_keys():
                if len(k) < KEY_MIN_LEN_PROD:
                    add("API_KEY_TOO_SHORT", f"La clé « {label} » fait moins de {KEY_MIN_LEN_PROD} caractères (production).", True)
        if not self.admin_keys:
            add("ADMIN_KEYS_MISSING", "ADMIN_API_KEYS non défini : les routes /api/v1/admin/* sont désactivées.", False)
        if self.runner_backend not in RUNNER_BACKENDS:
            add("RUNNER_BACKEND_INVALID", f"RUNNER_BACKEND doit être l'une de {', '.join(RUNNER_BACKENDS)}.", True, "runner")
        elif self.runner_backend == "none":
            add("RUNNER_NOT_CONFIGURED", "RUNNER_BACKEND=none : analyse statique seulement, aucune exécution possible.", False, "runner")
        elif self.runner_backend == "namespace" and self.production:
            add("UNSAFE_RUNNER_IN_PRODUCTION",
                "Le backend 'namespace' est réservé au développement : il n'offre pas une isolation suffisante en production.", True, "runner")
        elif self.runner_backend == "remote":
            if not self.runner_endpoint:
                add("RUNNER_ENDPOINT_MISSING", "RUNNER_ENDPOINT est obligatoire avec RUNNER_BACKEND=remote.", True, "runner")
            elif self.production and not self.runner_endpoint.startswith("https://"):
                add("RUNNER_ENDPOINT_NOT_HTTPS", "RUNNER_ENDPOINT doit être en https:// en production.", True, "runner")
            if not self.runner_api_token:
                add("RUNNER_API_TOKEN_MISSING", "RUNNER_API_TOKEN est obligatoire avec RUNNER_BACKEND=remote.", True, "runner")
        if self.network_access_enabled and not self.dependency_proxy_url:
            add("DEPENDENCY_PROXY_MISSING",
                "NETWORK_ACCESS_ENABLED=true exige DEPENDENCY_PROXY_URL : aucun accès Internet direct n'est jamais accordé.", True, "runner")
        if self.dependency_proxy_url and self.production and not self.dependency_proxy_url.startswith("https://"):
            add("DEPENDENCY_PROXY_NOT_HTTPS", "DEPENDENCY_PROXY_URL doit être en https:// en production.", False, "runner")
        if self.execution_timeout > self.max_execution_timeout:
            add("TIMEOUT_INCONSISTENT", "EXECUTION_TIMEOUT dépasse MAX_EXECUTION_TIMEOUT.", False)
        bad = [c for c in self.required_checks if c not in VALID_CHECKS]
        if bad:
            add("REQUIRED_CHECKS_INVALID", f"REQUIRED_CHECKS contient des valeurs inconnues : {', '.join(bad)}.", True)
        return out

    def blocking_problems(self, scope: str = None) -> List[dict]:
        return [p for p in self.problems() if p["blocking"] and (scope is None or p["scope"] == scope)]

    def _named_keys(self):
        for i, k in enumerate(self.api_keys):
            name, _, val = k.partition(":") if ":" in k else (f"key{i + 1}", "", k)
            yield name, val
        if self.forge_token:
            yield "MINDUS_FORGE_API_TOKEN", self.forge_token

    def public_summary(self) -> dict:
        """Configuration chargée, sans secret : sert à /api/v1/admin/health et à capabilities."""
        return {
            "app_env": self.app_env, "runner_backend": self.runner_backend,
            "limits": self.limits(),
            "sessions": {"ttl_seconds": self.session_ttl_seconds, "max_concurrent": self.max_concurrent_sessions,
                         "max_per_user": self.max_sessions_per_user, "max_concurrent_runs": self.max_concurrent_runs},
            "workflow": {"max_repair_attempts": self.max_repair_attempts,
                         "project_time_budget_seconds": self.project_time_budget_seconds,
                         "required_checks": list(self.required_checks)},
            "network": {"network_access_enabled": self.network_access_enabled,
                        "dependency_proxy_configured": bool(self.dependency_proxy_url),
                        "direct_internet_from_sandbox": False},
            "auth": {"api_keys_configured": len(self.all_user_keys), "admin_keys_configured": len(self.admin_keys)},
        }

    def limits(self) -> dict:
        return {
            "execution_timeout_default_s": self.execution_timeout, "execution_timeout_max_s": self.max_execution_timeout,
            "memory_mb_default": self.default_memory_mb, "memory_mb_max": self.max_memory_mb,
            "cpu_default": self.default_cpu, "cpu_max": self.max_cpu,
            "max_file_size_mb": self.max_file_size_mb, "max_project_size_mb": self.max_project_size_mb,
            "max_files": self.max_files, "max_processes": self.max_processes,
            "max_output_kb": self.max_output_kb, "max_disk_mb": self.max_disk_mb,
            "max_dependencies": self.max_dependencies,
        }


def load_settings(env: Mapping[str, str] = None) -> Settings:
    e = os.environ if env is None else env
    return Settings(
        app_env=(e.get("APP_ENV") or DEV).strip().lower(),
        port=_int(e, "PORT", 7860, 1, 65535),
        public_url=(e.get("PUBLIC_URL") or "").strip().rstrip("/"),
        log_level=(e.get("LOG_LEVEL") or "INFO").strip().upper(),
        api_keys=tuple(_list(e, "API_KEYS")),
        forge_token=(e.get("MINDUS_FORGE_API_TOKEN") or "").strip(),
        admin_keys=tuple(_list(e, "ADMIN_API_KEYS")),
        runner_backend=(e.get("RUNNER_BACKEND") or "none").strip().lower(),
        runner_endpoint=(e.get("RUNNER_ENDPOINT") or "").strip().rstrip("/"),
        runner_api_token=(e.get("RUNNER_API_TOKEN") or "").strip(),
        runner_timeout_margin=_int(e, "RUNNER_TIMEOUT_MARGIN", 15, 1, 300),
        docker_bin=(e.get("DOCKER_BIN") or "docker").strip(),
        docker_runtime=(e.get("DOCKER_RUNTIME") or "").strip(),
        docker_python_image=(e.get("DOCKER_PYTHON_IMAGE") or "mindus-ce-python:1").strip(),
        docker_node_image=(e.get("DOCKER_NODE_IMAGE") or "mindus-ce-node:1").strip(),
        docker_install_network=(e.get("DOCKER_INSTALL_NETWORK") or "").strip(),
        docker_seccomp_profile=(e.get("DOCKER_SECCOMP_PROFILE") or "").strip(),
        execution_timeout=_int(e, "EXECUTION_TIMEOUT", 10, 1, 3600),
        max_execution_timeout=_int(e, "MAX_EXECUTION_TIMEOUT", 60, 1, 3600),
        default_memory_mb=_int(e, "DEFAULT_MEMORY_MB", 256, 32, 65536),
        max_memory_mb=_int(e, "MAX_MEMORY_MB", 512, 32, 65536),
        default_cpu=_float(e, "DEFAULT_CPU", 0.5, 0.1, 64),
        max_cpu=_float(e, "MAX_CPU", 1.0, 0.1, 64),
        max_file_size_mb=_int(e, "MAX_FILE_SIZE_MB", 2, 1, 512),
        max_project_size_mb=_int(e, "MAX_PROJECT_SIZE_MB", 10, 1, 2048),
        max_files=_int(e, "MAX_FILES", 300, 1, 20000),
        max_processes=_int(e, "MAX_PROCESSES", 64, 4, 4096),
        max_output_kb=_int(e, "MAX_OUTPUT_KB", 256, 4, 16384),
        max_disk_mb=_int(e, "MAX_DISK_MB", 64, 8, 4096),
        max_concurrent_sessions=_int(e, "MAX_CONCURRENT_SESSIONS", 50, 1, 10000),
        max_sessions_per_user=_int(e, "MAX_SESSIONS_PER_USER", 5, 1, 1000),
        max_concurrent_runs=_int(e, "MAX_CONCURRENT_RUNS", 2, 1, 256),
        run_queue_wait_seconds=_int(e, "RUN_QUEUE_WAIT_SECONDS", 20, 0, 600),
        session_ttl_seconds=_int(e, "SESSION_TTL_SECONDS", 1800, 30, 86400),
        rate_limit_per_minute=_int(e, "RATE_LIMIT_PER_MINUTE", 120, 1, 100000),
        max_repair_attempts=_int(e, "MAX_REPAIR_ATTEMPTS", 5, 0, 50),
        project_time_budget_seconds=_int(e, "PROJECT_TIME_BUDGET_SECONDS", 900, 10, 86400),
        required_checks=tuple(_list(e, "REQUIRED_CHECKS")) or ("analysis", "execution"),
        network_access_enabled=_bool(e, "NETWORK_ACCESS_ENABLED", False),
        dependency_proxy_url=(e.get("DEPENDENCY_PROXY_URL") or "").strip().rstrip("/"),
        dependency_pip_index_url=(e.get("DEPENDENCY_PIP_INDEX_URL") or "").strip(),
        dependency_npm_registry_url=(e.get("DEPENDENCY_NPM_REGISTRY_URL") or "").strip(),
        dependency_allowlist=tuple(x.lower() for x in _list(e, "DEPENDENCY_ALLOWLIST")),
        dependency_denylist=tuple(x.lower() for x in _list(e, "DEPENDENCY_DENYLIST")),
        max_dependencies=_int(e, "MAX_DEPENDENCIES", 60, 1, 1000),
        install_timeout=_int(e, "INSTALL_TIMEOUT", 180, 10, 1800),
        preview_ttl_seconds=_int(e, "PREVIEW_TTL_SECONDS", 900, 30, 86400),
        preview_public_url=(e.get("PREVIEW_PUBLIC_URL") or "").strip().rstrip("/"),
        preview_frame_ancestors=(e.get("PREVIEW_FRAME_ANCESTORS") or "'self'").strip(),
    )
