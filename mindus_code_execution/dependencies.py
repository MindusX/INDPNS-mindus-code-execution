"""Vérification des fichiers de dépendances AVANT toute installation. Aucun paquet arbitraire n'est jamais installé :
seules des spécifications « nom + version » sont acceptées, installées depuis le proxy configuré, sans exécuter de scripts."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from urllib.parse import urlparse

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore

PY_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
PY_REQ = re.compile(rf"^(?P<name>{PY_NAME})(?P<extras>\[[A-Za-z0-9,._ -]+\])?\s*(?P<spec>(?:(?:===|==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9.*+!_-]+\s*,?\s*)*)(?P<marker>;[^@#]*)?$")
NODE_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
NODE_SPEC = re.compile(r"^(?:latest|next|[~^<>=*xX0-9][0-9A-Za-z.\-+*xX<>=^~| ]*|)$")
NODE_BUILTINS = set("""assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs
http http2 https inspector module net os path perf_hooks process punycode querystring readline repl stream string_decoder sys timers
tls trace_events tty url util v8 vm wasi worker_threads zlib test""".split())


def norm_py(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass
class DepFinding:
    severity: str
    code: str
    message: str
    file: str = ""
    blocking: bool = False

    def to_dict(self):
        return {"severity": self.severity, "code": self.code, "message": self.message, "file": self.file}


@dataclass
class DepPlan:
    ecosystem: Optional[str] = None            # "python" | "node" | None
    packages: List[str] = field(default_factory=list)   # python : lignes pip ; node : "nom@plage"
    declared: List[str] = field(default_factory=list)   # noms normalisés
    files: List[str] = field(default_factory=list)
    findings: List[DepFinding] = field(default_factory=list)
    node_deps: Dict[str, Dict[str, str]] = field(default_factory=dict)
    lock_file: Optional[str] = None
    use_lock: bool = False

    @property
    def blocked(self) -> List[DepFinding]:
        return [f for f in self.findings if f.blocking]

    @property
    def empty(self) -> bool:
        return not self.packages

    def summary(self) -> dict:
        return {"ecosystem": self.ecosystem, "files": self.files, "packages": len(self.packages), "declared": sorted(self.declared),
                "uses_lockfile": self.use_lock, "issues": [f.to_dict() for f in self.findings]}


def _policy(name: str, settings, plan: DepPlan, file: str) -> bool:
    n = name.lower()
    if settings.dependency_denylist and any(_glob(n, d) for d in settings.dependency_denylist):
        plan.findings.append(DepFinding("error", "dependency_denied", f"Le paquet « {name} » est interdit par la politique du serveur.", file, True))
        return False
    if settings.dependency_allowlist and not any(_glob(n, a) for a in settings.dependency_allowlist):
        plan.findings.append(DepFinding("error", "dependency_not_allowed", f"Le paquet « {name} » n'est pas dans la liste autorisée.", file, True))
        return False
    return True


def _glob(name: str, pattern: str) -> bool:
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), name) is not None


def parse_requirement_line(line: str, plan: DepPlan, file: str, settings) -> Optional[str]:
    raw = line.strip()
    if not raw or raw.startswith("#"):
        return None
    raw = re.sub(r"\s+#.*$", "", raw).strip()
    if raw.startswith("-"):
        plan.findings.append(DepFinding("error", "requirement_option_forbidden",
                                        f"Option pip interdite : « {raw[:60]} » (index, dépôts, éditable, inclusion de fichier).", file, True))
        return None
    if "://" in raw or raw.startswith(("git+", "hg+", "svn+", "bzr+")) or " @ " in raw or re.search(r"[/\\]", raw.split(";")[0]) \
            or re.search(r"\.(whl|tar\.gz|zip|tgz)\b", raw):
        plan.findings.append(DepFinding("error", "direct_reference_forbidden",
                                        f"Référence directe interdite (URL, VCS ou chemin) : « {raw[:60]} ». Utilisez « nom==version ».", file, True))
        return None
    m = PY_REQ.match(raw)
    if not m:
        plan.findings.append(DepFinding("error", "requirement_unparseable", f"Ligne de dépendance illisible : « {raw[:60]} ».", file, True))
        return None
    name = m.group("name")
    if not _policy(name, settings, plan, file):
        return None
    plan.declared.append(norm_py(name))
    return raw


def parse_requirements(text: str, plan: DepPlan, file: str, settings) -> None:
    logical, buf = [], ""
    for line in text.splitlines():
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        logical.append(buf + line)
        buf = ""
    for line in logical:
        if re.search(r"--hash=", line):
            line = re.sub(r"\s--hash=\S+", "", line)
        req = parse_requirement_line(line, plan, file, settings)
        if req:
            plan.packages.append(req)


def _poetry_to_pep440(ver: str) -> str:
    v = ver.strip()
    if v in ("*", ""):
        return ""
    if v.startswith("^"):
        base = v[1:]
        major = base.split(".")[0]
        return f">={base},<{int(major) + 1}" if major.isdigit() and int(major) > 0 else f">={base}"
    if v.startswith("~") and not v.startswith("~="):
        return f"~={v[1:]}"
    return v if re.match(r"^(?:===|==|>=|<=|~=|!=|>|<)", v) else f"=={v}"


def parse_pyproject(text: str, plan: DepPlan, file: str, settings) -> None:
    if tomllib is None:
        plan.findings.append(DepFinding("warning", "pyproject_unsupported", "Python < 3.11 : pyproject.toml ignoré.", file))
        return
    try:
        data = tomllib.loads(text)
    except Exception as exc:
        plan.findings.append(DepFinding("error", "pyproject_invalid", f"pyproject.toml invalide : {str(exc)[:120]}", file, True))
        return
    proj = data.get("project", {})
    reqs = list(proj.get("dependencies", []) or [])
    opt = proj.get("optional-dependencies", {}) or {}
    for grp in ("test", "tests", "dev"):
        reqs += list(opt.get(grp, []) or [])
    for grp in ("test", "tests", "dev"):
        for item in (data.get("dependency-groups", {}) or {}).get(grp, []) or []:
            if isinstance(item, str):
                reqs.append(item)
    for r in reqs:
        req = parse_requirement_line(str(r), plan, file, settings)
        if req:
            plan.packages.append(req)
    poetry = (data.get("tool", {}) or {}).get("poetry", {}) or {}
    pdeps = dict(poetry.get("dependencies", {}) or {})
    for grp in ("dev", "test"):
        pdeps.update(((poetry.get("group", {}) or {}).get(grp, {}) or {}).get("dependencies", {}) or {})
    for name, val in pdeps.items():
        if name.lower() == "python":
            continue
        ver = val if isinstance(val, str) else (val.get("version") if isinstance(val, dict) and not any(k in val for k in ("git", "path", "url")) else None)
        if ver is None:
            plan.findings.append(DepFinding("error", "direct_reference_forbidden", f"Dépendance Poetry non autorisée : {name} (git/path/url).", file, True))
            continue
        req = parse_requirement_line(f"{name}{_poetry_to_pep440(ver)}", plan, file, settings)
        if req:
            plan.packages.append(req)


def _node_spec_ok(spec: str) -> bool:
    return bool(NODE_SPEC.match(spec)) and ":" not in spec and "/" not in spec


def parse_package_json(text: str, plan: DepPlan, file: str, settings) -> None:
    try:
        pkg = json.loads(text)
        if not isinstance(pkg, dict):
            raise ValueError("objet attendu")
    except ValueError as exc:
        plan.findings.append(DepFinding("error", "package_json_invalid", f"package.json invalide : {str(exc)[:120]}", file, True))
        return
    scripts = pkg.get("scripts") or {}
    hooks = [k for k in ("preinstall", "install", "postinstall", "prepare") if isinstance(scripts, dict) and k in scripts]
    if hooks:
        plan.findings.append(DepFinding("info", "install_scripts_ignored",
                                        f"Scripts d'installation ignorés (sécurité) : {', '.join(hooks)}.", file))
    for field_name in ("dependencies", "devDependencies", "optionalDependencies"):
        deps = pkg.get(field_name) or {}
        if not isinstance(deps, dict):
            plan.findings.append(DepFinding("error", "package_json_invalid", f"« {field_name} » doit être un objet.", file, True))
            continue
        out: Dict[str, str] = {}
        for name, spec in deps.items():
            if not isinstance(spec, str) or not NODE_NAME.match(name):
                plan.findings.append(DepFinding("error", "dependency_invalid", f"Dépendance invalide : {str(name)[:60]}.", file, True))
                continue
            if not _node_spec_ok(spec.strip()):
                plan.findings.append(DepFinding("error", "direct_reference_forbidden",
                                                f"Version non autorisée pour « {name} » : « {spec[:50]} » (URL, git, chemin ou alias).", file, True))
                continue
            if not _policy(name, settings, plan, file):
                continue
            out[name] = spec.strip() or "*"
            plan.declared.append(name.lower())
            plan.packages.append(f"{name}@{out[name]}")
        plan.node_deps[field_name] = out


def parse_package_lock(text: str, plan: DepPlan, file: str, settings) -> bool:
    """Vrai si le verrou est sain : toutes les ressources viennent du registre autorisé, avec empreinte d'intégrité."""
    try:
        lock = json.loads(text)
    except ValueError:
        plan.findings.append(DepFinding("warning", "lockfile_invalid", "package-lock.json illisible : ignoré.", file))
        return False
    allowed = {"registry.npmjs.org"}
    if settings.npm_registry_url:
        allowed.add(urlparse(settings.npm_registry_url).hostname or "")
    entries = list((lock.get("packages") or {}).values()) + list((lock.get("dependencies") or {}).values())
    for e in entries:
        if not isinstance(e, dict):
            continue
        res = e.get("resolved")
        if res and (urlparse(res).hostname not in allowed or not str(res).startswith(("https://", "http://"))):
            plan.findings.append(DepFinding("error", "lockfile_untrusted_registry",
                                            f"package-lock.json référence une source non autorisée : {str(res)[:70]}.", file, True))
            return False
        if res and not e.get("integrity"):
            plan.findings.append(DepFinding("warning", "lockfile_no_integrity", "package-lock.json sans empreinte d'intégrité : ignoré.", file))
            return False
    return bool(entries)


