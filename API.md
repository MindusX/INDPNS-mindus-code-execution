# API Mindus Code Execution — v1

Toutes les réponses JSON ci-dessous sont de **vraies réponses** produites par ce service (générées par `scripts/gen_api_examples.py` avec le runner
de développement) ; les longues valeurs sont abrégées par « … » et les identifiants sont ceux d'un essai.

Documentation interactive : `GET /docs` (Swagger UI) — spécification : `GET /openapi.json` (générée à partir des mêmes schémas que la validation).

## Conventions

**Authentification.** `Authorization: Bearer <clé>` (ou `X-API-Key: <clé>`). Les routes `/health*`, `/openapi.json` et `/docs` sont publiques ;
tout `/api/v1/*` exige une clé ; `/api/v1/admin/*` exige une clé de `ADMIN_API_KEYS` (une clé utilisateur y est refusée).

**Utilisateur final.** `X-End-User: <id>` (1–64 caractères `A-Za-z0-9._:@-`, défaut `default`). Les sessions appartiennent à *(clé, utilisateur final)* :
un autre utilisateur reçoit **404** (jamais 403) pour une session qui n'est pas la sienne. Mindus Forge envoie `mindus-<id>`.

**Identifiant de requête.** `X-Request-Id` (8–64 caractères) est repris s'il est valide, sinon généré ; il est renvoyé dans l'en-tête et dans le corps, et figure dans tous les journaux.

**Enveloppe.** Succès : `{"ok": true, "request_id": "...", "result": {...}}`. Erreur : `{"ok": false, "request_id": "...", "error": {"code": "...", "message": "...", "details": [...]}}`.
Un code de statut HTTP 200 signifie que *le service a répondu*, pas que le code testé est correct : le verdict est dans `result.status`.

**Corps JSON strict.** Tout champ inconnu est refusé (400) ; chaque erreur est localisée (`details[].path`).

### Fichiers

`files` : liste de `{"path": "src/main.py", "content": "...", "encoding": "utf-8" | "base64"}`. Chemins relatifs POSIX uniquement : `..`, chemins absolus, `\\`, lecteurs Windows,
noms invalides sont refusés (**422 `blocked_by_security`** + événement de sécurité). Limites : `MAX_FILES`, `MAX_FILE_SIZE_MB`, `MAX_PROJECT_SIZE_MB` (413 au-delà).
Envoyer `files` avec un `session_id` **remplace** l'instantané du projet (nouvelle tentative si le contenu diffère) ; pour une modification partielle, utiliser `PUT /sessions/{id}/files`.

### Statuts

