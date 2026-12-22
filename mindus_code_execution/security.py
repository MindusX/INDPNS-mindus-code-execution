"""Gestionnaire de sécurité côté passerelle : validation des chemins et des projets, variables d'environnement,
événements de sécurité. Le code utilisateur n'est JAMAIS exécuté ici : l'exécution se fait dans le runner isolé."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import logging
import posixpath
import re
import tarfile
import threading
import time
from collections import Counter, deque
from typing import Dict, Iterable, List, Optional

from .errors import BadRequest, BlockedBySecurity, PayloadTooLarge

logger = logging.getLogger("mce.security")

MAX_PATH_LEN = 240
MAX_PATH_DEPTH = 12
_BAD_SEG = re.compile(r"[\x00-\x1f\x7f\\:*?\"<>|]")
FORBIDDEN_ENV_NAMES = {
    "PATH", "HOME", "USER", "SHELL", "PWD", "TMPDIR", "IFS", "ENV", "BASH_ENV", "CDPATH", "NODE_OPTIONS", "NODE_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONUSERBASE", "PYTHONEXECUTABLE", "PYTHONBREAKPOINT",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "DYLD_INSERT_LIBRARIES", "NPM_CONFIG_PREFIX", "NPM_CONFIG_REGISTRY",
    "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
}
FORBIDDEN_ENV_PREFIXES = ("LD_", "DYLD_", "MCE_", "BASH_FUNC_", "PYTHON", "NODE_", "NPM_", "PIP_")
# Noms de variables du serveur Mindus : un programme ne doit jamais pouvoir les recevoir, même si Forge les demandait.
PROTECTED_NAMES = {"FILESTUDIO_API_TOKEN", "API_KEYS", "SIGNING_SECRET", "MINDUS_FORGE_API_TOKEN", "RUNNER_API_TOKEN",
                   "ADMIN_API_KEYS", "SECRET_KEY", "DATABASE_URL"}
SUSPICIOUS = [
    (re.compile(rb"/var/run/docker\.sock|docker\.sock"), "docker_socket_reference"),
    (re.compile(rb"/proc/(?:self|\d+)/environ"), "proc_environ_reference"),
    (re.compile(rb"169\.254\.169\.254|metadata\.google\.internal"), "cloud_metadata_reference"),
    (re.compile(rb"FILESTUDIO_API_TOKEN|SIGNING_SECRET|MINDUS_FORGE_API_TOKEN|RUNNER_API_TOKEN"), "mindus_secret_name_reference"),
    (re.compile(rb"/etc/(?:shadow|sudoers)"), "system_file_reference"),
]


def normalize_path(path: str) -> str:
    """Retourne un chemin POSIX relatif propre, ou lève ValueError (raison lisible)."""
    if not isinstance(path, str) or not path:
        raise ValueError("chemin vide")
    if len(path) > MAX_PATH_LEN:
        raise ValueError("chemin trop long")
    if "\\" in path or "\x00" in path:
        raise ValueError("séparateur ou caractère interdit")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ValueError("chemin absolu interdit")
    if ".." in path.split("/"):
        raise ValueError("remontée de dossier (..) interdite")
    norm = posixpath.normpath(path)
    parts = norm.split("/")
    if norm in (".", "") or ".." in parts:
        raise ValueError("remontée de dossier (..) interdite")
    if len(parts) > MAX_PATH_DEPTH:
        raise ValueError("arborescence trop profonde")
    for seg in parts:
        if _BAD_SEG.search(seg) or seg.strip() != seg or seg.endswith("."):
            raise ValueError("nom de fichier invalide")
    return norm


class Project:
    """Instantané immuable d'un projet : {chemin: octets}. Construit uniquement après validation complète."""

    def __init__(self, files: Dict[str, bytes]):
        self.files = dict(files)

    @classmethod
    def from_request(cls, items: Iterable[dict], settings, events: "SecurityEvents" = None, owner: str = "") -> "Project":
        max_file = settings.max_file_size_mb * 1024 * 1024
        max_total = settings.max_project_size_mb * 1024 * 1024
        files: Dict[str, bytes] = {}
        total = 0
        seen_lower = set()
        items = list(items or [])
        if len(items) > settings.max_files:
            raise PayloadTooLarge(f"Trop de fichiers ({len(items)} > {settings.max_files}).")
        for it in items:
            try:
                p = normalize_path(it["path"])
            except ValueError as e:
                if events:
                    events.record("path_rejected", owner, f"{str(it.get('path'))[:80]!r}: {e}")
                raise BlockedBySecurity(f"Chemin refusé « {str(it.get('path'))[:80]} » : {e}.", code="blocked_by_security")
            if p.lower() in seen_lower:
                raise BadRequest(f"Fichier en double : {p}")
            seen_lower.add(p.lower())
            enc = it.get("encoding", "utf-8")
            try:
                raw = base64.b64decode(it["content"], validate=True) if enc == "base64" else it["content"].encode("utf-8")
            except (binascii.Error, ValueError):
                raise BadRequest(f"Contenu base64 invalide pour {p}.")
            if len(raw) > max_file:
                raise PayloadTooLarge(f"Fichier trop gros : {p} ({len(raw) // 1024} Ko > {settings.max_file_size_mb} Mo).")
            total += len(raw)
            if total > max_total:
                raise PayloadTooLarge(f"Projet trop gros (> {settings.max_project_size_mb} Mo).")
            files[p] = raw
        return cls(files)

    @property
    def total_bytes(self) -> int:
        return sum(len(v) for v in self.files.values())

    @property
    def paths(self) -> List[str]:
        return sorted(self.files)

    def hash(self) -> str:
        h = hashlib.sha256()
        for p in sorted(self.files):
            h.update(p.encode()); h.update(b"\0"); h.update(hashlib.sha256(self.files[p]).digest())
        return h.hexdigest()[:16]

    def text(self, path: str) -> Optional[str]:
        raw = self.files.get(path)
        if raw is None:
            return None
        return raw.decode("utf-8", "replace")

    def has(self, path: str) -> bool:
        return path in self.files

    def merged(self, items: Iterable[dict], delete: Iterable[str], settings, events=None, owner="") -> "Project":
        new = Project.from_request(items, settings, events, owner).files if items else {}
        files = dict(self.files)
        for d in delete or []:
            try:
                files.pop(normalize_path(d), None)
            except ValueError:
                raise BadRequest(f"Chemin à supprimer invalide : {d!r}")
        files.update(new)
        if len(files) > settings.max_files or sum(map(len, files.values())) > settings.max_project_size_mb * 1024 * 1024:
            raise PayloadTooLarge("Le projet dépasse les limites après fusion.")
        return Project(files)

    def to_tar(self, extra: Optional[Dict[str, bytes]] = None) -> bytes:
        """Archive tar non compressée : uniquement des dossiers et fichiers réguliers (aucun lien, aucun périphérique)."""
        buf = io.BytesIO()
        allf = dict(self.files)
        allf.update(extra or {})
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
            dirs = set()
            for p in sorted(allf):
                parts = p.split("/")[:-1]
                for i in range(1, len(parts) + 1):
                    dirs.add("/".join(parts[:i]))
            for d in sorted(dirs):
                ti = tarfile.TarInfo(d); ti.type = tarfile.DIRTYPE; ti.mode = 0o755; ti.mtime = 0
                tar.addfile(ti)
            for p in sorted(allf):
                ti = tarfile.TarInfo(p); ti.size = len(allf[p]); ti.mode = 0o644; ti.mtime = 0
                tar.addfile(ti, io.BytesIO(allf[p]))
        return buf.getvalue()

    def scan_suspicious(self) -> List[str]:
        found = set()
        for p, raw in self.files.items():
            if len(raw) > 1_500_000:
                continue
            for rx, label in SUSPICIOUS:
                if rx.search(raw):
                    found.add(f"{label} ({p})")
        return sorted(found)


