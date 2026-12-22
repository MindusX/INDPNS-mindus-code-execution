"""Analyse statique d'un projet (aucune exécution de code utilisateur dans cette passerelle).
Python : compilation sans exécution dans un sous-processus à ressources bornées. JS/HTML/CSS/JSON : analyse lexicale.
La vérification de syntaxe JavaScript/TypeScript réelle (node --check, tsc) est confiée au runner par engine.py."""
from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional

from .dependencies import NODE_BUILTINS, DepPlan

PY_EXT = (".py",)
JS_EXT = (".js", ".mjs", ".cjs", ".jsx")
TS_EXT = (".ts", ".tsx", ".mts", ".cts")
SKIP_DIRS = ("node_modules/", ".git/", "__pycache__/", "dist/", "build/", ".venv/", "venv/", ".mce-out/")


@dataclass
class Finding:
    severity: str
    category: str
    check: str
    message: str
    file: str = ""
    line: int = 0
    column: int = 0
    hint: str = ""
    source: str = "static"

    def to_dict(self) -> dict:
        d = {"severity": self.severity, "category": self.category, "check": self.check, "message": self.message,
             "file": self.file, "line": self.line, "column": self.column, "source": self.source}
        if self.hint:
            d["hint"] = self.hint
        d["key"] = f"{self.check}:{self.file}:{self.line}:{self.message[:60]}"
        return d


def f_from(d: dict) -> Finding:
    return Finding(d["severity"], d["category"], d["check"], d["message"], d.get("file", ""), d.get("line", 0), d.get("column", 0), d.get("hint", ""))


def _skip(path: str) -> bool:
    p = path + ""
    return any(("/" + p).find("/" + s) >= 0 for s in SKIP_DIRS)


def project_files(project, exts) -> Dict[str, str]:
    return {p: project.text(p) for p in project.paths if p.endswith(exts) and not _skip(p)}


# ------------------------------------------------------------------------------ Python
def python_checks(project, plan: DepPlan, timeout: int = 25) -> List[Finding]:
    files = project_files(project, PY_EXT)
    if not files:
        return []
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    payload = json.dumps({"files": files, "declared": plan.declared, "has_dep_file": bool(plan.files)})
    code = f"import sys; sys.path.insert(0, {root!r}); from mindus_code_execution import analysis_worker as w; w.main()"
    try:
        r = subprocess.run([sys.executable, "-S", "-E", "-c", code], input=payload, capture_output=True, text=True, timeout=timeout, cwd="/")
    except subprocess.TimeoutExpired:
        return [Finding("warning", "static", "python.analysis_timeout", "L'analyse statique Python a dépassé son délai : résultats incomplets.")]
    if r.returncode != 0:
        return [Finding("warning", "static", "python.analysis_failed", "L'analyse statique Python a échoué (fichier trop complexe ?) : résultats incomplets.")]
    try:
        return [f_from(d) for d in json.loads(r.stdout)]
    except ValueError:
        return [Finding("warning", "static", "python.analysis_failed", "Résultat d'analyse Python illisible.")]


# ------------------------------------------------------------------------------ JavaScript / TypeScript
_IMPORT_RX = [
    re.compile(r"""(?:^|[^\w$.])import\s+(?:[\w$*{}\s,]+?\s+from\s+)?(['"])([^'"\n]+)\1"""),
    re.compile(r"""(?:^|[^\w$.])export\s+(?:\*|\{[^}]*\})\s*(?:as\s+\w+\s*)?from\s+(['"])([^'"\n]+)\1"""),
    re.compile(r"""\brequire\s*\(\s*(['"])([^'"\n]+)\1\s*\)"""),
    re.compile(r"""\bimport\s*\(\s*(['"])([^'"\n]+)\1\s*\)"""),
]


def strip_js_comments(src: str) -> str:
    out, i, n, state = [], 0, len(src), None
    while i < n:
        c, nxt = src[i], src[i + 1] if i + 1 < n else ""
        if state is None:
            if c == "/" and nxt == "/":
                state = "line"; out.append("  "); i += 2; continue
            if c == "/" and nxt == "*":
                state = "block"; out.append("  "); i += 2; continue
            if c in "'\"`":
                state = c
            out.append(c)
        elif state == "line":
            out.append("\n" if c == "\n" else " ")
            if c == "\n":
                state = None
        elif state == "block":
            out.append("\n" if c == "\n" else " ")
            if c == "*" and nxt == "/":
                out.append(" "); i += 1; state = None
        else:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1]); i += 1
            elif c == state or (c == "\n" and state != "`"):
                state = None
        i += 1
    return "".join(out)


