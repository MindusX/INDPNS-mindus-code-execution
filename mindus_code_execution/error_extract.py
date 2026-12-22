"""Extraction d'erreurs (cœur de l'outil code_fix_errors). Ne corrige RIEN : produit un rapport structuré — fichier, ligne,
nature de l'erreur, extrait de code, indice déterministe — que le modèle IA de Mindus Forge utilise pour proposer une correction."""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

from .analysis import Finding

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PY_FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+)(?:, in (.+))?$')
_PY_EXC = re.compile(r"^((?:[A-Za-z_][\w.]*\.)?[A-Z][A-Za-z0-9_]*(?:Error|Exception|Exit|Interrupt|Warning)|KeyboardInterrupt|StopIteration)(?:: (.*))?$")
_TSC = re.compile(r"^(?P<file>[^\s(][^()]*?)\((?P<line>\d+),(?P<col>\d+)\): (?P<sev>error|warning) (?P<code>TS\d+): (?P<msg>.*)$")
_NODE_SYNTAX_HEAD = re.compile(r"^(?:file://)?(?P<file>/[^\s:]+|[A-Za-z]:[^\s:]+|[^\s:]+\.(?:c|m)?[jt]s):(?P<line>\d+)\s*$")
_NODE_FRAME = re.compile(r"at (?:.*? \()?(?:file://)?(?P<file>/work/[^\s():]+|/[^\s():]+\.(?:c|m)?[jt]s|[^\s():]+\.(?:c|m)?[jt]s):(?P<line>\d+):(?P<col>\d+)\)?")

HINTS = {
    "ModuleNotFoundError": "Ajoutez le paquet manquant à requirements.txt (ou corrigez le nom du module / le chemin d'import local).",
    "ImportError": "Vérifiez que le nom importé existe dans le module visé et que les imports ne sont pas circulaires.",
    "SyntaxError": "Corrigez la syntaxe à la ligne indiquée.",
    "IndentationError": "Corrigez l'indentation (espaces/tabulations) à la ligne indiquée.",
    "NameError": "Définissez ou importez le nom utilisé avant son appel.",
    "AttributeError": "L'objet n'a pas cet attribut : vérifiez le nom ou le type de l'objet.",
    "TypeError": "Types ou nombre d'arguments incompatibles à cet appel.",
    "KeyError": "Clé absente du dictionnaire : vérifiez la clé ou utilisez .get().",
    "FileNotFoundError": "Le fichier attendu n'existe pas dans le projet : ajoutez-le ou corrigez le chemin (le répertoire courant est la racine du projet).",
    "MemoryError": "Le programme dépasse la mémoire autorisée : réduisez les structures en mémoire.",
    "RecursionError": "Récursion infinie ou trop profonde.",
    "Cannot find module": "Ajoutez la dépendance à package.json ou corrigez le chemin du require/import.",
    "ReferenceError": "Variable utilisée sans être déclarée.",
    "ERR_MODULE_NOT_FOUND": "Module introuvable : vérifiez le chemin (extension .js obligatoire en ESM) ou la dépendance.",
    "ERR_REQUIRE_ESM": "Mélange CommonJS/ESM : alignez « type » dans package.json et la syntaxe d'import.",
    "EADDRINUSE": "Le port est déjà pris : un serveur ne doit pas se lancer en boucle pendant les tests.",
}


def clean(text: str) -> str:
    return _ANSI.sub("", text or "").replace("\r", "")


def _rel(path: str) -> str:
    return re.sub(r"^(?:file://)?/work/", "", path)


def snippet(project, file: str, line: int, radius: int = 2) -> Optional[dict]:
    if not project or not file or line <= 0:
        return None
    txt = project.text(_rel(file))
    if txt is None:
        return None
    lines = txt.splitlines()
    if line > len(lines):
        return None
    lo, hi = max(1, line - radius), min(len(lines), line + radius)
    return {"start_line": lo, "lines": [{"n": n, "text": lines[n - 1][:200], "error": n == line} for n in range(lo, hi + 1)]}