def sanitize_env(env: Optional[dict], max_vars: int = 20) -> Dict[str, str]:
    """Variables fournies par l'appelant : liste blanche de noms sûrs ; jamais de secrets Mindus ni de variables de chargeur."""
    out: Dict[str, str] = {}
    for k, v in (env or {}).items():
        if len(out) >= max_vars:
            break
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", k):
            raise BadRequest(f"Nom de variable d'environnement invalide : {k!r}")
        ku = k.upper()
        if ku in FORBIDDEN_ENV_NAMES or ku in PROTECTED_NAMES or ku.startswith(FORBIDDEN_ENV_PREFIXES):
            raise BlockedBySecurity(f"Variable d'environnement interdite : {k}.")
        out[k] = str(v)[:2000]
    return out


class SecurityEvents:
    """Journal borné des événements de sécurité (aucune valeur secrète n'y est écrite)."""

    def __init__(self, capacity: int = 500):
        self._buf: deque = deque(maxlen=capacity)
        self._counts: Counter = Counter()
        self._lock = threading.Lock()

    def record(self, kind: str, owner: str = "", detail: str = "", session_id: str = "") -> dict:
        ev = {"ts": time.time(), "type": kind, "owner": owner[:80], "session_id": session_id, "detail": detail[:300]}
        with self._lock:
            self._buf.append(ev)
            self._counts[kind] += 1
        logger.warning("security_event %s", kind, extra={"fields": {"event": kind, "owner": owner[:80], "detail": detail[:300],
                                                                      "session": session_id}})
        return ev

    def counts(self) -> dict:
        with self._lock:
            return dict(self._counts)

    def recent(self, n: int = 50, owner: Optional[str] = None) -> List[dict]:
        with self._lock:
            items = [e for e in self._buf if owner is None or e["owner"] == owner]
        return items[-n:]
