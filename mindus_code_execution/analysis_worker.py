"""Analyse statique Python (compilation SANS exécution). Lancé dans un sous-processus à ressources limitées par
analysis.py ; n'importe que la bibliothèque standard. Entrée : JSON sur stdin ; sortie : JSON sur stdout."""
from __future__ import annotations

import ast
import builtins
import json
import posixpath
import sys

ALIASES = {
    "cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn", "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv", "jwt": "pyjwt", "dateutil": "python-dateutil", "OpenSSL": "pyopenssl", "Crypto": "pycryptodome",
    "serial": "pyserial", "attr": "attrs", "magic": "python-magic", "git": "gitpython", "docx": "python-docx", "pptx": "python-pptx",
    "fitz": "pymupdf", "skimage": "scikit-image", "flask_cors": "flask-cors", "flask_sqlalchemy": "flask-sqlalchemy",
    "flask_login": "flask-login", "flask_wtf": "flask-wtf", "flask_migrate": "flask-migrate", "flask_socketio": "flask-socketio",
    "socketio": "python-socketio", "engineio": "python-engineio", "jose": "python-jose", "telegram": "python-telegram-bot",
    "discord": "discord-py", "slugify": "python-slugify", "MySQLdb": "mysqlclient", "mysql": "mysql-connector-python",
    "zmq": "pyzmq", "usb": "pyusb", "psycopg2": "psycopg2-binary", "psycopg": "psycopg", "ruamel": "ruamel-yaml",
    "google": "google-api-python-client", "grpc": "grpcio", "markdown": "markdown", "multipart": "python-multipart",
    "dns": "dnspython", "win32api": "pywin32", "bson": "pymongo", "gridfs": "pymongo", "nacl": "pynacl", "jinja2": "jinja2",
    "pkg_resources": "setuptools", "setuptools": "setuptools", "_pytest": "pytest", "pytest": "pytest",
}
EQUIV = [{"psycopg2", "psycopg2-binary"}, {"opencv-python", "opencv-python-headless", "opencv-contrib-python"},
         {"pymongo", "motor"}, {"pillow", "pil"}]
STDLIB = set(sys.stdlib_module_names) | {"__future__"}
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__package__", "__builtins__", "__loader__",
                                 "__path__", "__class__", "__annotations__", "reveal_type", "__debug__"}


def norm(n: str) -> str:
    import re
    return re.sub(r"[-_.]+", "-", n).lower()


def finding(sev, cat, check, msg, file, line=0, col=0, hint=""):
    return {"severity": sev, "category": cat, "check": check, "message": msg, "file": file, "line": line or 0, "column": col or 0, "hint": hint}