def kind_of(text: str, exit_code=None, timed_out=False, oom=False, output_limit=False) -> str:
    t = text or ""
    if timed_out:
        return "timeout"
    if output_limit:
        return "output_limit_exceeded"
    if oom or re.search(r"MemoryError|heap out of memory|Cannot allocate memory|ArrayBuffer allocation failed|JavaScript heap", t):
        return "memory_exceeded"
    if re.search(r"SyntaxError|IndentationError|TabError|error TS1\d{3}:", t):
        return "syntax_error"
    if re.search(r"ModuleNotFoundError|No module named|Cannot find module|ERR_MODULE_NOT_FOUND|error TS2307", t):
        return "dependency_error"
    if re.search(r"error TS\d+", t):
        return "type_error"
    if re.search(r"BlockingIOError|Resource temporarily unavailable|can't start new thread|EAGAIN|fork: retry", t):
        return "process_limit"
    if re.search(r"No space left on device|File too large|ENOSPC|EFBIG", t):
        return "disk_limit"
    if exit_code in (137, 143) or (exit_code and exit_code > 128):
        return "killed"
    return "runtime_error"


def extract(stdout: str, stderr: str, project=None, language: str = "") -> List[Finding]:
    text = clean(stderr) + "\n" + clean(stdout)
    out: List[Finding] = []
    lines = text.splitlines()
    # ---- tracebacks Python
    i = 0
    while i < len(lines):
        if lines[i].startswith("Traceback (most recent call last):"):
            frames, j = [], i + 1
            while j < len(lines) and (lines[j].startswith((" ", "\t")) or _PY_FRAME.match(lines[j])):
                m = _PY_FRAME.match(lines[j])
                if m:
                    frames.append((m.group(1), int(m.group(2)), m.group(3) or ""))
                j += 1
            exc_line = lines[j] if j < len(lines) else ""
            me = _PY_EXC.match(exc_line.strip())
            if me:
                user = [f for f in frames if f[0].startswith("/work/") or not f[0].startswith("/")]
                loc = (user or frames or [("", 0, "")])[-1]
                etype = me.group(1).split(".")[-1]
                out.append(Finding("error", "runtime", f"python.{etype}", exc_line.strip()[:300], _rel(loc[0]), loc[1], 0,
                                   HINTS.get(etype, ""), "runtime"))
            i = j
        i += 1
    # ---- SyntaxError Python (hors traceback)
    for m in re.finditer(r'File "([^"]+)", line (\d+)\n(?:[^\n]*\n){0,3}?\s*(SyntaxError|IndentationError|TabError): ([^\n]*)', text):
        if not any(f.file == _rel(m.group(1)) and f.line == int(m.group(2)) for f in out):
            out.append(Finding("error", "syntax", f"python.{m.group(3)}", f"{m.group(3)}: {m.group(4)}", _rel(m.group(1)), int(m.group(2)), 0,
                               HINTS.get(m.group(3), ""), "runtime"))
    # ---- tsc
    for l in lines:
        m = _TSC.match(l.strip())
        if m:
            code = m.group("code")
            out.append(Finding("error" if m.group("sev") == "error" else "warning", "type" if code not in ("TS2307",) else "dependency",
                               f"ts.{code}", f"{code}: {m.group('msg')}"[:300], _rel(m.group("file")), int(m.group("line")), int(m.group("col")),
                               "Corrigez le typage à cet endroit." if code != "TS2307" else HINTS["Cannot find module"], "compile"))
    # ---- Node : erreurs de syntaxe (node --check) et exceptions
    for idx, l in enumerate(lines):
        m = _NODE_SYNTAX_HEAD.match(l.strip())
        if m and idx + 1 < len(lines):
            nxt = [x for x in lines[idx + 1:idx + 8] if re.match(r"^(\w*Error): ", x.strip())]
            if nxt:
                em = re.match(r"^(\w*Error): (.*)$", nxt[0].strip())
                out.append(Finding("error", "syntax" if em.group(1) == "SyntaxError" else "runtime", f"node.{em.group(1)}", f"{em.group(1)}: {em.group(2)}"[:300],
                                   _rel(m.group("file")), int(m.group("line")), 0, HINTS.get(em.group(1), ""), "runtime"))
    for idx, l in enumerate(lines):
        m = re.match(r"^(?:Uncaught )?((?:\w+)?Error|TypeError|ReferenceError|RangeError)(?: \[(\w+)\])?: (.*)$", l.strip())
        if m and not any(f.message.startswith(m.group(1)) for f in out):
            loc = next((_NODE_FRAME.search(x) for x in lines[idx + 1:idx + 12] if _NODE_FRAME.search(x) and "node_modules" not in x and "node:internal" not in x), None)
            code = m.group(2) or ""
            hint = HINTS.get(code) or HINTS.get(m.group(1)) or (HINTS["Cannot find module"] if "Cannot find module" in m.group(3) else "")
            out.append(Finding("error", "runtime", f"node.{m.group(1)}", f"{m.group(1)}: {m.group(3)}"[:300], _rel(loc.group("file")) if loc else "",
                               int(loc.group("line")) if loc else 0, int(loc.group("col")) if loc else 0, hint, "runtime"))
    # ---- sortie de vérification JS : [{"file":..., "stderr":...}]
    for l in lines:
        if l.startswith('[{"file"'):
            try:
                for item in json.loads(l):
                    sub = extract("", item.get("stderr", ""), project, "javascript")
                    if sub:
                        for f in sub:
                            f.file = f.file or _rel(item["file"])
                        out += sub
                    else:
                        out.append(Finding("error", "syntax", "node.check", "Erreur de syntaxe JavaScript.", _rel(item["file"]), 0, 0, HINTS["SyntaxError"], "runtime"))
            except ValueError:
                pass
    seen, uniq = set(), []
    for f in out:
        k = (f.check, f.file, f.line, f.message[:80])
        if k not in seen:
            seen.add(k); uniq.append(f)
    return uniq[:60]


