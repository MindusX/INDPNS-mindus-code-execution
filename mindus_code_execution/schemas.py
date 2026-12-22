"""Validation stricte des requêtes. Les mêmes définitions produisent le schéma OpenAPI (une seule source de vérité)."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .errors import BadRequest

_MISSING = object()


class Invalid(Exception):
    def __init__(self, errors: List[dict]):
        self.errors = errors


def _err(path: str, message: str) -> dict:
    return {"path": path or "$", "message": message}


class Node:
    openapi_type = "object"
    description = ""

    def validate(self, value: Any, path: str = "$") -> Any:  # pragma: no cover
        raise NotImplementedError

    def openapi(self) -> dict:  # pragma: no cover
        raise NotImplementedError


class Str(Node):
    def __init__(self, min_len=0, max_len=10_000_000, pattern: Optional[str] = None, enum=None, strip=False, description="", allow_empty=True):
        self.min_len, self.max_len, self.enum, self.strip, self.description = min_len, max_len, enum, strip, description
        self.pattern = re.compile(pattern) if pattern else None
        self.pattern_src = pattern
        self.allow_empty = allow_empty

    def validate(self, value, path="$"):
        if not isinstance(value, str):
            raise Invalid([_err(path, "doit être une chaîne de caractères")])
        v = value.strip() if self.strip else value
        if "\x00" in v:
            raise Invalid([_err(path, "caractère NUL interdit")])
        if not self.allow_empty and not v:
            raise Invalid([_err(path, "ne peut pas être vide")])
        if len(v) < self.min_len or len(v) > self.max_len:
            raise Invalid([_err(path, f"longueur attendue entre {self.min_len} et {self.max_len}")])
        if self.enum is not None and v not in self.enum:
            raise Invalid([_err(path, f"valeur attendue parmi : {', '.join(map(str, self.enum))}")])
        if self.pattern and not self.pattern.fullmatch(v):
            raise Invalid([_err(path, "format invalide")])
        return v

    def openapi(self):
        d: dict = {"type": "string"}
        if self.enum is not None:
            d["enum"] = list(self.enum)
        if self.pattern_src:
            d["pattern"] = self.pattern_src
        if self.max_len < 10_000_000:
            d["maxLength"] = self.max_len
        if self.description:
            d["description"] = self.description
        return d


class Int(Node):
    def __init__(self, min_value=None, max_value=None, description=""):
        self.min_value, self.max_value, self.description = min_value, max_value, description

    def validate(self, value, path="$"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise Invalid([_err(path, "doit être un entier")])
        if self.min_value is not None and value < self.min_value or self.max_value is not None and value > self.max_value:
            raise Invalid([_err(path, f"valeur attendue entre {self.min_value} et {self.max_value}")])
        return value

    def openapi(self):
        d: dict = {"type": "integer"}
        if self.min_value is not None:
            d["minimum"] = self.min_value
        if self.max_value is not None:
            d["maximum"] = self.max_value
        if self.description:
            d["description"] = self.description
        return d


class Num(Node):
    def __init__(self, min_value=None, max_value=None, description=""):
        self.min_value, self.max_value, self.description = min_value, max_value, description

    def validate(self, value, path="$"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise Invalid([_err(path, "doit être un nombre")])
        if self.min_value is not None and value < self.min_value or self.max_value is not None and value > self.max_value:
            raise Invalid([_err(path, f"valeur attendue entre {self.min_value} et {self.max_value}")])
        return float(value)

    def openapi(self):
        d: dict = {"type": "number"}
        if self.min_value is not None:
            d["minimum"] = self.min_value
        if self.max_value is not None:
            d["maximum"] = self.max_value
        if self.description:
            d["description"] = self.description
        return d


class Bool(Node):
    def __init__(self, description=""):
        self.description = description

    def validate(self, value, path="$"):
        if not isinstance(value, bool):
            raise Invalid([_err(path, "doit être un booléen")])
        return value

    def openapi(self):
        return {"type": "boolean", **({"description": self.description} if self.description else {})}


class Arr(Node):
    def __init__(self, item: Node, max_items=10_000, min_items=0, description=""):
        self.item, self.max_items, self.min_items, self.description = item, max_items, min_items, description

    def validate(self, value, path="$"):
        if not isinstance(value, list):
            raise Invalid([_err(path, "doit être un tableau")])
        if len(value) > self.max_items or len(value) < self.min_items:
            raise Invalid([_err(path, f"nombre d'éléments attendu entre {self.min_items} et {self.max_items}")])
        out, errors = [], []
        for i, v in enumerate(value):
            try:
                out.append(self.item.validate(v, f"{path}[{i}]"))
            except Invalid as e:
                errors += e.errors
                if len(errors) > 20:
                    break
        if errors:
            raise Invalid(errors)
        return out

    def openapi(self):
        d = {"type": "array", "items": self.item.openapi(), "maxItems": self.max_items}
        if self.description:
            d["description"] = self.description
        return d


class StrMap(Node):
    def __init__(self, value: Node, key_pattern: str = r"[A-Za-z_][A-Za-z0-9_]{0,63}", max_items=64, description=""):
        self.value, self.key_rx, self.key_src, self.max_items, self.description = value, re.compile(key_pattern), key_pattern, max_items, description

    def validate(self, value, path="$"):
        if not isinstance(value, dict):
            raise Invalid([_err(path, "doit être un objet")])
        if len(value) > self.max_items:
            raise Invalid([_err(path, f"{self.max_items} entrées maximum")])
        out, errors = {}, []
        for k, v in value.items():
            if not isinstance(k, str) or not self.key_rx.fullmatch(k):
                errors.append(_err(f"{path}.{k}", "nom de clé invalide"))
                continue
            try:
                out[k] = self.value.validate(v, f"{path}.{k}")
            except Invalid as e:
                errors += e.errors
        if errors:
            raise Invalid(errors)
        return out

    def openapi(self):
        return {"type": "object", "additionalProperties": self.value.openapi(), **({"description": self.description} if self.description else {})}


class Field:
    def __init__(self, node: Node, required=False, default=_MISSING, description: str = ""):
        self.node, self.required, self.default = node, required, default
        if description:
            node.description = description


class Obj(Node):
    """Objet strict : toute clé inconnue est refusée."""

    def __init__(self, fields: Dict[str, Field], name: str = "", description=""):
        self.fields, self.name, self.description = fields, name, description

    def validate(self, value, path="$"):
        if not isinstance(value, dict):
            raise Invalid([_err(path, "doit être un objet JSON")])
        errors, out = [], {}
        for k in value:
            if k not in self.fields:
                errors.append(_err(f"{path}.{k}", "champ inconnu"))
        for k, f in self.fields.items():
            if k not in value or value[k] is None:
                if f.required:
                    errors.append(_err(f"{path}.{k}", "champ obligatoire"))
                elif f.default is not _MISSING:
                    out[k] = f.default
                continue
            try:
                out[k] = f.node.validate(value[k], f"{path}.{k}")
            except Invalid as e:
                errors += e.errors
        if errors:
            raise Invalid(errors)
        return out

    def openapi(self):
        d = {"type": "object", "additionalProperties": False,
             "properties": {k: f.node.openapi() for k, f in self.fields.items()}}
        req = [k for k, f in self.fields.items() if f.required]
        if req:
            d["required"] = req
        if self.description:
            d["description"] = self.description
        return d


def parse(schema: Obj, data: Any) -> dict:
    """Valide un corps JSON ; lève BadRequest avec la liste précise des erreurs."""
    try:
        return schema.validate(data)
    except Invalid as e:
        raise BadRequest("Requête invalide.", details=e.errors[:20])


# ---------------------------------------------------------------- schémas partagés
LANGUAGES = ("python", "javascript", "typescript", "node", "html", "css")
CHECKS = ("analysis", "execution", "tests")

FileItem = Obj({
    "path": Field(Str(1, 300, description="Chemin relatif POSIX, sans « .. »"), required=True),
    "content": Field(Str(0, 12_000_000), required=True),
    "encoding": Field(Str(enum=("utf-8", "base64")), default="utf-8"),
}, name="FileItem")
Files = Arr(FileItem, max_items=20000, description="Fichiers du projet")
SessionId = Str(8, 64, r"[A-Za-z0-9_-]+")
Resources = Obj({
    "memory_mb": Field(Int(16, 65536)),
    "cpus": Field(Num(0.1, 64)),
    "max_processes": Field(Int(4, 4096)),
}, name="Resources")
EnvMap = StrMap(Str(0, 2000), max_items=20, description="Variables d'environnement fournies au programme (liste restreinte)")
Required = Arr(Str(enum=CHECKS), max_items=3, description="Contrôles obligatoires pour valider le projet")

COMMON = {
    "session_id": Field(SessionId),
    "files": Field(Files),
    "language": Field(Str(enum=LANGUAGES)),
    "entrypoint": Field(Str(1, 300)),
    "required_checks": Field(Required),
}

AnalyzeRequest = Obj({**COMMON}, name="AnalyzeRequest")
ExecuteRequest = Obj({
    **COMMON,
    "args": Field(Arr(Str(0, 500), max_items=32)),
    "stdin": Field(Str(0, 200_000)),
    "env": Field(EnvMap),
    "timeout": Field(Int(1, 3600)),
    "resources": Field(Resources),
    "dependencies": Field(Arr(Str(1, 200), max_items=100), description="Paquets supplémentaires autorisés (ex. requests==2.32.3)"),
    "install_dependencies": Field(Bool(), default=True),
}, name="ExecuteRequest")
InstallRequest = Obj({
    "session_id": Field(SessionId), "files": Field(Files), "language": Field(Str(enum=LANGUAGES)),
    "dependencies": Field(Arr(Str(1, 200), max_items=100)),
    "timeout": Field(Int(1, 3600)),
}, name="InstallRequest")
TestsRequest = Obj({
    **COMMON,
    "framework": Field(Str(enum=("auto", "pytest", "unittest", "jest", "vitest", "node-test", "custom")), default="auto"),
    "test_paths": Field(Arr(Str(1, 300), max_items=50)),
    "command": Field(Arr(Str(1, 300), max_items=16, min_items=1), description="framework=custom : commande (python/node uniquement)"),
    "timeout": Field(Int(1, 3600)),
    "resources": Field(Resources),
    "env": Field(EnvMap),
    "install_dependencies": Field(Bool(), default=True),
    "allow_no_tests": Field(Bool(), default=False),
}, name="TestsRequest")
ValidateRequest = Obj({
    **COMMON,
    "checks": Field(Arr(Str(enum=CHECKS), max_items=3), description="Contrôles à exécuter (défaut : analysis, execution, + tests si présents)"),
    "framework": Field(Str(enum=("auto", "pytest", "unittest", "jest", "vitest", "node-test", "custom")), default="auto"),
    "timeout": Field(Int(1, 3600)),
    "resources": Field(Resources),
    "install_dependencies": Field(Bool(), default=True),
}, name="ValidateRequest")
ErrorsRequest = Obj({
    "session_id": Field(SessionId),
    "stdout": Field(Str(0, 400_000)), "stderr": Field(Str(0, 400_000)),
    "language": Field(Str(enum=LANGUAGES)),
    "files": Field(Files),
}, name="ErrorsRequest")
PutFilesRequest = Obj({
    "files": Field(Files),
    "delete": Field(Arr(Str(1, 300), max_items=1000)),
    "rerun": Field(Bool(), default=False),
    "checks": Field(Arr(Str(enum=CHECKS), max_items=3)),
}, name="PutFilesRequest")
PreviewRequest = Obj({
    "session_id": Field(SessionId), "files": Field(Files),
    "entrypoint": Field(Str(1, 300)),
}, name="PreviewRequest")
CleanupRequest = Obj({
    "session_id": Field(SessionId),
    "scope": Field(Str(enum=("session", "expired", "mine")), default="session"),
}, name="CleanupRequest")
