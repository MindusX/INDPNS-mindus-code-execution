# Tests

Tout est en `unittest` (aucune dépendance de test à installer) ; `pytest` fonctionne aussi si vous préférez (`pip install -r requirements-dev.txt`).

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -t .                                  # suite du service
FORGE_REPO_PATH=/chemin/vers/MindusAI python -m unittest forge_adapter.tests.test_code_execution_tools   # adaptateur Forge
python scripts/run_all_tests.py                                           # tout + rapport TEST_REPORT.md
```

## Ce que les tests exécutent réellement

La plupart des tests d'exécution tournent contre le runner **`namespace`** (espaces de noms Linux + chroot reconstruit + rlimits). Il exige **root** sur Linux avec
`unshare`, `setpriv`, `prlimit`, `chroot`, `tar`, `mount`. S'il n'est pas disponible, ces tests sont **SKIPPED** avec la raison — jamais comptés comme réussis.
Les tests JavaScript/TypeScript exigent `node` (et `tsc` pour TypeScript) ; sinon ils sont également SKIPPED.

| Fichier | Contenu |
|---|---|
| `test_api.py` | **A. API** : santé, readiness, authentification valide/invalide, routes d'administration, paramètres invalides, sessions inexistantes, erreur serveur (aucune fuite), identifiants de requête, 413, limitation de cadence, OpenAPI, secrets absents des journaux |
| `test_languages.py` | **B. Python**, **C. JavaScript**, **D. TypeScript** : programme valide, erreur de syntaxe, import/dépendance manquants, exception, boucle infinie/délai, mémoire, compilation TypeScript valide/erreurs de typage/échec |
| `test_testing.py` | **E. Tests** : tous réussis, un échec localisé, rapport vide/illisible, projet sans tests, détection de framework, commande personnalisée, délai ; analyseurs pytest/Jest/Vitest (sur *fixtures*) |
| `test_security.py` | **F. Sécurité** : fichiers de l'hôte, secrets, réseau, processus, ressources, isolation entre utilisateurs, expiration des sessions, chemins interdits, quotas, concurrence, production, **forme de la commande Docker**, archives piégées |
| `test_workflow.py` | boucle de correction, historique et comparaison des tentatives, budgets, statuts, rapport d'erreurs |
| `test_dependencies.py` | politique des dépendances ; **installation réelle** avec pip depuis un miroir local |
| `test_runners.py` | runner distant de bout en bout, durcissement du service runner, aperçu sécurisé, observabilité |
| `test_docs_consistency.py` | chaque variable d'environnement lue par le code est documentée ; aucun secret dans le dépôt |
| `forge_adapter/tests/` | **G. Intégration** : client HTTP, authentification, transmission des fichiers, résultats, erreurs, retry, délais, boucle de correction, coexistence avec FileStudio |

## Limites de ce que ces tests prouvent (à lire)

* **Le runner Docker n'est pas exécuté par cette suite** (pas de démon Docker dans l'environnement de développement). Les tests vérifient la *commande* `docker run` qu'il construit (chaque option de sécurité, aucun montage de l'hôte, aucune variable Mindus) et son comportement sans Docker (état « misconfigured », jamais de faux succès).
  Pour tester sur votre machine runner : construire les images (`images/`), puis `RUNNER_BACKEND=docker python -m unittest tests.test_security tests.test_languages` après avoir adapté `tests/helpers.py` (`RUNNER_BACKEND`), ou lancer le service runner et la suite `test_runners.py` contre lui.
* **Les tests de sécurité prouvent le comportement du runner `namespace` de développement**, pas l'imperméabilité du runner de production. Aucun test unitaire d'API ne prouve l'isolation d'un noyau partagé (voir `SECURITY.md`).
* pytest, Jest et Vitest ne sont pas installés dans l'environnement de développement : leurs analyseurs sont validés sur des **sorties au format documenté** (fixtures), pas sur une exécution réelle de ces frameworks. unittest et `node --test` sont validés sur de vraies exécutions.
* TypeScript est testé avec la version 6.0.3 ; l'image `images/node` épingle cette même version.
* Le déploiement sur Hugging Face Spaces n'a pas pu être exécuté depuis l'environnement de développement (pas d'accès réseau) : le `Dockerfile` n'a pas été construit ici.