| Statut | Signification |
|---|---|
| `analysis_passed` | l'analyse n'a trouvé aucune erreur ET toutes ses vérifications ont pu s'exécuter |
| `execution_passed` | le programme s'est terminé avec le code 0, sans dépassement de délai ni de ressources |
| `tests_passed` | au moins un test exécuté, aucun échec ni erreur, sortie du framework lue |
| `partial_success` | résultat non concluant : vérification sautée, aucun test trouvé, sortie illisible, ou une partie des contrôles seulement |
| `failed` | erreur de syntaxe/d'exécution/de test, délai ou limite de ressource dépassés |
| `blocked_by_security` | refusé par la politique (chemin interdit, dépendance dangereuse, variable d'environnement interdite) : rien n'a été exécuté |
| `infrastructure_unavailable` | aucun backend d'exécution sécurisé disponible : le code **n'a pas été vérifié** |

**Validation.** `validation.validated` n'est vrai que si **tous** les contrôles de `required_checks` (défaut : `REQUIRED_CHECKS`, par défaut `analysis,execution`) ont réussi **pour la version courante du code**.
Un contrôle « non applicable » (HTML : rien à exécuter ; bibliothèque sans point d'entrée mais avec tests) ne bloque pas, mais ne peut jamais produire à lui seul un statut « validé ».
`validation.status` = le meilleur statut réellement prouvé (`tests_passed` > `execution_passed` > `analysis_passed`) quand tout est validé, sinon `partial_success`, `failed`, `blocked_by_security` ou `infrastructure_unavailable`.

### `failure_kind`

`timeout`, `memory_exceeded`, `output_limit_exceeded`, `process_limit`, `disk_limit`, `killed`, `syntax_error`, `dependency_error`, `type_error`, `runtime_error`,
`test_failures`, `no_tests_found`, `report_unreadable`, `test_runner_unavailable`, `install_failed`.

### Codes d'erreur HTTP

| HTTP | `error.code` | Cas |
|---|---|---|
| 400 | `invalid_request`, `entrypoint_not_found` | corps invalide, champ inconnu, point d'entrée introuvable |
| 401 | `unauthorized` | clé absente ou invalide |
| 403 | `forbidden` | routes d'administration désactivées (`ADMIN_API_KEYS` vide) |
| 404 | `not_found` | session inconnue, expirée, ou appartenant à un autre utilisateur ; route inconnue |
| 405 | `method_not_allowed` | |
| 409 | `conflict` | une opération est déjà en cours sur cette session |
| 413 | `payload_too_large` | projet/fichier/requête trop gros |
| 422 | `blocked_by_security`, `unsupported_operation` | politique de sécurité ; ex. exécuter du HTML, framework inconnu |
| 429 | `rate_limited`, `quota_exceeded`, `budget_exceeded` | cadence, sessions, tentatives de correction ou temps cumulé épuisés |
| 500 | `internal_error` | erreur inattendue (message générique, détail dans les journaux seulement) |
| 503 | `infrastructure_unavailable`, `busy`, `service_misconfigured` | pas de runner sûr ; exécutions saturées (`Retry-After`) ; configuration bloquante |

## Santé

### `GET /health` — liveness (public)
Réponse (HTTP 200) :
```json
{
  "status": "ok",
  "service": "mindus-code-execution",
  "version": "1.0.0"
}
```

### `GET /health/ready` — readiness (public)
200 uniquement si la configuration est valide **et** que le runner est réellement utilisable ; sinon **503** avec l'état exact
(`available` | `unavailable` | `misconfigured` | `starting`), le niveau d'isolation et les problèmes de configuration (codes seulement, aucun secret).
Réponse (HTTP 200) :
```json
{
  "ok": true,
  "ready": true,
  "service": "ok",
  "runner": {
    "state": "available",
    "detail": "isolation par espaces de noms (développement uniquement, NON adaptée à du code hostile)",
    "isolation": "namespace-dev",
    "production_grade": false
  },
  "problems": []
}
```

### `GET /api/v1/capabilities`
Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "service": "mindus-code-execution",
    "version": "1.0.0",
    "api_version": "v1",
    "tools": [
      "code_analyze",
      "code_execute",
      "code_install_dependencies",
      "…"
    ],
    "languages": [
      {
        "name": "python",
        "runtime": "python",
        "runtime_version": "3.12",
        "static": false,
        "dependency_ecosystem": "python",
        "test_frameworks": [
          "pytest",
          "unittest",
          "custom"
        ],
        "available": true,
        "notes": ""
      },
      {
        "name": "javascript",
        "runtime": "node",
        "runtime_version": "22",
        "static": false,
        "dependency_ecosystem": "node",
        "test_frameworks": [
          "jest",
          "vitest",
          "node-test",
          "…"
        ],
        "available": true,
        "notes": "inclut Node.js"
      },
      {
        "name": "typescript",
        "runtime": "node",
        "runtime_version": "22",
        "static": false,
        "dependency_ecosystem": "node",
        "test_frameworks": [
          "vitest",
          "jest",
          "node-test",
          "…"
        ],
        "available": true,
        "notes": "compilation tsc puis exécution Node"
      },
      "…"
    ],
    "planned_languages": [
      "php",
      "java",
      "go",
      "…"
    ],
    "statuses": [
      "analysis_passed",
      "execution_passed",
      "tests_passed",
      "…"
    ],
    "runner": {
      "state": "available",
      "detail": "isolation par espaces de noms (développement uniquement, NON adaptée à du code hostile)",
      "isolation": "namespace-dev",
      "production_grade": false
    },
    "required_checks_default": [
      "analysis",
      "execution"
    ]
  }
}
```

## Outils

### `POST /api/v1/analyze` — outil `code_analyze`
Corps : `files` ou `session_id`, `language`, `entrypoint`, `required_checks`. Analyse **sans exécuter le code utilisateur** : syntaxe (Python par compilation dans un sous-processus borné ;
JavaScript par `node --check` et TypeScript par `tsc` **dans le runner**), imports introuvables, dépendances non déclarées, noms/fonctions locaux inexistants,
références HTML/CSS cassées, JSON invalide, structure du projet. Si une vérification réelle ne peut pas tourner (runner indisponible), elle est listée dans `summary.skipped_checks` et le statut est `partial_success`.
Requête :
```json
{
  "files": [
    {
      "path": "main.py",
      "content": "import requests\nimport util\nprint(util.compute(2))\n",
      "encoding": "utf-8"
    },
    {
      "path": "util.py",
      "content": "def compute(x):\n    return x * undefined_factor\n",
      "encoding": "utf-8"
    }
  ],
  "entrypoint": "main.py"
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "status": "failed",
    "session_id": "ses_0ca63c9af237b45cd147",
    "attempt": 1,
    "language": "python",
    "files_analyzed": 2,
    "summary": {
      "errors": 1,
      "warnings": 1,
      "info": 0,
      "skipped_checks": []
    },
    "findings": [
      {
        "severity": "error",
        "category": "dependency",
        "check": "python.dependency_missing",
        "message": "« requests » est importé mais n'est déclaré dans aucun fichier de dépendances.",
        "file": "main.py",
        "line": 1,
        "column": 0,
        "source": "static",
        "hint": "Créez requirements.txt et ajoutez « requests » (ou retirez l'import).",
        "key": "python.dependency_missing:main.py:1:« requests » est importé mais n'est déclaré dans aucun fichi"
      },
      {
        "severity": "warning",
        "category": "static",
        "check": "python.undefined_name",
        "message": "Nom jamais défini : « undefined_factor ».",
        "file": "util.py",
        "line": 2,
        "column": 15,
        "source": "static",
        "hint": "Importez-le ou définissez-le (NameError probable à l'exécution).",
        "key": "python.undefined_name:util.py:2:Nom jamais défini : « undefined_factor »."
      }
    ],
    "findings_truncated": false,
    "duration_s": 0.024
  }
}
```

### `POST /api/v1/execute` — outil `code_execute`
Corps : `files`|`session_id`, `language`, `entrypoint`, `args[]`, `stdin`, `env{}` (liste restreinte, jamais de secret Mindus), `timeout`, `resources{memory_mb,cpus,max_processes}`,
`dependencies[]` (paquets supplémentaires, soumis à la même politique), `install_dependencies` (défaut `true`). Tout est plafonné par les limites du serveur.
Requête :
```json
{
  "files": [
    {
      "path": "main.py",
      "content": "import sys\nprint('bonjour', sys.argv[1:])",
      "encoding": "utf-8"
    }
  ],
  "args": [
    "forge"
  ],
  "timeout": 5
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "status": "execution_passed",
    "session_id": "ses_9042b1e583ffddf7ff9f",
    "attempt": 1,
    "language": "python",
    "entrypoint": "main.py",
    "exit_code": 0,
    "stdout": "bonjour ['forge']\n",
    "stderr": "",
    "stdout_truncated": false,
    "stderr_truncated": false,
    "execution_time": 0.065,
    "timed_out": false,
    "failure_kind": null,
    "errors": [],
    "install": null,
    "limits": {
      "timeout_s": 5,
      "memory_mb": 256,
      "cpus": 0.5,
      "max_processes": 64
    },
    "network": "disabled",
    "isolation": "namespace-dev"
  }
}
```

Exécution en échec — `errors[]` localise l'erreur (fichier, ligne) et propose une piste :
Requête :
```json
{
  "files": [
    {
      "path": "main.py",
      "content": "d = {}\nprint(d['k'])\n",
      "encoding": "utf-8"
    }
  ]
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "status": "failed",
    "session_id": "ses_72f9b95d73f429aa15fd",
    "attempt": 1,
    "language": "python",
    "entrypoint": "main.py",
    "exit_code": 1,
    "stdout": "",
    "stderr": "Traceback (most recent call last):\n  File \"/work/main.py\", line 2, in <module>\n    print(d['k'])\n          ~^^^^^\nKeyError: 'k'\n",
    "stdout_truncated": false,
    "stderr_truncated": false,
    "execution_time": 0.065,
    "timed_out": false,
    "failure_kind": "runtime_error",
    "errors": [
      {
        "severity": "error",
        "category": "runtime",
        "check": "python.KeyError",
        "message": "KeyError: 'k'",
        "file": "main.py",
        "line": 2,
        "column": 0,
        "source": "runtime",
        "hint": "Clé absente du dictionnaire : vérifiez la clé ou utilisez .get().",
        "key": "python.KeyError:main.py:2:KeyError: 'k'"
      }
    ],
    "install": null,
    "limits": {
      "timeout_s": 5,
      "memory_mb": 256,
      "cpus": 0.5,
      "max_processes": 64
    },
    "network": "disabled",
    "isolation": "namespace-dev"
  }
}
```

### `POST /api/v1/dependencies/install` — outil `code_install_dependencies`
Sources : `requirements*.txt`, `pyproject.toml` (PEP 621, groupes test/dev, Poetry simple), `package.json`, `package-lock.json`. **Vérifiés avant toute installation** : seules des spécifications « nom + version » sont acceptées ;
URL, VCS, chemins, `--index-url`, `-r`, `-e`, alias npm sont refusés. Installation : binaires seulement (`pip --only-binary`), `npm --ignore-scripts`, depuis le proxy `DEPENDENCY_PROXY_URL` uniquement.
`status` ∈ `installed` | `cached` | `skipped` | `failed`.

Installation désactivée par la politique du serveur (cas par défaut, `NETWORK_ACCESS_ENABLED=false`) :
Requête :
```json
{
  "files": [
    {
      "path": "requirements.txt",
      "content": "requests==2.32.3\n",
      "encoding": "utf-8"
    },
    {
      "path": "main.py",
      "content": "x=1",
      "encoding": "utf-8"
    }
  ]
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "status": "skipped",
    "reason": "network_disabled",
    "installed": false,
    "ecosystem": "python",
    "packages": [
      "requests==2.32.3"
    ],
    "message": "Installation désactivée par la politique du serveur (NETWORK_ACCESS_ENABLED=false) : aucun accès réseau n'est accordé.",
    "session_id": "ses_af51fd703cdb171b4c1a",
    "attempt": 1,
    "plan": {
      "ecosystem": "python",
      "files": [
        "requirements.txt"
      ],
      "packages": 1,
      "declared": [
        "requests"
      ],
      "uses_lockfile": false,
      "issues": []
    },
    "outcome": "not_installed"
  }
}
```

Dépendance dangereuse — **rien n'est installé ni exécuté** :
Requête :
```json
{
  "files": [
    {
      "path": "requirements.txt",
      "content": "git+https://evil.example/x.git\n",
      "encoding": "utf-8"
    },
    {
      "path": "main.py",
      "content": "x=1",
      "encoding": "utf-8"
    }
  ]
}
```

Réponse (HTTP 422) :
```json
{
  "ok": false,
  "request_id": "3f9c1a7e5b2d4c60",
  "error": {
    "code": "blocked_by_security",
    "message": "Dépendances refusées par la politique de sécurité : aucun paquet n'a été installé.",
    "details": [
      {
        "severity": "error",
        "code": "direct_reference_forbidden",
        "message": "Référence directe interdite (URL, VCS ou chemin) : « git+https://evil.example/x.git ». Utilisez « nom==version ».",
        "file": "requirements.txt"
      }
    ]
  }
}
```

### `POST /api/v1/tests/run` — outil `code_run_tests`
Corps : `files`|`session_id`, `language`, `framework` (`auto`, `pytest`, `unittest`, `jest`, `vitest`, `node-test`, `custom`), `test_paths[]`, `command[]` (custom : exécutable `python`, `python3` ou `node` seulement), `timeout`, `resources`, `allow_no_tests`.
« Aucun test » donne `partial_success` / `no_tests_found`, jamais `tests_passed`.
Requête :
```json
{
  "framework": "unittest",
  "files": [
    {
      "path": "calc.py",
      "content": "def add(a, b):\n    return a + b\n",
      "encoding": "utf-8"
    },
    {
      "path": "tests/test_calc.py",
      "content": "import unittest\nfrom calc import add\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(add(1, 2), 3)\n    def test_bad(self): self.assertEqual(add(1, 2), 4)\n",
      "encoding": "utf-8"
    }
  ]
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "status": "failed",
    "session_id": "ses_ef69382a3c7e55db4c70",
    "attempt": 1,
    "language": "python",
    "framework": "unittest",
    "tests": {
      "framework": "unittest",
      "executed": 2,
      "passed": 1,
      "failed": 1,
      "skipped": 0,
      "errors": 0,
      "total": 2,
      "duration_s": 0.0,
      "report_parsed": true,
      "note": ""
    },
    "failures": [
      {
        "name": "tests.test_calc.T.test_bad",
        "message": "AssertionError: 3 != 4",
        "file": "tests/test_calc.py",
        "line": 5,
        "kind": "fail"
      }
    ],
    "exit_code": 1,
    "failure_kind": "test_failures",
    "duration_s": 0.166,
    "execution_time": 0.166,
    "stderr": "test_bad (tests.test_calc.T.test_bad) ... FAIL\ntest_ok (tests.test_calc.T.test_ok) ... ok\n\n==================================================================…",
    "errors": [
      {
        "severity": "error",
        "category": "runtime",
        "check": "python.AssertionError",
        "message": "AssertionError: 3 != 4",
        "file": "tests/test_calc.py",
        "line": 5,
        "column": 0,
        "source": "runtime",
        "key": "python.AssertionError:tests/test_calc.py:5:AssertionError: 3 != 4"
      }
    ],
    "install": null,
    "note": null,
    "isolation": "namespace-dev"
  }
}
```

### `POST /api/v1/validate` — une tentative complète
Analyse → exécution → tests (si présents) → verdict. Si `validation.validated` est faux, `errors_report` contient déjà le rapport d'erreurs prêt pour le modèle IA. Les erreurs de syntaxe empêchent l'exécution (listées dans `skipped`).
Contrairement aux outils unitaires, une panne du runner ne produit pas un HTTP 503 ici : elle apparaît dans `validation.details` (`unavailable`) avec l'analyse statique déjà obtenue.
Requête :
```json
{
  "files": [
    {
      "path": "util.py",
      "content": "def compute(x):\n    return x * undefined_factor\n",
      "encoding": "utf-8"
    },
    {
      "path": "main.py",
      "content": "import util\nprint(util.compute(2))\n",
      "encoding": "utf-8"
    }
  ]
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "session_id": "ses_b0ec40bed95d27796c2c",
    "attempt": 1,
    "language": "python",
    "execution": {
      "status": "failed",
      "exit_code": 1,
      "execution_time": 0.065,
      "failure_kind": "runtime_error",
      "stdout": "",
      "stderr": "Traceback (most recent call last):\n  File \"/work/main.py\", line 2, in <module>\n    print(util.compute(2))\n          ^^^^^^^^^^^^^^^\n  File \"/work/util.py\", l…",
      "errors": [
        {
          "severity": "error",
          "category": "runtime",
          "check": "python.NameError",
          "message": "NameError: name 'undefined_factor' is not defined",
          "file": "util.py",
          "line": 2,
          "column": 0,
          "source": "runtime",
          "hint": "Définissez ou importez le nom utilisé avant son appel.",
          "key": "python.NameError:util.py:2:NameError: name 'undefined_factor' is not defined"
        }
      ],
      "install": null
    },
    "validation": {
      "validated": false,
      "status": "partial_success",
      "required_checks": [
        "analysis",
        "execution"
      ],
      "details": {
        "analysis": "passed",
        "execution": "failed"
      },
      "not_applicable": [],
      "reasons": [
        "« execution » a échoué."
      ]
    },
    "comparison": null,
    "skipped": [],
    "errors_report": {
      "issue_count": 1,
      "categories": {
        "runtime": 1
      },
      "files": [
        {
          "file": "util.py",
          "lines": [
            2
          ],
          "issues": 1
        }
      ],
      "findings": [
        {
          "severity": "error",
          "category": "runtime",
          "check": "python.NameError",
          "message": "NameError: name 'undefined_factor' is not defined",
          "file": "util.py",
          "line": 2,
          "column": 0,
          "source": "runtime",
          "hint": "Définissez ou importez le nom utilisé avant son appel.",
          "key": "python.NameError:util.py:2:NameError: name 'undefined_factor' is not defined",
          "snippet": {
            "start_line": 1,
            "lines": [
              {
                "n": 1,
                "text": "def compute(x):",
                "error": false
              },
              {
                "n": 2,
                "text": "    return x * undefined_factor",
                "error": true
              }
            ]
          }
        }
      ],
      "suggested_next_steps": [
        "[util.py:2] Définissez ou importez le nom utilisé avant son appel."
      ],
      "note": "Ce rapport décrit les erreurs ; la correction du code est produite par le modèle IA de Mindus Forge, puis les fichiers corrigés sont renvoyés pour un nouveau…"
    },
    "timing": {
      "runner_seconds_used": 0.07,
      "budget_seconds": 900,
      "attempts_used": 1,
      "attempts_max": 6
    },
    "duration_s": 0.093
  }
}
```

### `POST /api/v1/errors/analyze` — outil `code_fix_errors` (rapport)
Corps : `session_id` (erreurs de la tentative courante) **ou** `stdout`/`stderr` bruts (+ `files` pour les extraits de code, `language`). **Ne corrige rien** : fournit fichiers, lignes, extraits et pistes ; la correction est écrite par le modèle IA de Forge.
Requête :
```json
{
  "session_id": "ses_b0ec40bed95d27796c2c"
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "issue_count": 1,
    "categories": {
      "runtime": 1
    },
    "files": [
      {
        "file": "util.py",
        "lines": [
          2
        ],
        "issues": 1
      }
    ],
    "findings": [
      {
        "severity": "error",
        "category": "runtime",
        "check": "python.NameError",
        "message": "NameError: name 'undefined_factor' is not defined",
        "file": "util.py",
        "line": 2,
        "column": 0,
        "source": "runtime",
        "hint": "Définissez ou importez le nom utilisé avant son appel.",
        "key": "python.NameError:util.py:2:NameError: name 'undefined_factor' is not defined",
        "snippet": {
          "start_line": 1,
          "lines": [
            {
              "n": 1,
              "text": "def compute(x):",
              "error": false
            },
            {
              "n": 2,
              "text": "    return x * undefined_factor",
              "error": true
            }
          ]
        }
      }
    ],
    "suggested_next_steps": [
      "[util.py:2] Définissez ou importez le nom utilisé avant son appel."
    ],
    "note": "Ce rapport décrit les erreurs ; la correction du code est produite par le modèle IA de Mindus Forge, puis les fichiers corrigés sont renvoyés pour un nouveau…",
    "session_id": "ses_b0ec40bed95d27796c2c"
  }
}
```

### `PUT /api/v1/sessions/{session_id}/files` — outil `code_fix_errors` (application)
Corps : `files[]` (ajoutés/remplacés), `delete[]`, `rerun` (relance les contrôles), `checks[]`. Un contenu identique ne crée pas de tentative ; un contenu différent en crée une (limitée par `MAX_REPAIR_ATTEMPTS`, sinon 429 `budget_exceeded`).
Requête :
```json
{
  "files": [
    {
      "path": "util.py",
      "content": "def compute(x):\n    return x * 21\n"
    }
  ],
  "rerun": true
}
```

Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "session_id": "ses_b0ec40bed95d27796c2c",
    "attempt": 2,
    "changed": true,
    "changed_files": [
      "util.py"
    ],
    "validation_run": {
      "session_id": "ses_b0ec40bed95d27796c2c",
      "attempt": 2,
      "language": "python",
      "analysis": {
        "status": "analysis_passed",
        "summary": {
          "errors": 0,
          "warnings": 0,
          "info": 0,
          "skipped_checks": []
        },
        "findings": [],
        "dependencies": {
          "ecosystem": "python",
          "files": [],
          "packages": 0
        }
      },
      "execution": {
        "status": "execution_passed",
        "exit_code": 0,
        "execution_time": 0.116,
        "failure_kind": null,
        "stdout": "42\n",
        "stderr": "",
        "errors": [],
        "install": null
      },
      "validation": {
        "validated": true,
        "status": "execution_passed",
        "required_checks": [
          "analysis",
          "execution"
        ],
        "details": {
          "analysis": "passed",
          "execution": "passed"
        },
        "not_applicable": [],
        "reasons": []
      },
      "comparison": {
        "from_attempt": 1,
        "to_attempt": 2,
        "issues_before": 1,
        "issues_after": 0,
        "resolved": [
          "python.NameError:util.py:2:NameError: name 'undefined_factor' is not defined"
        ],
        "introduced": [],
        "tests_delta": null,
        "trend": "improved"
      },
      "skipped": [],
      "errors_report": null,
      "timing": {
        "runner_seconds_used": 0.18,
        "budget_seconds": 900,
        "attempts_used": 2,
        "attempts_max": 6
      },
      "duration_s": 0.143
    }
  }
}
```

