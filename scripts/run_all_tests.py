"""Lance toutes les suites, affiche un résumé honnête (réussis / échoués / IGNORÉS avec la raison) et écrit TEST_REPORT.md."""
import os
import platform
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUITES = [("API", "tests.test_api"), ("Langages (Python/JS/TS)", "tests.test_languages"), ("Tests (frameworks, rapports)", "tests.test_testing"),
          ("Sécurité", "tests.test_security"), ("Workflow de validation", "tests.test_workflow"), ("Dépendances", "tests.test_dependencies"),
          ("Runners, aperçu, observabilité", "tests.test_runners"), ("Documentation ↔ code", "tests.test_docs_consistency"),
          ("Docker réel (désactivé par défaut)", "tests.test_docker_live"), ("Adaptateur Forge (intégration)", "forge_adapter.tests.test_code_execution_tools")]


def main() -> int:
    rows, failed = [], False
    env = dict(os.environ)
    for title, mod in SUITES:
        t = time.time()
        p = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", mod, "-v"], cwd=ROOT, capture_output=True, text=True, env=env)
        out = p.stderr + p.stdout
        ran = re.search(r"Ran (\d+) tests? in", out)
        n = int(ran.group(1)) if ran else 0
        skipped = len(re.findall(r"\.\.\. skipped", out))
        fails = len(re.findall(r"\.\.\. (FAIL|ERROR)$", out, flags=re.M))
        reasons = sorted(set(re.findall(r"\.\.\. skipped '([^']*)'", out)))
        ok = p.returncode == 0
        failed |= not ok
        rows.append((title, mod, n, n - skipped - fails, fails, skipped, round(time.time() - t, 1), ok, reasons, out if not ok else ""))
        print(f"{'OK  ' if ok else 'FAIL'} {title:40s} {n:3d} tests  réussis={n - skipped - fails:3d}  échoués={fails}  ignorés={skipped}  ({rows[-1][6]} s)")
    tot = [sum(r[i] for r in rows) for i in (2, 3, 4, 5)]
    print(f"TOTAL : {tot[0]} tests — réussis {tot[1]}, échoués {tot[2]}, ignorés {tot[3]}")
    lines = ["# Rapport de tests", "", f"Généré par `scripts/run_all_tests.py` le {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} — Python {platform.python_version()} sur {platform.system()} {platform.release()}.",
             "Ce rapport est produit par une exécution réelle ; les tests IGNORÉS ne sont pas comptés comme réussis.", "",
             "| Suite | Module | Tests | Réussis | Échoués | Ignorés | Durée (s) |", "|---|---|---:|---:|---:|---:|---:|"]
    for title, mod, n, ok_n, f_n, s_n, secs, ok, reasons, _ in rows:
        lines.append(f"| {title} | `{mod}` | {n} | {ok_n} | {f_n} | {s_n} | {secs} |")
    lines += ["", f"**Total : {tot[0]} tests — {tot[1]} réussis, {tot[2]} échoués, {tot[3]} ignorés.**", ""]
    skips = [(t, r) for t, _, _, _, _, s, _, _, r, _ in rows if r]
    if skips:
        lines += ["## Tests ignorés et pourquoi", ""] + [f"* {t} : {', '.join(r)}" for t, r in skips] + [""]
    lines += ["## Ce que ce rapport ne prouve PAS", "",
              "* Le **runner Docker** n'est pas exécuté par cette suite (aucun démon Docker dans l'environnement de développement) : sa commande est vérifiée, pas son exécution. `tests/test_docker_live.py` (ignoré ici) le prouve sur votre machine runner.",
              "* Les tests de sécurité d'exécution portent sur le runner `namespace` de **développement** ; ils ne prouvent pas l'imperméabilité d'un noyau partagé (voir `SECURITY.md`).",
              "* pytest, Jest et Vitest ne sont pas installés ici : leurs analyseurs sont testés sur des sorties au format documenté, pas sur ces frameworks en marche.",
              "* Les `Dockerfile` (passerelle et images d'exécution), gunicorn et un vrai Space Hugging Face n'ont pas été construits/exécutés ici.", ""]
    open(os.path.join(ROOT, "TEST_REPORT.md"), "w", encoding="utf-8").write("\n".join(lines))
    for r in rows:
        if r[9]:
            print("\n===== ÉCHECS :", r[0], "=====\n", r[9][-3000:])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
