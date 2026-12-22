# Variables d'environnement

Trois ensembles, sans recouvrement : la **passerelle** (le Space), le **service runner** (la machine d'exécution) et **Mindus Forge** (Render).
Modèles prêts à copier : `.env.example` (passerelle), `deploy/runner/runner.env.example` (runner), `deploy/runner/forge.env.example` (Forge).
Le service démarre même si la configuration est incomplète : `GET /health/ready` répond alors 503 en listant les **codes** des problèmes (jamais une valeur secrète) et les routes `/api/v1/*` répondent 503 `service_misconfigured` tant qu'un problème **bloquant** subsiste.
Aucune valeur par défaut n'est une clé : sans clé configurée, personne ne peut appeler l'API.

**Secrets** (à mettre dans « Secrets », jamais dans « Variables », jamais dans Git) : `MINDUS_FORGE_API_TOKEN`, `API_KEYS`, `ADMIN_API_KEYS`, `RUNNER_API_TOKEN`, `CODE_EXECUTION_API_TOKEN`, `CODE_EXECUTION_ADMIN_TOKEN`.
Génération : `python -c "import secrets; print(secrets.token_urlsafe(32))"`. En production, toute clé de moins de 24 caractères bloque le service.

## 1. Passerelle (Hugging Face Space ou local)

### Mode
| Variable | Défaut | Description |
|---|---|---|
| `APP_ENV` | `development` | `development` ou `production`. En production : clés ≥ 24 caractères, runner `namespace` refusé, runner distant en https et de niveau production. |
| `PORT` | `7860` | Port d'écoute (7860 = `app_port` du Space). |
| `PUBLIC_URL` | vide | URL publique ; sert aux liens d'aperçu et à la spécification OpenAPI. |
| `LOG_LEVEL` | `INFO` | Niveau des journaux JSON. Les clés sont masquées automatiquement. |

### Authentification
| Variable | Défaut | Description |
|---|---|---|
| `MINDUS_FORGE_API_TOKEN` | vide | Clé dédiée à Mindus Forge (nom interne `forge`). Valeur à reporter dans `CODE_EXECUTION_API_TOKEN` côté Forge. |
| `API_KEYS` | vide | Clés supplémentaires séparées par des virgules ; `nom:clé` ou `clé`. Au moins une clé (celle-ci ou la précédente) est obligatoire. |
| `ADMIN_API_KEYS` | vide | Clés d'administration. Vide : `/api/v1/admin/*` répond 403. Une clé utilisateur n'ouvre jamais l'administration. |

### Runner
| Variable | Défaut | Description |
|---|---|---|
| `RUNNER_BACKEND` | `none` | `none` (aucune exécution), `remote` (service runner), `docker` (Docker local), `namespace` (développement uniquement). |
| `RUNNER_ENDPOINT` | vide | `remote` : adresse du service runner (https obligatoire en production). |
| `RUNNER_API_TOKEN` | vide | `remote` : clé du service runner. |
| `RUNNER_TIMEOUT_MARGIN` | `15` | Secondes d'attente supplémentaires de la réponse du runner. |
| `DOCKER_BIN` | `docker` | `docker` : binaire. |
| `DOCKER_RUNTIME` | vide | Runtime OCI : vide (runc), `runsc` (gVisor), `kata-runtime`. Doit être installé dans Docker, sinon le runner est « misconfigured ». |
| `DOCKER_PYTHON_IMAGE` | `mindus-ce-python:1` | Image d'exécution Python (voir `images/python`). |
| `DOCKER_NODE_IMAGE` | `mindus-ce-node:1` | Image Node/TypeScript (voir `images/node`). |
| `DOCKER_INSTALL_NETWORK` | vide | Réseau Docker interne dont la seule sortie est le miroir de dépendances. |
| `DOCKER_SECCOMP_PROFILE` | vide | Profil seccomp personnalisé ; vide = profil par défaut de Docker. |

### Limites par exécution (plafonds appliqués quoi que demande l'appelant)
| Variable | Défaut | Description |
|---|---|---|
| `EXECUTION_TIMEOUT` | `10` | Durée par défaut (s). Les tests ont par défaut `max(EXECUTION_TIMEOUT, 30)`. |
| `MAX_EXECUTION_TIMEOUT` | `60` | Durée maximale absolue (s). |
| `DEFAULT_MEMORY_MB` / `MAX_MEMORY_MB` | `256` / `512` | Mémoire par défaut / maximale. |
| `DEFAULT_CPU` / `MAX_CPU` | `0.5` / `1.0` | Cœurs par défaut / maximum (appliqué par Docker ; le runner `namespace` ne limite pas la fraction de CPU, seulement le temps CPU). |
| `MAX_PROCESSES` | `64` | Processus/threads maximum. |
| `MAX_FILE_SIZE_MB` | `2` | Taille maximale d'un fichier du projet et d'un fichier écrit par le programme. |
| `MAX_PROJECT_SIZE_MB` | `10` | Taille maximale du projet. |
| `MAX_FILES` | `300` | Nombre maximal de fichiers. |
| `MAX_OUTPUT_KB` | `256` | Sortie conservée par flux ; au-delà elle est tronquée, et au-delà de 16× l'exécution est arrêtée. |
| `MAX_DISK_MB` | `64` | Espace de travail `/work` de l'exécution (tmpfs). |

### Sessions, quotas, workflow
| Variable | Défaut | Description |
|---|---|---|
| `SESSION_TTL_SECONDS` | `1800` | Durée de vie d'une session inactive (minimum 30). |
| `MAX_CONCURRENT_SESSIONS` | `50` | Sessions simultanées au total. |
| `MAX_SESSIONS_PER_USER` | `5` | Sessions simultanées par utilisateur final. |
| `MAX_CONCURRENT_RUNS` | `2` | Exécutions simultanées ; les autres patientent `RUN_QUEUE_WAIT_SECONDS`, puis 503 `busy`. |
| `RUN_QUEUE_WAIT_SECONDS` | `20` | Attente d'une place d'exécution. |
| `RATE_LIMIT_PER_MINUTE` | `120` | Requêtes par minute et par (clé, utilisateur final). |
| `MAX_REPAIR_ATTEMPTS` | `5` | Corrections maximum par projet (tentatives = 1 + cette valeur). |
| `PROJECT_TIME_BUDGET_SECONDS` | `900` | Temps d'exécution cumulé maximum par projet (minimum 10). |
| `REQUIRED_CHECKS` | `analysis,execution` | Contrôles obligatoires pour `validated` ; ajouter `tests` pour exiger des tests réussis. |

### Réseau et dépendances
| Variable | Défaut | Description |
|---|---|---|
| `NETWORK_ACCESS_ENABLED` | `false` | Autorise l'**installation** de dépendances via le proxy. Ne donne jamais Internet au programme. `true` exige `DEPENDENCY_PROXY_URL`. |
| `DEPENDENCY_PROXY_URL` | vide | Miroir de paquets (PyPI « simple » + registre npm). |
| `DEPENDENCY_PIP_INDEX_URL` | vide | URL exacte de l'index pip (défaut : `DEPENDENCY_PROXY_URL/simple`). |
| `DEPENDENCY_NPM_REGISTRY_URL` | vide | URL exacte du registre npm (défaut : `DEPENDENCY_PROXY_URL`). |
| `DEPENDENCY_ALLOWLIST` | vide | Noms autorisés (jokers `*`). Vide : tout paquet du miroir. |
| `DEPENDENCY_DENYLIST` | vide | Noms interdits (jokers `*`). |
| `MAX_DEPENDENCIES` | `60` | Paquets directs maximum. |
| `INSTALL_TIMEOUT` | `180` | Durée maximale d'une installation (s). |

### Aperçu
| Variable | Défaut | Description |
|---|---|---|
| `PREVIEW_TTL_SECONDS` | `900` | Durée de vie d'un aperçu. |
| `PREVIEW_PUBLIC_URL` | vide | Domaine distinct recommandé pour servir les aperçus. |
| `PREVIEW_FRAME_ANCESTORS` | `'self'` | Valeur de la directive CSP `frame-ancestors` des aperçus. |

## 2. Service runner (machine dédiée)

Le runner lit aussi les `DOCKER_*` ci-dessus et `LOG_LEVEL`. Il applique **ses propres plafonds** : il ne fait pas confiance aux limites envoyées par la passerelle.

| Variable | Défaut | Description |
|---|---|---|
| `RUNNER_API_TOKEN` | — | **Obligatoire.** Sans elle, le service refuse toute demande. |
| `RUNNER_SERVICE_BACKEND` | `docker` | `docker` ; `namespace` n'est accepté qu'avec `RUNNER_ALLOW_DEV_BACKEND=1`. |
| `RUNNER_ALLOW_DEV_BACKEND` | `0` | `1` autorise le backend de développement (jamais en production). |
| `RUNNER_SERVICE_AUTOSTART` | `1` | `0` : ne pas créer l'application WSGI à l'import (utile aux tests). Laisser à `1` avec gunicorn. |
| `RUNNER_MAX_TIMEOUT` | `300` | Durée maximale (s). |
| `RUNNER_MAX_MEMORY_MB` | `1024` | Mémoire maximale. |
| `RUNNER_MAX_PROCESSES` | `256` | Processus maximum. |
| `RUNNER_MAX_OUTPUT_KB` | `1024` | Sortie maximale conservée. |
| `RUNNER_MAX_TAR_MB` | `25` | Taille maximale de l'archive du projet. |
| `RUNNER_MAX_DISK_MB` | `512` | Espace de travail maximal. |
| `RUNNER_MAX_CPUS` | `2` | Cœurs maximum. |
| `RUNNER_MAX_CONCURRENT` | `4` | Exécutions simultanées (au-delà : 429). |
| `NAMESPACE_RUNNER_ALLOW_HOST_NETWORK_FOR_INSTALL` | `0` | **Tests locaux uniquement** : laisse l'installation de dépendances utiliser le réseau de l'hôte avec le runner `namespace` (la suite de tests l'utilise avec un miroir local). |

## 3. Mindus Forge (Render)

| Variable | Défaut | Description |
|---|---|---|
| `CODE_EXECUTION_URL` | — | **Obligatoire.** Adresse du service (https). |
| `CODE_EXECUTION_API_TOKEN` | — | **Obligatoire.** = `MINDUS_FORGE_API_TOKEN` de la passerelle. |
| `CODE_EXECUTION_ADMIN_TOKEN` | vide | Facultatif : clé d'administration pour le diagnostic profond. |
| `CODE_EXECUTION_CONNECT_TIMEOUT` | `8` | Délai de connexion (s). |
| `CODE_EXECUTION_READ_TIMEOUT` | `240` | Délai de lecture (s) ; une validation complète peut durer. |
| `CODE_EXECUTION_RETRIES` | `1` | Reprises : erreur de connexion avant envoi, 429 `rate_limited`, 503 `busy`. Jamais après un délai de lecture (évite les exécutions en double). |
| `CODE_EXECUTION_RATE_PER_MIN` | `30` | Appels par minute et par utilisateur Mindus. |
| `CODE_EXECUTION_MAX_FIXES` | `3` | Corrections IA maximum par projet dans `validate_with_repair`. |
| `CODE_EXECUTION_BUDGET_S` | `300` | Temps maximum de la boucle de validation (s). |
| `CODE_EXECUTION_ALLOW_HTTP` | — | `1` autorise `http://` vers localhost uniquement (développement/tests). |