### `POST /api/v1/preview` — outil `code_preview`
Aperçu **statique** (HTML/CSS/JS) servi sous `GET /preview/{id}/{jeton}/{fichier}` avec une CSP stricte (`sandbox allow-scripts`, `connect-src 'none'`, `form-action 'none'`, aucun accès réseau depuis la page), jeton aléatoire, expiration `PREVIEW_TTL_SECONDS`.
Les applications serveur (Flask, Express…) ne sont **pas** prévisualisées dans la v1 (422) : validez-les par tests.
Requête :
```json
{
  "files": [
    {
      "path": "index.html",
      "content": "<!doctype html><title>Démo</title><h1>Bonjour</h1>"
    }
  ]
}
```

Réponse (HTTP 201) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "preview_id": "82d774ce24cd",
    "url": "https://code-execution.example.hf.space/preview/82d774ce24cd/8o4O2C0tZBOvD9hmnaZw2aOy/index.html",
    "session_id": "ses_12b8d3f1449127a8cbb4",
    "entry": "index.html",
    "expires_at": 1797891596.087,
    "sandboxed": true,
    "network_from_page": "blocked (CSP connect-src 'none')",
    "issues": [],
    "note": "Aperçu statique servi avec une politique CSP stricte (aucune requête réseau depuis la page). Ouvrez-le dans une iframe sandbox."
  }
}
```

### `GET /api/v1/sessions/{session_id}`
Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "session_id": "ses_b0ec40bed95d27796c2c",
    "language": "python",
    "attempt": 2,
    "created": 1797890695.846,
    "expires_at": 1797892496.086,
    "busy": false,
    "files": 2,
    "snapshot": "6ba24f541ec192be",
    "validation": {
      "validated": true,
      "status": "execution_passed",
      "required_checks": [
        "analysis",
        "execution"
      ],
      "details": {
        "analysis": "passed",
        "execution": "passed"
      },
      "not_applicable": [],
      "reasons": []
    }
  }
}
```

