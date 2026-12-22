# Mindus Code Execution v1 — documentation française

Plugin indépendant de l'écosystème **Mindus Forge** : il permet à l'IA de Forge d'**exécuter, tester et valider** le code qu'elle écrit *avant* de le présenter à l'utilisateur.

```
1 Forge génère le code → 2 l'envoie au service → 3 analyse statique → 4 dépendances autorisées → 5 exécution isolée → 6 tests
→ 7 rapport précis → 8 l'IA corrige d'après le rapport → 9 nouvel envoi → 10 nouveaux tests (nombre de tentatives et temps bornés) → 11 verdict final
```

Forge **ne présente jamais** un projet comme validé si les contrôles obligatoires n'ont pas réussi sur la version courante du code.

## 1. Architecture

```
Mindus Forge (Render) ──HTTPS + clé──▶ API Gateway (Space Hugging Face) ──HTTPS + clé──▶ Runner (machine dédiée) ──▶ conteneur NEUF par exécution
                                        valide · authentifie · quotas · sessions          plafonds propres, Docker (+ gVisor)   sans réseau · lecture seule · non-root
                                        n'exécute JAMAIS de code utilisateur                                                    pids / mémoire / CPU / disque limités
```

| Composant demandé | Réalisation |
|---|---|
| **A. API Gateway** : réception, authentification, validation, sessions, permissions, quotas, transmission, retour | `mindus_code_execution/gateway/app.py`, `auth.py`, `schemas.py` |
| **B. Execution Manager** : sessions temporaires, choix du langage, dépendances, lancement, délais, arrêt, nettoyage | `engine.py`, `sessions.py`, `dependencies.py` |
| **C. Language Runtimes** : Python, JavaScript, TypeScript, Node.js, HTML, CSS (+ PHP/Java/… plus tard) | `languages.py` + images `images/python`, `images/node` |
| **D. Testing Engine** : syntaxe, compilation, analyse statique, imports, dépendances, tests unitaires/intégration, rapports | `analysis.py`, `analysis_worker.py`, `testing_engine.py`, `error_extract.py` |
| **E. Security Manager** : isolation, ressources, réseau, permissions, abus, nettoyage | `security.py`, `runners/` (+ `runner_service/`) |
| **F. Results Manager** : journaux, résultats, codes de sortie, durées, rapports JSON, sessions, statuts | `results.py`, `metrics.py`, `logging_setup.py` |

Chaque composant est un module indépendant. Les runners sont des **adaptateurs** (`docker`, `remote`, `namespace`) derrière une interface unique (`runners/base.py`).

## 2. Démarrage rapide (développement)

```bash
pip install -r requirements.txt
APP_ENV=development RUNNER_BACKEND=namespace MINDUS_FORGE_API_TOKEN=cle-de-dev-0123456789abcdef python app.py     # Linux + root ; jamais en production
curl -s localhost:7860/health/ready
curl -s localhost:7860/api/v1/validate -H "Authorization: Bearer cle-de-dev-0123456789abcdef" -H "Content-Type: application/json" -d @projet.json
```

`projet.json` : `{"files":[{"path":"main.py","content":"print(6*7)"}]}`. Swagger : `http://localhost:7860/docs`.

## 3. Les outils pour Mindus Forge

| Outil | Route | Rôle |
|---|---|---|
| `code_analyze` | `POST /api/v1/analyze` | Erreurs de syntaxe (Python ; JavaScript par `node --check` ; TypeScript par `tsc`), imports et dépendances manquants, fonctions/fichiers locaux inexistants, références HTML/CSS cassées, structure |
| `code_execute` | `POST /api/v1/execute` | Exécution isolée : `status`, `stdout`, `stderr`, `exit_code`, `execution_time`, `session_id`, erreurs localisées |
| `code_install_dependencies` | `POST /api/v1/dependencies/install` | `requirements.txt`, `pyproject.toml`, `package.json`, `package-lock.json` : **vérifiés avant** ; installation depuis le proxy autorisé, sans scripts |
| `code_run_tests` | `POST /api/v1/tests/run` | pytest, unittest, Jest, Vitest, node:test, commande personnalisée : exécutés/réussis/échoués/ignorés, échecs localisés, durée |
| `code_fix_errors` | `POST /api/v1/errors/analyze`, `PUT /api/v1/sessions/{id}/files` | Rapport structuré pour l'IA (fichier, ligne, extrait, piste) ; accepte les fichiers corrigés et relance. **Ne corrige rien lui-même** |
| `code_preview` | `POST /api/v1/preview` | Aperçu **statique** sécurisé (HTML/CSS/JS), CSP stricte, expiration |
| `code_get_report` | `GET /api/v1/sessions/{id}/report` | Rapport complet : validation, contrôles, journaux, tests, durées, sécurité, historique des tentatives |
| `code_cleanup` | `POST /api/v1/cleanup`, `DELETE /api/v1/sessions/{id}` | Supprime sessions, fichiers, dépendances, aperçus |
| `code_validate` *(en plus)* | `POST /api/v1/validate` | Une tentative complète en un appel : analyse → exécution → tests → verdict + rapport d'erreurs |

Schémas stricts : `GET /openapi.json`. Exemples **réels** de requêtes et réponses : [API.md](API.md).

## 4. Validation et statuts

Statuts : `analysis_passed`, `execution_passed`, `tests_passed`, `partial_success`, `failed`, `blocked_by_security`, `infrastructure_unavailable`.