def resolve_js(project_paths: set, base_dir: str, spec: str) -> Optional[str]:
    target = posixpath.normpath(posixpath.join(base_dir, spec))
    cands = [target] + [target + e for e in (".js", ".mjs", ".cjs", ".json", ".ts", ".tsx", ".jsx", ".mts", ".cts")] + \
            [posixpath.join(target, "index" + e) for e in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")]
    if spec.endswith(".js"):    # TypeScript écrit « ./x.js » pour « x.ts »
        stem = target[:-3]
        cands += [stem + ".ts", stem + ".tsx"]
    for c in cands:
        if c in project_paths:
            return c
    return None


def js_checks(project, plan: DepPlan) -> List[Finding]:
    out: List[Finding] = []
    paths = set(project.paths)
    declared = set(plan.declared)
    ts_alias_roots = []
    for cfgname in ("tsconfig.json", "jsconfig.json"):
        if project.has(cfgname):
            try:
                cfg = json.loads(re.sub(r"//.*|/\*.*?\*/", "", project.text(cfgname) or "{}", flags=re.S))
                ts_alias_roots += list((cfg.get("compilerOptions", {}).get("paths") or {}).keys())
            except ValueError:
                pass
    for path, src in project_files(project, JS_EXT + TS_EXT).items():
        text = strip_js_comments(src)
        seen = set()
        for rx in _IMPORT_RX:
            for m in rx.finditer(text):
                spec = m.group(2)
                line = text.count("\n", 0, m.start(2)) + 1
                if (spec, line) in seen:
                    continue
                seen.add((spec, line))
                if spec.startswith("."):
                    if not resolve_js(paths, posixpath.dirname(path), spec):
                        out.append(Finding("error", "import", "js.import_unresolved", f"Module local introuvable : « {spec} ».", path, line, 0,
                                           "Vérifiez le chemin relatif et l'extension du fichier importé.", "static"))
                elif spec.startswith(("node:", "data:", "http:", "https:", "#")) or spec.startswith("/"):
                    continue
                else:
                    pkg = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
                    if pkg in NODE_BUILTINS or any(spec.startswith(a.rstrip("*")) for a in ts_alias_roots if a.rstrip("*")):
                        continue
                    if pkg.lower() not in declared:
                        out.append(Finding("error", "dependency", "js.dependency_missing",
                                           f"« {pkg} » est importé mais absent de package.json.", path, line, 0,
                                           f"Ajoutez « {pkg} » aux dépendances de package.json." if project.has("package.json")
                                           else "Créez package.json et déclarez cette dépendance.", "static"))
    return out


# ------------------------------------------------------------------------------ HTML / CSS / JSON
class _Refs(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.refs: List[tuple] = []
        self.ids: Dict[str, int] = {}
        self.dups: List[tuple] = []
        self.anchors: List[tuple] = []
        self.has_title = self.has_doctype = False
        self._in_title = False

    def handle_decl(self, decl):
        if decl.lower().startswith("doctype"):
            self.has_doctype = True

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        line = self.getpos()[0]
        if tag == "title":
            self._in_title = True
        if a.get("id"):
            if a["id"] in self.ids:
                self.dups.append((a["id"], line))
            self.ids[a["id"]] = line
        for attr, kinds in (("src", ("script", "img", "source", "audio", "video", "iframe", "embed", "track")),
                            ("href", ("link", "a", "area")), ("action", ("form",)), ("poster", ("video",))):
            v = a.get(attr)
            if v and tag in kinds:
                if tag == "a" and v.startswith("#") and len(v) > 1:
                    self.anchors.append((v[1:], line))
                else:
                    self.refs.append((tag, v.strip(), line))
        if tag == "link" and (a.get("rel") or "").lower() == "stylesheet" and not a.get("href"):
            self.refs.append(("link", "", line))

    def handle_data(self, data):
        if self._in_title and data.strip():
            self.has_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False


def web_checks(project) -> List[Finding]:
    out: List[Finding] = []
    paths = set(project.paths)
    for path in [p for p in project.paths if p.lower().endswith((".html", ".htm")) and not _skip(p)]:
        p = _Refs()
        try:
            p.feed(project.text(path) or "")
            p.close()
        except Exception:
            out.append(Finding("warning", "syntax", "html.unparseable", "HTML non analysable.", path))
            continue
        if not p.has_doctype:
            out.append(Finding("info", "static", "html.doctype", "Déclaration <!DOCTYPE html> absente.", path))
        if not p.has_title:
            out.append(Finding("info", "static", "html.title", "Balise <title> absente ou vide.", path))
        for i, line in p.dups:
            out.append(Finding("warning", "static", "html.duplicate_id", f"id « {i} » en double.", path, line))
        for anchor, line in p.anchors:
            if anchor not in p.ids:
                out.append(Finding("warning", "reference", "html.anchor_missing", f"Ancre « #{anchor} » sans élément correspondant.", path, line))
        for tag, ref, line in p.refs:
            if not ref or ref.startswith(("http:", "https:", "//", "data:", "mailto:", "tel:", "javascript:", "#", "blob:")):
                continue
            clean = ref.split("#")[0].split("?")[0]
            if not clean:
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), clean)) if not clean.startswith("/") else clean.lstrip("/")
            if target not in paths and target + "/index.html" not in paths and not (tag == "form"):
                out.append(Finding("error", "reference", "html.reference_missing",
                                   f"<{tag}> pointe vers « {ref} » qui n'existe pas dans le projet.", path, line, 0,
                                   "Ajoutez le fichier ou corrigez le chemin."))
    for path in [p for p in project.paths if p.lower().endswith(".css") and not _skip(p)]:
        css = re.sub(r"/\*.*?\*/", "", project.text(path) or "", flags=re.S)
        opened, closed = css.count("{"), css.count("}")
        if opened != closed:
            out.append(Finding("error", "syntax", "css.unbalanced_braces",
                               f"Accolades déséquilibrées ({opened} ouvrantes / {closed} fermantes).", path, 0, 0,
                               "Une règle CSS n'est pas fermée."))
        for m in re.finditer(r"url\(\s*(['\"]?)([^)'\"]+)\1\s*\)", css):
            ref = m.group(2).strip()
            if ref.startswith(("http:", "https:", "//", "data:", "#")):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), ref.split("?")[0].split("#")[0]))
            if target not in paths:
                out.append(Finding("warning", "reference", "css.url_missing", f"url(« {ref} ») introuvable dans le projet.", path,
                                   css.count("\n", 0, m.start()) + 1))
    for path in [p for p in project.paths if p.lower().endswith(".json") and not _skip(p)]:
        try:
            json.loads(project.text(path) or "")
        except ValueError as exc:
            if path.endswith(("tsconfig.json", "jsconfig.json")):
                continue                                  # ces fichiers acceptent les commentaires
            out.append(Finding("error", "syntax", "json.invalid", f"JSON invalide : {str(exc)[:100]}", path))
    return out