### `GET /api/v1/sessions/{session_id}/report` — outil `code_get_report`
Validation, statut de chaque contrôle, historique des tentatives avec comparaison, journaux (queues de 4000 caractères), tests, durées, budget, **statut de sécurité** (`isolated`, `development_isolation_only`, `blocked`, `no_execution`).
Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "session_id": "ses_b0ec40bed95d27796c2c",
    "language": "python",
    "attempt": 2,
    "created": 1797890695.846,
    "expires_at": 1797892496.085,
    "validation": {
      "validated": true,
      "status": "execution_passed",
      "required_checks": [
        "analysis",
        "execution"
      ],
      "details": {
        "analysis": "passed",
        "execution": "passed"
      },
      "not_applicable": [],
      "reasons": []
    },
    "checks": {
      "analysis": {
        "check": "analysis",
        "status": "analysis_passed",
        "passed": true,
        "applicable": true,
        "summary": {
          "errors": 0,
          "warnings": 0,
          "info": 0,
          "skipped": [],
          "reason": ""
        },
        "seconds": 0.025,
        "at": 1797890695.966
      },
      "execution": {
        "check": "execution",
        "status": "execution_passed",
        "passed": true,
        "applicable": true,
        "summary": {
          "exit_code": 0,
          "failure_kind": "",
          "errors": 0
        },
        "seconds": 0.116,
        "at": 1797890696.083
      }
    },
    "attempts": [
      {
        "attempt": 1,
        "snapshot": "85ca83dbbdb5d0cd",
        "started": 1797890695.846,
        "checks": {
          "analysis": {
            "status": "analysis_passed",
            "passed": true,
            "summary": {
              "errors": 0,
              "warnings": 1,
              "info": 0,
              "skipped": [],
              "reason": ""
            }
          },
          "execution": {
            "status": "failed",
            "passed": false,
            "summary": {
              "exit_code": 1,
              "failure_kind": "runtime_error",
              "errors": 1
            }
          }
        },
        "validation": {
          "validated": false,
          "status": "partial_success",
          "required_checks": [
            "analysis",
            "execution"
          ],
          "details": {
            "analysis": "passed",
            "execution": "failed"
          },
          "not_applicable": [],
          "reasons": [
            "« execution » a échoué."
          ]
        }
      },
      {
        "attempt": 2,
        "snapshot": "6ba24f541ec192be",
        "started": 1797890695.941,
        "checks": {
          "analysis": {
            "status": "analysis_passed",
            "passed": true,
            "summary": {
              "errors": 0,
              "warnings": 0,
              "info": 0,
              "skipped": [],
              "reason": ""
            }
          },
          "execution": {
            "status": "execution_passed",
            "passed": true,
            "summary": {
              "exit_code": 0,
              "failure_kind": "",
              "errors": 0
            }
          }
        },
        "validation": {
          "validated": true,
          "status": "execution_passed",
          "required_checks": [
            "analysis",
            "execution"
          ],
          "details": {
            "analysis": "passed",
            "execution": "passed"
          },
          "not_applicable": [],
          "reasons": []
        }
      }
    ],
    "comparison": {
      "from_attempt": 1,
      "to_attempt": 2,
      "issues_before": 1,
      "issues_after": 0,
      "resolved": [
        "python.NameError:util.py:2:NameError: name 'undefined_factor' is not defined"
      ],
      "introduced": [],
      "tests_delta": null,
      "trend": "improved"
    },
    "security": {
      "status": "development_isolation_only",
      "isolation": "namespace-dev",
      "production_grade": false,
      "network": "disabled",
      "notes": [],
      "events": {
        "dependency_blocked": 1
      }
    },
    "timing": {
      "runner_seconds_used": 0.18,
      "budget_seconds": 900,
      "attempts_used": 2,
      "attempts_max": 6
    }
  }
}
```

### `DELETE /api/v1/sessions/{session_id}` et `POST /api/v1/cleanup` — outil `code_cleanup`
`POST /cleanup` : `{"scope": "session", "session_id": "..."}` | `{"scope": "expired"}` | `{"scope": "mine"}`. Supprime le projet, les dépendances (volume du runner), les aperçus.
Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "deleted": [
      "ses_b0ec40bed95d27796c2c"
    ],
    "scope": "session"
  }
}
```