def top_level_names(tree):
    names, star = set(), False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        names.add(n.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    star = True
                else:
                    names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            for n in ast.walk(node):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(n.name)
                elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    names.add(n.id)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    for a in n.names:
                        if a.name == "*":
                            star = True
                        else:
                            names.add((a.asname or a.name).split(".")[0])
    dynamic = star or "__getattr__" in names
    return names, dynamic


def bound_names(tree):
    out, star = set(), False
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
            if not isinstance(n, ast.ClassDef):
                a = n.args
                for x in a.posonlyargs + a.args + a.kwonlyargs + ([a.vararg] if a.vararg else []) + ([a.kwarg] if a.kwarg else []):
                    out.add(x.arg)
        elif isinstance(n, ast.Lambda):
            a = n.args
            for x in a.posonlyargs + a.args + a.kwonlyargs + ([a.vararg] if a.vararg else []) + ([a.kwarg] if a.kwarg else []):
                out.add(x.arg)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if a.name == "*":
                    star = True
                else:
                    out.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            out.update(n.names)
        elif hasattr(ast, "MatchAs") and isinstance(n, ast.MatchAs) and n.name:
            out.add(n.name)
        elif hasattr(ast, "MatchStar") and isinstance(n, ast.MatchStar) and n.name:
            out.add(n.name)
        elif hasattr(ast, "MatchMapping") and isinstance(n, ast.MatchMapping) and n.rest:
            out.add(n.rest)
    return out, star


def module_file(files, dotted, base_dirs):
    rel = dotted.replace(".", "/")
    for base in base_dirs:
        for cand in (posixpath.join(base, rel + ".py"), posixpath.join(base, rel, "__init__.py")):
            cand = posixpath.normpath(cand)
            if cand in files:
                return cand
        d = posixpath.normpath(posixpath.join(base, rel))
        if any(p.startswith(d + "/") for p in files):
            return d + "/"          # paquet « namespace » sans __init__.py
    return None


def analyze(files: dict, declared: list, has_dep_file: bool) -> list:
    out, trees = [], {}
    declared_n = {norm(d) for d in declared}
    for grp in EQUIV:
        if declared_n & grp:
            declared_n |= grp
    for path, src in files.items():
        try:
            compile(src, path, "exec", dont_inherit=True)
            trees[path] = ast.parse(src, path)
        except SyntaxError as e:
            out.append(finding("error", "syntax", "python.syntax", f"{e.__class__.__name__}: {e.msg}", path, e.lineno, e.offset,
                               "Corrigez la syntaxe à cette ligne." ))
        except (ValueError, RecursionError, MemoryError) as e:
            out.append(finding("error", "syntax", "python.syntax", f"Fichier non analysable ({type(e).__name__}).", path))
    infos = {p: top_level_names(t) for p, t in trees.items()}
    for path, tree in trees.items():
        pkg_dir = posixpath.dirname(path)
        base_dirs = [".", pkg_dir or "."]
        aliases = {}                      # alias -> fichier local importé par « import x »
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    top = a.name.split(".")[0]
                    loc = module_file(files, a.name, base_dirs)
                    if loc:
                        if loc.endswith(".py") and a.asname:
                            aliases[a.asname] = loc
                        elif loc.endswith(".py") and "." not in a.name:
                            aliases[a.name] = loc
                        continue
                    if top in STDLIB or module_file(files, top, base_dirs):
                        continue
                    chk(out, top, declared_n, has_dep_file, path, node)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = pkg_dir
                    for _ in range(node.level - 1):
                        base = posixpath.dirname(base)
                    dotted = node.module or ""
                    loc = module_file(files, dotted, [base or "."]) if dotted else (posixpath.join(base, "__init__.py") if posixpath.join(base, "__init__.py") in files else (base + "/"))
                    if not loc and dotted:
                        out.append(finding("error", "import", "python.import_unresolved",
                                           f"Import relatif introuvable : {'.' * node.level}{dotted}", path, node.lineno, node.col_offset,
                                           "Vérifiez le nom du module et sa présence dans le projet."))
                        continue
                    if loc and loc.endswith(".py"):
                        check_names(out, files, infos, loc, node, path)
                    continue
                mod = node.module or ""
                top = mod.split(".")[0]
                loc = module_file(files, mod, base_dirs)
                if loc:
                    if loc.endswith(".py"):
                        check_names(out, files, infos, loc, node, path)
                    else:
                        for a in node.names:
                            if a.name != "*" and not module_file(files, f"{mod}.{a.name}", base_dirs) and not any(
                                    p.startswith(loc) and p.endswith("__init__.py") for p in files):
                                pass
                    continue
                if top in STDLIB or module_file(files, top, base_dirs):
                    if module_file(files, top, base_dirs) and top not in STDLIB:
                        out.append(finding("error", "import", "python.import_unresolved",
                                           f"Module « {mod} » introuvable dans le projet (« {top} » existe mais pas ce sous-module).", path,
                                           node.lineno, node.col_offset, "Créez le fichier manquant ou corrigez le chemin d'import."))
                    continue
                chk(out, top, declared_n, has_dep_file, path, node)
        # attributs de modules locaux : « import util ; util.fonction() » où fonction n'existe pas
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                loc = aliases[node.value.id]
                names, dyn = infos.get(loc, (set(), True))
                if not dyn and node.attr not in names and not node.attr.startswith("__"):
                    out.append(finding("error", "reference", "python.attribute_missing",
                                       f"« {node.value.id}.{node.attr} » n'existe pas : {loc} ne définit pas « {node.attr} ».", path,
                                       node.lineno, node.col_offset, f"Ajoutez « {node.attr} » dans {loc} ou corrigez le nom."))
        bound, star = bound_names(tree)
        if not star:
            seen = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in bound and node.id not in BUILTINS:
                    key = (node.id, node.lineno)
                    if key not in seen:
                        seen.add(key)
                        out.append(finding("warning", "static", "python.undefined_name", f"Nom jamais défini : « {node.id} ».", path,
                                           node.lineno, node.col_offset, "Importez-le ou définissez-le (NameError probable à l'exécution)."))
    return out


def chk(out, top, declared_n, has_dep_file, path, node):
    cands = {norm(top), norm(ALIASES.get(top, top))}
    if cands & declared_n:
        return
    dist = ALIASES.get(top, top).lower().replace("_", "-")
    out.append(finding("error", "dependency", "python.dependency_missing",
                       f"« {top} » est importé mais n'est déclaré dans aucun fichier de dépendances.", path, node.lineno, node.col_offset,
                       f"Ajoutez « {dist} » à requirements.txt." if has_dep_file else f"Créez requirements.txt et ajoutez « {dist} » (ou retirez l'import)."))


def check_names(out, files, infos, loc, node, path):
    names, dyn = infos.get(loc, (set(), True))
    if dyn:
        return
    for a in node.names:
        if a.name != "*" and a.name not in names and not module_file(files, (node.module or "") + "." + a.name, [".", posixpath.dirname(path) or "."]):
            out.append(finding("error", "reference", "python.import_name_missing",
                               f"« {a.name} » n'existe pas dans {loc} (ImportError à l'exécution).", path, node.lineno, node.col_offset,
                               f"Définissez « {a.name} » dans {loc} ou corrigez l'import."))


def main():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    except Exception:
        pass
    sys.setrecursionlimit(3000)
    req = json.loads(sys.stdin.read())
    res = analyze(req["files"], req.get("declared", []), bool(req.get("has_dep_file")))
    sys.stdout.write(json.dumps(res))


if __name__ == "__main__":
    main()