# ------------------------------------------------------------------------------ structure & orchestration
@dataclass
class AnalysisReport:
    language: str
    findings: List[Finding] = field(default_factory=list)
    structure: dict = field(default_factory=dict)
    skipped: List[dict] = field(default_factory=list)
    files_analyzed: int = 0

    @property
    def errors(self):
        return [f for f in self.findings if f.severity == "error"]

    def counts(self) -> dict:
        return {"errors": len(self.errors), "warnings": sum(f.severity == "warning" for f in self.findings),
                "info": sum(f.severity == "info" for f in self.findings)}


def structure(project, language: str, entry: Optional[str], plan: DepPlan) -> dict:
    paths = project.paths
    tests = [p for p in paths if re.search(r"(^|/)(test_[^/]+\.py|[^/]+_test\.py|[^/]+\.(test|spec)\.[jt]sx?|tests?/[^/]+\.(py|js|ts))$", p) and not _skip(p)]
    langs: Dict[str, int] = {}
    for p in paths:
        ext = os.path.splitext(p)[1].lower()
        if ext:
            langs[ext] = langs.get(ext, 0) + 1
    return {"entrypoint": entry, "language": language, "file_count": len(paths), "total_bytes": project.total_bytes,
            "test_files": tests[:50], "has_tests": bool(tests), "dependency_files": plan.files, "extensions": dict(sorted(langs.items(), key=lambda kv: -kv[1])[:10])}


def static_analyze(project, language: str, entry: Optional[str], plan: DepPlan) -> AnalysisReport:
    rep = AnalysisReport(language=language)
    rep.files_analyzed = sum(1 for p in project.paths if p.endswith(PY_EXT + JS_EXT + TS_EXT + (".html", ".htm", ".css", ".json")) and not _skip(p))
    for d in plan.findings:
        rep.findings.append(Finding("error" if d.blocking else d.severity, "dependency", f"deps.{d.code}", d.message, d.file))
    if language == "python":
        rep.findings += python_checks(project, plan)
    if language in ("javascript", "typescript", "node") or any(p.endswith(JS_EXT + TS_EXT) for p in project.paths):
        rep.findings += js_checks(project, plan)
    rep.findings += web_checks(project)
    if language != "python" and not any(p.endswith(PY_EXT) for p in project.paths):
        pass
    if entry and entry not in set(project.paths):
        rep.findings.append(Finding("error", "structure", "structure.entrypoint_missing", f"Point d'entrée introuvable : {entry}.", entry))
    rep.structure = structure(project, language, entry, plan)
    return rep
