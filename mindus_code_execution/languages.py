"""Adaptateurs de langages : pour chaque langage, runtime, détection du point d'entrée, commandes d'exécution, de
vérification et de test, gestion des dépendances. Ajouter un langage = ajouter un adaptateur (PHP, Java, Go… plus tard)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .errors import BadRequest, Unsupported

NODE_LINK = '[ -e node_modules ] || { [ -d /deps/node/node_modules ] && ln -s /deps/node/node_modules node_modules; }; '
NODE_CHECK_JS = ("const {spawnSync}=require('child_process');const out=[];"
                 "for(const f of process.argv.slice(1)){const r=spawnSync(process.execPath,['--check',f],{encoding:'utf8'});"
                 "if(r.status!==0)out.push({file:f,stderr:(r.stderr||'').slice(0,4000)});}"
                 "console.log(JSON.stringify(out));")
TS_OUT = ".mce-out"


@dataclass(frozen=True)
class Lang:
    name: str
    runtime: Optional[str]            # image d'exécution : "python" | "node" | None (statique)
    version: str                      # version de runtime visée (informatif ; voir images/)
    extensions: Tuple[str, ...]
    entry_candidates: Tuple[str, ...] = ()
    static: bool = False
    dep_ecosystem: Optional[str] = None
    test_frameworks: Tuple[str, ...] = ()
    notes: str = ""


LANGS: Dict[str, Lang] = {
    "python": Lang("python", "python", "3.12", (".py",), ("main.py", "app.py", "run.py", "server.py", "index.py", "cli.py", "__main__.py", "manage.py"),
                   dep_ecosystem="python", test_frameworks=("pytest", "unittest", "custom")),
    "javascript": Lang("javascript", "node", "22", (".js", ".mjs", ".cjs"), ("index.js", "main.js", "app.js", "server.js", "src/index.js", "src/main.js", "src/app.js", "index.mjs"),
                       dep_ecosystem="node", test_frameworks=("jest", "vitest", "node-test", "custom"), notes="inclut Node.js"),
    "typescript": Lang("typescript", "node", "22", (".ts", ".tsx", ".mts", ".cts"), ("index.ts", "main.ts", "app.ts", "server.ts", "src/index.ts", "src/main.ts", "src/app.ts"),
                       dep_ecosystem="node", test_frameworks=("vitest", "jest", "node-test", "custom"), notes="compilation tsc puis exécution Node"),
    "html": Lang("html", None, "-", (".html", ".htm"), ("index.html",), static=True, notes="analyse et aperçu uniquement"),
    "css": Lang("css", None, "-", (".css",), (), static=True, notes="analyse uniquement"),
}
ALIASES = {"node": "javascript", "nodejs": "javascript", "js": "javascript", "ts": "typescript", "py": "python", "python3": "python"}
PLANNED = ["php", "java", "go", "ruby", "c", "cpp"]


def canonical(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    n = ALIASES.get(name.lower(), name.lower())
    return n if n in LANGS else None


def get(name: str) -> Lang:
    c = canonical(name)
    if not c:
        raise Unsupported(f"Langage non pris en charge : {name}. Disponibles : {', '.join(LANGS)}. Prévus : {', '.join(PLANNED)}.")
    return LANGS[c]


def detect_language(project) -> str:
    counts = {k: 0 for k in LANGS}
    for p in project.paths:
        if "node_modules/" in p:
            continue
        ext = os.path.splitext(p)[1].lower()
        for k, lang in LANGS.items():
            if ext in lang.extensions:
                counts[k] += 1
    if project.has("tsconfig.json") and counts["typescript"]:
        return "typescript"
    if counts["python"] and counts["python"] >= max(counts["javascript"], counts["typescript"]):
        return "python"
    if counts["typescript"] and counts["typescript"] >= counts["javascript"]:
        return "typescript"
    if counts["javascript"]:
        return "javascript"
    if counts["python"]:
        return "python"
    if counts["html"] or counts["css"]:
        return "html"
    raise BadRequest("Langage non détectable : indiquez « language ».")


def detect_entry(lang: Lang, project, requested: Optional[str] = None) -> Optional[str]:
    if requested:
        from .security import normalize_path
        try:
            req = normalize_path(requested)
        except ValueError:
            raise BadRequest("entrypoint invalide.")
        return req
    if lang.dep_ecosystem == "node" and project.has("package.json"):
        try:
            pkg = json.loads(project.text("package.json") or "{}")
        except ValueError:
            pkg = {}
        main = pkg.get("main")
        if isinstance(main, str) and project.has(os.path.normpath(main)):
            return os.path.normpath(main)
        start = (pkg.get("scripts") or {}).get("start", "") if isinstance(pkg.get("scripts"), dict) else ""
        m = re.search(r"\bnode\s+([\w./-]+\.(?:js|mjs|cjs))", start)
        if m and project.has(os.path.normpath(m.group(1))):
            return os.path.normpath(m.group(1))
    for cand in lang.entry_candidates:
        if project.has(cand):
            return cand
    own = [p for p in project.paths if p.endswith(lang.extensions) and "/" not in p and not re.search(r"(^|[/_.])(test|spec)", p)]
    if len(own) == 1:
        return own[0]
    return None


# ------------------------------------------------------------------------------ TypeScript
def ts_config_bytes(ts_info: dict) -> bytes:
    opts = {"target": "ES2022", "lib": ["ES2022"], "module": "NodeNext", "moduleResolution": "NodeNext", "strict": True,
            "esModuleInterop": True, "skipLibCheck": True, "forceConsistentCasingInFileNames": True, "noEmitOnError": True}
    if ts_info.get("type_roots"):
        opts["typeRoots"] = [ts_info["type_roots"]]
        opts["types"] = ["node"]
    cfg = {"compilerOptions": opts, "include": ["**/*.ts", "**/*.mts", "**/*.cts"],
           "exclude": ["node_modules", TS_OUT, "dist", "build", "**/*.d.ts"]}
    return json.dumps(cfg, indent=1).encode()


def ts_setup(project, ts_info: dict) -> Tuple[str, Dict[str, bytes]]:
    """Retourne (fichier de configuration tsc, fichiers à ajouter). La configuration du projet est respectée si elle existe."""
    if project.has("tsconfig.json"):
        return "tsconfig.json", {}
    return "tsconfig.mce.json", {"tsconfig.mce.json": ts_config_bytes(ts_info)}


@dataclass
class Plan:
    runtime: str
    argv: List[str]
    extra_files: Dict[str, bytes] = field(default_factory=dict)
    framework: str = ""
    needs_deps: bool = False


def check_plan(lang: Lang, project, ts_info: dict) -> Optional[Plan]:
    """Vérification de syntaxe/compilation réelle, faite par le runner (jamais par la passerelle)."""
    if lang.name == "javascript":
        files = [p for p in project.paths if p.endswith((".js", ".mjs", ".cjs")) and "node_modules/" not in p and not p.startswith(".mce-out/")][:200]
        return Plan("node", ["node", "-e", NODE_CHECK_JS, *files]) if files else None
    if lang.name == "typescript":
        cfg, extra = ts_setup(project, ts_info)
        if not any(p.endswith((".ts", ".mts", ".cts")) for p in project.paths):
            return None
        return Plan("node", ["/bin/sh", "-c", NODE_LINK + 'exec tsc -p "$1" --noEmit --pretty false', "sh", cfg], extra, needs_deps=True)
    return None


def exec_plan(lang: Lang, entry: str, args: List[str], project, ts_info: dict) -> Plan:
    if lang.name == "python":
        return Plan("python", ["python3", "-u", "-B", entry, *args], needs_deps=True)
    if lang.name == "javascript":
        return Plan("node", ["/bin/sh", "-c", NODE_LINK + 'exec node "$@"', "sh", entry, *args], needs_deps=True)
    if lang.name == "typescript":
        cfg, extra = ts_setup(project, ts_info)
        out = re.sub(r"\.(ts|mts|cts)$", lambda m: {".ts": ".js", ".mts": ".mjs", ".cts": ".cjs"}[m.group(0)], entry)
        script = (NODE_LINK + 'cfg="$1"; out="$2"; shift 2; '
                  f'tsc -p "$cfg" --noEmit false --outDir {TS_OUT} --rootDir . --pretty false && exec node "{TS_OUT}/$out" "$@"')
        return Plan("node", ["/bin/sh", "-c", script, "sh", cfg, out, *args], extra, needs_deps=True)
    raise Unsupported(f"« {lang.name} » est un langage statique : utilisez l'analyse et l'aperçu, pas l'exécution.")


# ------------------------------------------------------------------------------ tests
def _py_test_files(project) -> List[str]:
    return [p for p in project.paths if re.search(r"(^|/)(test_[^/]+|[^/]+_test)\.py$", p) and "site-packages" not in p]


def _node_pkg(project) -> dict:
    try:
        return json.loads(project.text("package.json") or "{}") if project.has("package.json") else {}
    except ValueError:
        return {}


def detect_framework(lang: Lang, project, requested: str = "auto") -> str:
    if requested and requested != "auto":
        return requested
    if lang.name == "python":
        files = _py_test_files(project)
        texts = [project.text(p) or "" for p in files]
        cfg = any(project.has(f) for f in ("pytest.ini", "conftest.py", "tox.ini")) or "[tool.pytest" in (project.text("pyproject.toml") or "")
        uses_pytest = cfg or any(re.search(r"^\s*(import pytest|from pytest)", t, re.M) for t in texts)
        uses_unittest = any(re.search(r"^\s*(import unittest|from unittest)", t, re.M) for t in texts)
        return "unittest" if uses_unittest and not uses_pytest else "pytest"
    pkg = _node_pkg(project)
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    if "vitest" in deps or any(project.has(f"vitest.config.{e}") for e in ("ts", "js", "mjs")):
        return "vitest"
    if "jest" in deps or any(project.has(f"jest.config.{e}") for e in ("js", "ts", "cjs", "mjs", "json")):
        return "jest"
    return "node-test"


def test_plan(lang: Lang, project, framework: str, paths: List[str], command: Optional[List[str]], ts_info: dict) -> Plan:
    fw = framework
    if fw not in lang.test_frameworks and fw != "custom":
        raise BadRequest(f"Le framework « {fw} » n'est pas pris en charge pour {lang.name} (disponibles : {', '.join(lang.test_frameworks)}).")
    if fw == "custom":
        if not command:
            raise BadRequest("framework=custom exige « command ».")
        if command[0] not in ("python", "python3", "node"):
            raise Unsupported("Commande personnalisée : seuls « python », « python3 » et « node » sont autorisés comme exécutable.")
        runtime = "python" if command[0].startswith("python") else "node"
        return Plan(runtime, ["/bin/sh", "-c", NODE_LINK + 'exec "$@"', "sh", *command] if runtime == "node" else command, framework="custom", needs_deps=True)
    if lang.name == "python":
        if fw == "pytest":
            argv = ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rA", "--tb=short", "--color=no", *paths]
        else:
            mods = []
            for p in (paths or _py_test_files(project)):
                m = re.sub(r"\.py$", "", p).replace("/", ".")
                if re.fullmatch(r"[A-Za-z_][\w.]*", m):
                    mods.append(m)
            if not mods:
                return Plan("python", ["python3", "-c", "print('Ran 0 tests in 0.000s'); print('NO TESTS')"], framework="unittest")
            argv = ["python3", "-m", "unittest", "-v", *mods]
        return Plan("python", argv, framework=fw, needs_deps=True)
    base = NODE_LINK + 'exec "$@"'
    if lang.name == "javascript" or fw in ("jest", "vitest", "node-test"):
        if fw == "jest":
            cmd = ["npx", "--no-install", "jest", "--json", "--ci", "--colors=false", *paths]
        elif fw == "vitest":
            cmd = ["npx", "--no-install", "vitest", "run", "--reporter=json", *paths]
        else:
            if lang.name == "typescript":
                cfg, extra = ts_setup(project, ts_info)
                script = (NODE_LINK + f'tsc -p "$1" --noEmit false --outDir {TS_OUT} --rootDir . --pretty false && shift && '
                          f'exec node --test --test-reporter=tap "$@"')
                tpaths = paths or [f"{TS_OUT}/**/*.test.js", f"{TS_OUT}/**/test_*.js", f"{TS_OUT}/**/*.spec.js"]
                return Plan("node", ["/bin/sh", "-c", script, "sh", cfg, *tpaths], extra, framework="node-test", needs_deps=True)
            cmd = ["node", "--test", "--test-reporter=tap", *paths]
        return Plan("node", ["/bin/sh", "-c", base, "sh", *cmd], framework=fw, needs_deps=True)
    return Plan("node", ["/bin/sh", "-c", base, "sh", "node", "--test", "--test-reporter=tap", *paths], framework="node-test", needs_deps=True)