def build_plan(project, language: Optional[str], extra: Optional[List[str]], settings) -> DepPlan:
    """Plan d'installation validé pour le projet. language : python | node (javascript/typescript/node)."""
    plan = DepPlan()
    eco = "python" if language == "python" else "node" if language in ("javascript", "typescript", "node") else None
    if eco is None:
        return plan
    plan.ecosystem = eco
    if eco == "python":
        for f in ("requirements.txt", "requirements-dev.txt", "requirements-test.txt", "dev-requirements.txt", "test-requirements.txt"):
            if project.has(f):
                plan.files.append(f)
                parse_requirements(project.text(f) or "", plan, f, settings)
        if project.has("pyproject.toml"):
            plan.files.append("pyproject.toml")
            parse_pyproject(project.text("pyproject.toml") or "", plan, "pyproject.toml", settings)
        for line in extra or []:
            req = parse_requirement_line(line, plan, "(dependencies)", settings)
            if req:
                plan.packages.append(req)
    else:
        if project.has("package.json"):
            plan.files.append("package.json")
            parse_package_json(project.text("package.json") or "", plan, "package.json", settings)
        for item in extra or []:
            name, _, spec = (item[1:].partition("@") if item.startswith("@") else item.partition("@"))
            name = ("@" + name) if item.startswith("@") else name
            if not NODE_NAME.match(name) or not _node_spec_ok(spec):
                plan.findings.append(DepFinding("error", "dependency_invalid", f"Dépendance supplémentaire invalide : {item[:60]}.", "(dependencies)", True))
                continue
            if _policy(name, settings, plan, "(dependencies)"):
                plan.node_deps.setdefault("dependencies", {})[name] = spec or "*"
                plan.declared.append(name.lower())
                plan.packages.append(f"{name}@{spec or '*'}")
        if project.has("package-lock.json"):
            plan.files.append("package-lock.json")
            if not extra and parse_package_lock(project.text("package-lock.json") or "", plan, "package-lock.json", settings):
                plan.lock_file, plan.use_lock = "package-lock.json", True
    plan.packages = list(dict.fromkeys(plan.packages))
    plan.declared = sorted(set(plan.declared))
    if len(plan.packages) > settings.max_dependencies:
        plan.findings.append(DepFinding("error", "too_many_dependencies",
                                        f"{len(plan.packages)} dépendances (maximum {settings.max_dependencies}).", "", True))
    return plan


def synthetic_package_json(plan: DepPlan) -> bytes:
    """package.json fabriqué par le serveur : seules les trois listes de dépendances validées, rien d'autre
    (ni scripts, ni overrides, ni .npmrc du projet)."""
    data = {"name": "mce-deps", "version": "0.0.0", "private": True}
    for k in ("dependencies", "devDependencies", "optionalDependencies"):
        if plan.node_deps.get(k):
            data[k] = plan.node_deps[k]
    return json.dumps(data, indent=1).encode()
