"""Authentification par clé API (comparaison à temps constant, aucune clé conservée en clair ni journalisée)."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple


@dataclass(frozen=True)
class Principal:
    name: str
    role: str  # "user" | "admin"


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


class KeyStore:
    """Entrées « nom:clé » ou « clé » seule. Seuls les condensés SHA-256 sont gardés en mémoire."""

    def __init__(self, user_keys: Iterable[str], admin_keys: Iterable[str]):
        self._users: list = []
        self._admins: list = []
        for i, entry in enumerate(user_keys):
            name, key = self._split(entry, f"key{i + 1}")
            self._users.append((name, _digest(key)))
        for i, entry in enumerate(admin_keys):
            name, key = self._split(entry, f"admin{i + 1}")
            self._admins.append((name, _digest(key)))

    @staticmethod
    def _split(entry: str, default_name: str) -> Tuple[str, str]:
        if ":" in entry:
            name, key = entry.split(":", 1)
            if name.strip() and key.strip() and name.replace("-", "").replace("_", "").isalnum():
                return name.strip(), key.strip()
        return default_name, entry.strip()

    @property
    def has_users(self) -> bool:
        return bool(self._users)

    @property
    def has_admins(self) -> bool:
        return bool(self._admins)

    def authenticate(self, token: str, want_admin: bool = False) -> Optional[Principal]:
        if not token:
            return None
        d = _digest(token)
        found: Optional[Principal] = None
        for name, kd in self._admins:           # on parcourt TOUT, sans sortie anticipée (temps constant)
            if hmac.compare_digest(d, kd):
                found = found or Principal(name, "admin")
        if not want_admin:
            for name, kd in self._users:
                if hmac.compare_digest(d, kd):
                    found = found or Principal(name, "user")
        return found


def bearer_token(header_value: str, x_api_key: str = "") -> str:
    h = (header_value or "").strip()
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return (x_api_key or "").strip()