## Administration

### `GET /api/v1/admin/health` (clé d'administration)
API, authentification, runner (état réel), langages disponibles, version, configuration chargée **sans secret**, capacité, statistiques, compteurs d'événements de sécurité.
Réponse (HTTP 200) :
```json
{
  "ok": true,
  "request_id": "3f9c1a7e5b2d4c60",
  "result": {
    "api": "ok",
    "version": "1.0.0",
    "authentication": {
      "operational": true,
      "user_keys": 1,
      "admin_keys": 1
    },
    "runner": {
      "state": "available",
      "detail": "isolation par espaces de noms (développement uniquement, NON adaptée à du code hostile)",
      "isolation": "namespace-dev",
      "production_grade": false,
      "languages": [
        "python",
        "javascript",
        "node",
        "…"
      ],
      "runtime": {
        "typescript": {
          "tsc": "tsc",
          "type_roots": "/opt/npm-tools/node_modules/@types"
        }
      },
      "latency_ms": 70,
      "backend": "namespace"
    },
    "languages_available": [
      "python",
      "javascript",
      "node",
      "…"
    ],
    "capacity": {
      "max_concurrent_runs": 2,
      "runs_in_flight": 0,
      "sessions": {
        "active": 7,
        "max": 1000,
        "busy": 0
      },
      "previews": 1
    },
    "configuration": {
      "app_env": "development",
      "runner_backend": "namespace",
      "limits": {
        "execution_timeout_default_s": 5,
        "execution_timeout_max_s": 20,
        "memory_mb_default": 256,
        "memory_mb_max": 512,
        "cpu_default": 0.5,
        "cpu_max": 1.0,
        "max_file_size_mb": 2,
        "max_project_size_mb": 10,
        "max_files": 300,
        "max_processes": 64,
        "max_output_kb": 256,
        "max_disk_mb": 64,
        "max_dependencies": 60
      },
      "sessions": {
        "ttl_seconds": 1800,
        "max_concurrent": 1000,
        "max_per_user": 1000,
        "max_concurrent_runs": 2
      },
      "workflow": {
        "max_repair_attempts": 5,
        "project_time_budget_seconds": 900,
        "required_checks": [
          "analysis",
          "execution"
        ]
      },
      "network": {
        "network_access_enabled": false,
        "dependency_proxy_configured": false,
        "direct_internet_from_sandbox": false
      },
      "auth": {
        "api_keys_configured": 1,
        "admin_keys_configured": 1
      }
    },
    "configuration_problems": [],
    "statistics": {
      "uptime_seconds": 0,
      "runs": 5,
      "avg_run_seconds": 0.095,
      "counters": {
        "sessions_created": 8,
        "analyses": 3,
        "runs_ok": 2,
        "executions": 4,
        "runs_failed": 3,
        "test_runs": 1,
        "validations": 2,
        "error_reports": 1,
        "sessions_removed": 1,
        "previews": 1,
        "auth_failures": 1
      },
      "last_runner_error": null
    },
    "security_events": {
      "dependency_blocked": 1,
      "auth_failure": 1
    },
    "recent_security_events": [
      {
        "ts": 1797890695.671,
        "type": "dependency_blocked",
        "session_id": "ses_dd55b90405b4f6cc8d92",
        "detail": "direct_reference_forbidden"
      },
      {
        "ts": 1797890696.088,
        "type": "auth_failure",
        "session_id": "",
        "detail": "GET /api/v1/capabilities"
      }
    ]
  }
}
```

