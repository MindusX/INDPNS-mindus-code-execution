# Diagnostic des erreurs courantes

Commencez toujours par : `GET /health/ready` (public) puis `GET /api/v1/admin/health` (clé d'administration). Ils disent exactement ce qui ne va pas, sans secret.
Côté Forge : `GET /admin/api/code-execution/health` (et `?deep=1` si `CODE_EXECUTION_ADMIN_TOKEN` est défini).

| Symptôme | Cause probable | Que faire |
|---|---|---|
| `/health/ready` → 503, `runner.state = "unavailable"`, détail « aucun runner configuré » | `RUNNER_BACKEND=none` | Configurer un runner (`remote`). L'analyse statique reste utilisable. |
| `runner.state = "misconfigured"`, « RUNNER_API_TOKEN » | Le runner distant refuse la clé | Aligner `RUNNER_API_TOKEN` de la passerelle et celle du service runner. |
| `misconfigured`, « ne pointe pas vers un service runner Mindus » | `RUNNER_ENDPOINT` mauvais (route `/runner/v1/health` absente) | Corriger l'URL (sans `/runner/v1` à la fin). |
| `unavailable`, « injoignable » / « ne répond pas » | Runner arrêté, pare-feu, DNS, TLS | `systemctl status mce-runner`, `curl -H "Authorization: Bearer …" https://runner…/runner/v1/health`. |
| `misconfigured`, « n'est pas de niveau production » | Runner distant en `namespace-dev` alors que `APP_ENV=production` | Utiliser le backend Docker (idéalement gVisor) sur le runner. Ne jamais contourner. |
| `misconfigured`, « binaire docker introuvable » / `unavailable`, « daemon Docker injoignable » | Docker absent ou inaccessible pour l'utilisateur `mce-runner` | Installer Docker ; vérifier `id mce-runner` (groupe `docker`). |
| `misconfigured`, « images d'exécution absentes » | Images non construites sur la machine runner | `docker build -t mindus-ce-python:1 images/python` et `…-node:1 images/node`. |
| `misconfigured`, « runtime « runsc » non installé » | `DOCKER_RUNTIME=runsc` sans gVisor | Installer gVisor et l'enregistrer dans Docker, ou vider `DOCKER_RUNTIME`. |
| `/api/v1/*` → 503 `service_misconfigured` | Problème **bloquant** de configuration | Lire `problems` dans `/health/ready` (ex. `API_KEYS_MISSING`, `API_KEY_TOO_SHORT`). |
| 401 sur toutes les requêtes | Clé absente/fausse, ou clé d'administration utilisée sur une route utilisateur | Vérifier `Authorization: Bearer`, et que la clé de Forge = `MINDUS_FORGE_API_TOKEN`. |
| 404 sur une session qui existait | Session expirée (`SESSION_TTL_SECONDS`), supprimée, redémarrage du Space (sessions en mémoire), ou autre `X-End-User` | Renvoyer `files` pour ouvrir une nouvelle session. |
| 409 `conflict` | Deux opérations simultanées sur la même session | Attendre la fin de la première. |
| 429 `quota_exceeded` | `MAX_SESSIONS_PER_USER` / `MAX_CONCURRENT_SESSIONS` atteint | `code_cleanup` (`scope: "mine"`) ou attendre l'expiration. |
| 429 `budget_exceeded` | Corrections (`MAX_REPAIR_ATTEMPTS`) ou temps cumulé (`PROJECT_TIME_BUDGET_SECONDS`) épuisés | Lire le rapport final, ouvrir un nouveau projet ou augmenter la limite. |
| 503 `busy` | `MAX_CONCURRENT_RUNS` saturé | Réessayer (en-tête `Retry-After`) ; augmenter la capacité du runner. |
| 422 `blocked_by_security` | Chemin `..`/absolu, variable `LD_PRELOAD`/`API_KEYS`…, dépendance git/URL | Corriger la requête ; voir `error.details`. |
| Exécution : `failure_kind = "dependency_error"` et `install.status = "skipped"`, `network_disabled` | Installation désactivée (par défaut) | Utiliser la bibliothèque standard, ou configurer `NETWORK_ACCESS_ENABLED=true` + `DEPENDENCY_PROXY_URL`. |
| `install.status = "failed"`, « No matching distribution » | Paquet absent du miroir, ou sans « wheel » (binaires uniquement) | Vérifier nom/version ; épingler une version qui publie des wheels. |
| `failure_kind = "timeout"` pour un serveur web | Un serveur tourne indéfiniment : `code_execute` ne peut pas le valider | Écrire des tests avec le client de test du framework et utiliser `code_run_tests`. |
| `tests.status = "partial_success"`, `no_tests_found` | Aucun test trouvé | Ajouter des tests ; c'est volontairement jamais un succès. |
| `failure_kind = "test_runner_unavailable"` | pytest/Jest/Vitest absents de l'environnement | pytest est installé dans l'image Python ; pour Jest/Vitest, les déclarer dans `package.json` et activer l'installation de dépendances ; ou utiliser `node-test`. |
| `analysis.status = "partial_success"`, `skipped_checks: js.syntax` | Vérification réelle JS/TS impossible (runner indisponible) | Rétablir le runner : l'analyse n'est pas complète sans lui. |
| Aperçu : « Aperçu introuvable ou expiré » | Jeton faux ou `PREVIEW_TTL_SECONDS` dépassé | Recréer l'aperçu. |
| Aperçu : page blanche dans l'iframe | `PREVIEW_FRAME_ANCESTORS` n'autorise pas le site, ou ressource bloquée par la CSP (aucun réseau) | Ajouter le domaine de Forge ; ne pas charger de scripts/polices externes. |
| Forge : `UNAVAILABLE` / `TIMEOUT` | Service injoignable / réponse trop lente (`TIMEOUT` = résultat **inconnu**, jamais validé) | `/admin/api/code-execution/health` ; augmenter `CODE_EXECUTION_READ_TIMEOUT` si besoin. |
| Forge : `AUTH` | `CODE_EXECUTION_API_TOKEN` ≠ clé de la passerelle | Aligner dans Render et dans les secrets du Space. |
| Space qui redémarre et perd les sessions | Comportement normal : l'état est en mémoire | Forge rouvre une session avec `files` ; ne pas dépendre de sessions longues. |

## Lire les journaux

Les journaux sont en JSON, une ligne par événement, avec `request_id` et `session_id`. Les événements de sécurité ont `msg: "security_event …"` et un champ `event` (`path_rejected`, `dependency_blocked`, `suspicious_content`, `auth_failure`).
Pour suivre une requête de Forge : récupérer `request_id` dans la réponse (ou l'envoyer via `X-Request-Id`) et filtrer dessus.

## Redémarrer

* Space Hugging Face : *Settings → Factory reboot* (ou « Restart Space »). Les sessions en mémoire sont perdues ; les secrets sont conservés.
* Runner : `sudo systemctl restart mce-runner` ; nettoyage manuel d'éventuels restes : `docker ps -aq --filter label=mce.managed=1 | xargs -r docker rm -f` et `docker volume ls -q --filter label=mce.managed=1 | xargs -r docker volume rm`.
