# Rapport de tests

Généré par `scripts/run_all_tests.py` le 2026-12-22 03:00 UTC — Python 3.12.3 sur Linux 6.18.44-fc-v4990.
Ce rapport est produit par une exécution réelle ; les tests IGNORÉS ne sont pas comptés comme réussis.

| Suite | Module | Tests | Réussis | Échoués | Ignorés | Durée (s) |
|---|---|---:|---:|---:|---:|---:|
| API | `tests.test_api` | 19 | 19 | 0 | 0 | 0.7 |
| Langages (Python/JS/TS) | `tests.test_languages` | 21 | 21 | 0 | 0 | 11.6 |
| Tests (frameworks, rapports) | `tests.test_testing` | 17 | 17 | 0 | 0 | 3.4 |
| Sécurité | `tests.test_security` | 32 | 32 | 0 | 0 | 3.0 |
| Workflow de validation | `tests.test_workflow` | 15 | 15 | 0 | 0 | 2.0 |
| Dépendances | `tests.test_dependencies` | 14 | 14 | 0 | 0 | 4.7 |
| Runners, aperçu, observabilité | `tests.test_runners` | 24 | 24 | 0 | 0 | 6.4 |
| Documentation ↔ code | `tests.test_docs_consistency` | 5 | 5 | 0 | 0 | 0.1 |
| Docker réel (désactivé par défaut) | `tests.test_docker_live` | 5 | 0 | 0 | 5 | 0.1 |
| Adaptateur Forge (intégration) | `forge_adapter.tests.test_code_execution_tools` | 31 | 31 | 0 | 0 | 11.9 |

**Total : 183 tests — 178 réussis, 0 échoués, 5 ignorés.**

## Tests ignorés et pourquoi

* Docker réel (désactivé par défaut) : MCE_TEST_DOCKER=1 et un démon Docker sont requis

## Ce que ce rapport ne prouve PAS

* Le **runner Docker** n'est pas exécuté par cette suite (aucun démon Docker dans l'environnement de développement) : sa commande est vérifiée, pas son exécution. `tests/test_docker_live.py` (ignoré ici) le prouve sur votre machine runner.
* Les tests de sécurité d'exécution portent sur le runner `namespace` de **développement** ; ils ne prouvent pas l'imperméabilité d'un noyau partagé (voir `SECURITY.md`).
* pytest, Jest et Vitest ne sont pas installés ici : leurs analyseurs sont testés sur des sorties au format documenté, pas sur ces frameworks en marche.
* Les `Dockerfile` (passerelle et images d'exécution), gunicorn et un vrai Space Hugging Face n'ont pas été construits/exécutés ici.