def build_error_report(findings: List[Finding], project=None, extra_failures: Optional[List[dict]] = None) -> dict:
    """Rapport exploitable par le modèle : regroupé par fichier, avec extraits de code et pistes de correction."""
    by_file: Dict[str, dict] = {}
    items = []
    for f in findings:
        d = f.to_dict()
        sn = snippet(project, f.file, f.line)
        if sn:
            d["snippet"] = sn
        items.append(d)
        if f.file:
            e = by_file.setdefault(f.file, {"file": f.file, "lines": [], "issues": 0})
            e["issues"] += 1
            if f.line and f.line not in e["lines"]:
                e["lines"].append(f.line)
    for tf in extra_failures or []:
        d = {"severity": "error", "category": "test", "check": "test.failure", "message": f"{tf.get('name')}: {tf.get('message')}"[:400],
             "file": tf.get("file", ""), "line": tf.get("line", 0), "column": 0, "source": "tests", "key": f"test:{tf.get('name')}"}
        sn = snippet(project, d["file"], d["line"])
        if sn:
            d["snippet"] = sn
        items.append(d)
        if d["file"]:
            e = by_file.setdefault(d["file"], {"file": d["file"], "lines": [], "issues": 0})
            e["issues"] += 1
            if d["line"] and d["line"] not in e["lines"]:
                e["lines"].append(d["line"])
    cats: Dict[str, int] = {}
    for it in items:
        cats[it["category"]] = cats.get(it["category"], 0) + 1
    steps = []
    for it in items[:8]:
        if it.get("hint"):
            where = f"{it['file']}:{it['line']}" if it.get("file") else "projet"
            steps.append(f"[{where}] {it['hint']}")
    return {"issue_count": len(items), "categories": cats, "files": sorted(by_file.values(), key=lambda e: -e["issues"]),
            "findings": items[:40], "suggested_next_steps": list(dict.fromkeys(steps)),
            "note": "Ce rapport décrit les erreurs ; la correction du code est produite par le modèle IA de Mindus Forge, puis les fichiers corrigés sont renvoyés pour un nouveau test."}