## Erreurs : exemples

Clé absente :
Réponse (HTTP 401) :
```json
{
  "ok": false,
  "request_id": "3f9c1a7e5b2d4c60",
  "error": {
    "code": "unauthorized",
    "message": "Clé API absente ou invalide."
  }
}
```

Champ inconnu :
Réponse (HTTP 400) :
```json
{
  "ok": false,
  "request_id": "3f9c1a7e5b2d4c60",
  "error": {
    "code": "invalid_request",
    "message": "Requête invalide.",
    "details": [
      {
        "path": "$.bogus",
        "message": "champ inconnu"
      }
    ]
  }
}
```

Session inconnue :
Réponse (HTTP 404) :
```json
{
  "ok": false,
  "request_id": "3f9c1a7e5b2d4c60",
  "error": {
    "code": "not_found",
    "message": "Session introuvable ou expirée."
  }
}
```

Aucun backend d'exécution sûr (`RUNNER_BACKEND=none`) :
Réponse (HTTP 503) :
```json
{
  "ok": false,
  "request_id": "3f9c1a7e5b2d4c60",
  "error": {
    "code": "infrastructure_unavailable",
    "message": "Aucun backend d'exécution sécurisé n'est disponible (runner unavailable : aucun runner configuré (RUNNER_BACKEND=none) : l'exécution de code est désactivée).",
    "details": [
      {
        "runner": {
          "state": "unavailable",
          "detail": "aucun runner configuré (RUNNER_BACKEND=none) : l'exécution de code est désactivée",
          "isolation": "",
          "production_grade": false,
          "languages": [],
          "runtime": {},
          "latency_ms": null
        }
      }
    ]
  }
}
```