* **`validated: true`** seulement si tous les contrôles de `required_checks` (par défaut `REQUIRED_CHECKS=analysis,execution`) ont réussi **pour la version courante** du code. « Ça compile » ne suffit pas ; les résultats d'une ancienne version ne comptent pas.
* **Aucun test trouvé** → `partial_success` (jamais `tests_passed`). **Sortie de test illisible** → non concluant. **Runner indisponible** → `infrastructure_unavailable` : le code n'a pas été vérifié.
* HTML/CSS : analysés, jamais « exécutés » (`execution` est *non applicable* et ne peut pas, seul, valider un projet).
* **Boucle de correction** : chaque nouvel instantané différent = une tentative (`MAX_REPAIR_ATTEMPTS`) ; temps cumulé plafonné (`PROJECT_TIME_BUDGET_SECONDS`) ; historique et **comparaison** entre tentatives (erreurs corrigées, nouvelles erreurs, évolution des tests) dans le rapport ; dépassement → 429 `budget_exceeded` avec rapport final consultable.

## 5. Sécurité en bref

Le code est supposé hostile. La passerelle n'en exécute jamais. Dans le runner : conteneur neuf, **sans réseau**, racine en lecture seule, **aucun montage de l'hôte** (projet envoyé par tar dans un tmpfs), non-root, toutes capacités retirées, `no-new-privileges`, limites de mémoire/CPU/processus/fichiers/disque, délai maximal, sortie bornée, environnement construit **à partir de rien** (aucun secret hérité), jamais d'accès au socket Docker, destruction après usage.
Installation de dépendances : uniquement via un **miroir que vous contrôlez**, sur un réseau interne dédié, binaires seulement, scripts d'installation désactivés, `package.json` fabriqué par le serveur.
Détails, menaces, tests qui les démontrent, **limites** et liste de contrôle de production : [SECURITY.md](SECURITY.md).

**Hugging Face Spaces** : un Space tourne en utilisateur 1000 sans accès au démon Docker. Il héberge donc **uniquement la passerelle** ; l'exécution se fait sur un runner externe (`RUNNER_BACKEND=remote`). Sans runner sûr, le service le dit (`503 infrastructure_unavailable`, `/health/ready`) et n'exécute rien. En production, le backend `namespace` est refusé.

## 6. Déploiement et intégration

1. Runner + passerelle : [DEPLOY_HUGGINGFACE.md](DEPLOY_HUGGINGFACE.md).
2. Variables d'environnement : [ENVIRONMENT.md](ENVIRONMENT.md) (`.env.example`, `deploy/runner/*.env.example`).
3. Brancher Forge (adaptateur + 2 patchs, FileStudio intact) : [INTEGRATION_MINDUS.md](INTEGRATION_MINDUS.md).
4. Problèmes : [TROUBLESHOOTING.md](TROUBLESHOOTING.md). Tests : [TESTING.md](TESTING.md), résultats : [TEST_REPORT.md](TEST_REPORT.md).

## 7. Observabilité

Journaux JSON (une ligne par événement) avec `request_id` et `session_id`, clés masquées automatiquement ; événements de sécurité (`path_rejected`, `dependency_blocked`, `suspicious_content`, `auth_failure`) ;
`GET /api/v1/admin/health` : API, authentification, runner (état réel), langages disponibles, version, configuration chargée (sans secret), capacité, durée moyenne d'exécution, nombre d'exécutions/échecs/erreurs de runner, compteurs de sécurité.

## 8. Ajouter un langage

1. `languages.py` : une entrée `Lang(...)` (runtime, extensions, points d'entrée, frameworks) et les plans `exec_plan` / `check_plan` / `test_plan`.
2. Une image dédiée dans `images/<langage>/Dockerfile` (un runtime par image : on n'installe pas tous les runtimes dans un seul conteneur) et son nom dans la configuration du runner.
3. Si besoin, un analyseur dans `testing_engine.py` et un extracteur d'erreurs dans `error_extract.py`, puis les tests dans `tests/`.

Langages **opérationnels** dans cette version : Python 3.12, JavaScript (Node 22, alias `node`), TypeScript (tsc, exécution Node). HTML et CSS : analyse et aperçu. PHP, Java, Go, Ruby, C/C++ : prévus, **non implémentés**.

## 9. Limites connues (résumé)

Runner Docker non exécuté dans l'environnement de développement (commande vérifiée, `tests/test_docker_live.py` à passer sur votre machine) · conteneur runc = noyau partagé (gVisor/microVM recommandé) · pas d'adaptateur Firecracker/fournisseur externe fourni (contrat `/runner/v1/*` prêt) ·
état en mémoire (un worker) · un serveur qui tourne indéfiniment ne se valide pas par `code_execute` (utiliser des tests) · aperçu limité au statique · analyse JS/HTML lexicale · les tests écrits par la même IA ne prouvent pas la justesse. Liste complète : [SECURITY.md §6](SECURITY.md).

## 10. Arborescence

```
code-execution/
├── mindus_code_execution/   # passerelle, moteur, langages, analyse, tests, sécurité, runners
├── runner_service/          # service runner indépendant (machine dédiée)
├── images/                  # Dockerfile Python et Node/TypeScript du runner
├── deploy/runner/           # installation, systemd, TLS, réseau interne, modèles .env
├── forge_adapter/           # module Forge + 2 patchs + tests d'intégration
├── tests/  scripts/         # suites de tests, générateur d'exemples, lanceur global
├── Dockerfile  app.py  wsgi.py  requirements*.txt  .env.example
└── README.md LISEZMOI.md API.md SECURITY.md DEPLOY_HUGGINGFACE.md INTEGRATION_MINDUS.md ENVIRONMENT.md TESTING.md TROUBLESHOOTING.md TEST_REPORT.md
```
