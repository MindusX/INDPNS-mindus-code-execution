"""Sessions temporaires : instantané du projet, historique des tentatives, quotas, expiration, aperçus."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from typing import Callable, Dict, List, Optional

from .errors import BudgetExceeded, NotFound, QuotaExceeded
from .security import Project


class Session:
    def __init__(self, owner: str, project: Project, ttl: int):
        self.id = "ses_" + secrets.token_hex(10)
        self.owner = owner
        self.created = time.time()
        self.last_access = self.created
        self.ttl = ttl
        self.project = project
        self.language: Optional[str] = None
        self.required_checks: Optional[List[str]] = None
        self.attempts: List[dict] = []
        self.runner_seconds = 0.0
        self.deps: dict = {}
        self.outputs: Dict[str, dict] = {}
        self.timeline: List[dict] = []
        self.suspicious: List[str] = []
        self.isolation: str = ""
        self.production_grade: Optional[bool] = None
        self.blocked = False
        self.lock = threading.Lock()
        self._new_attempt()

    @property
    def expires_at(self) -> float:
        return self.last_access + self.ttl

    def expired(self) -> bool:
        return time.time() > self.expires_at

    def _new_attempt(self) -> dict:
        a = {"attempt": len(self.attempts) + 1, "snapshot": self.project.hash(), "started": time.time(), "checks": {}}
        self.attempts.append(a)
        return a

    @property
    def attempt(self) -> dict:
        return self.attempts[-1]

    def apply_snapshot(self, project: Project, max_repair_attempts: int) -> bool:
        """Nouveau projet corrigé = nouvelle tentative (limitée). Retourne True si c'est un instantané différent."""
        if project.hash() == self.project.hash():
            return False
        if len(self.attempts) >= max_repair_attempts + 1:
            raise BudgetExceeded(f"Nombre maximal de tentatives atteint ({max_repair_attempts} corrections). Consultez le rapport final.",
                                 details=[{"session_id": self.id, "attempts": len(self.attempts), "max_repair_attempts": max_repair_attempts}])
        self.project = project
        self._new_attempt()
        self.deps_stale = True
        return True

    def record_check(self, name: str, record: dict) -> None:
        record["at"] = time.time()
        self.attempt["checks"][name] = record

    def log(self, op: str, status: str, seconds: float = 0.0) -> None:
        self.timeline.append({"ts": time.time(), "op": op, "status": status, "seconds": round(seconds, 3), "attempt": self.attempt["attempt"]})
        del self.timeline[:-200]

    def touch(self) -> None:
        self.last_access = time.time()


class SessionStore:
    def __init__(self, settings, on_remove: Optional[Callable[[Session], None]] = None):
        self.settings = settings
        self._items: Dict[str, Session] = {}
        self._lock = threading.Lock()
        self._on_remove = on_remove or (lambda s: None)

    def sweep(self) -> int:
        with self._lock:
            dead = [s for s in self._items.values() if s.expired() and not s.lock.locked()]
            for s in dead:
                del self._items[s.id]
        for s in dead:
            self._safe_remove(s)
        return len(dead)

    def _safe_remove(self, s: Session) -> None:
        try:
            self._on_remove(s)
        except Exception:  # un échec de nettoyage ne doit jamais bloquer le service
            pass

    def create(self, owner: str, project: Project) -> Session:
        self.sweep()
        with self._lock:
            if len(self._items) >= self.settings.max_concurrent_sessions:
                raise QuotaExceeded("Nombre maximal de sessions simultanées atteint sur le serveur. Réessayez plus tard.")
            if sum(1 for s in self._items.values() if s.owner == owner) >= self.settings.max_sessions_per_user:
                raise QuotaExceeded(f"Maximum {self.settings.max_sessions_per_user} sessions simultanées par utilisateur : supprimez-en une (code_cleanup).")
            s = Session(owner, project, self.settings.session_ttl_seconds)
            self._items[s.id] = s
            return s

    def get(self, owner: str, sid: str) -> Session:
        with self._lock:
            s = self._items.get(sid)
            if s is not None and s.owner != owner:
                s = None                                    # 404, jamais 403 : on ne révèle pas l'existence d'une session d'autrui
            if s is not None and s.expired() and not s.lock.locked():
                del self._items[sid]
                gone, s = s, None
                self._safe_remove(gone)
        if s is None:
            raise NotFound("Session introuvable ou expirée.")
        s.touch()
        return s

    def delete(self, owner: str, sid: str) -> bool:
        with self._lock:
            s = self._items.get(sid)
            if not s or s.owner != owner:
                return False
            del self._items[sid]
        self._safe_remove(s)
        return True

    def delete_mine(self, owner: str, expired_only: bool) -> List[str]:
        with self._lock:
            ids = [s.id for s in self._items.values() if s.owner == owner and (s.expired() or not expired_only)]
            gone = [self._items.pop(i) for i in ids]
        for s in gone:
            self._safe_remove(s)
        return ids

    def list_mine(self, owner: str) -> List[Session]:
        with self._lock:
            return [s for s in self._items.values() if s.owner == owner]

    def clear(self) -> None:
        with self._lock:
            gone = list(self._items.values())
            self._items.clear()
        for s in gone:
            self._safe_remove(s)

    def stats(self) -> dict:
        with self._lock:
            return {"active": len(self._items), "max": self.settings.max_concurrent_sessions,
                    "busy": sum(1 for s in self._items.values() if s.lock.locked())}


class PreviewStore:
    def __init__(self, ttl: int, max_items: int = 200):
        self.ttl, self.max_items = ttl, max_items
        self._items: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def create(self, owner: str, session_id: str, project: Project, entry: str) -> dict:
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._items.items() if v["expires"] < now]:
                del self._items[k]
            mine = [k for k, v in self._items.items() if v["session_id"] == session_id]
            for k in mine[:-2]:
                del self._items[k]
            if len(self._items) >= self.max_items:
                raise QuotaExceeded("Trop d'aperçus actifs sur le serveur.")
            pid, token = secrets.token_hex(6), secrets.token_urlsafe(18)
            rec = {"id": pid, "token": token, "owner": owner, "session_id": session_id, "files": dict(project.files), "entry": entry,
                   "expires": now + self.ttl}
            self._items[pid] = rec
            return rec

    def get(self, pid: str, token: str) -> Optional[dict]:
        with self._lock:
            rec = self._items.get(pid)
        if not rec or rec["expires"] < time.time() or not hmac.compare_digest(rec["token"], token or ""):
            return None
        return rec

    def delete_for_session(self, session_id: str) -> None:
        with self._lock:
            for k in [k for k, v in self._items.items() if v["session_id"] == session_id]:
                del self._items[k]

    def count(self) -> int:
        with self._lock:
            return len(self._items)
