# Sécurité — architecture, protections, limites

> **Règle de fond.** Le code exécuté (généré par une IA ou fourni par un utilisateur) est considéré comme **hostile**.
> Ni un `subprocess`, ni un filtre de chaînes, ni une restriction Python ne sont une sandbox. L'isolation vient du **runner** (conteneur durci, idéalement gVisor ou microVM),
> jamais de la passerelle, qui **n'exécute aucun code utilisateur**.

## 1. Architecture

```
Mindus Forge ──HTTPS + clé──▶  API Gateway (Space HF)  ──HTTPS + clé──▶  Runner (machine dédiée)  ──▶  conteneur NEUF par exécution
 (Render)                      valide · authentifie · quotas            applique ses propres plafonds    --network none · read-only · cap-drop ALL
                               n'exécute RIEN                           (Docker + gVisor recommandé)     non-root · tmpfs · pids/mem/cpu limités
```

* **Passerelle** (`mindus_code_execution/gateway`, `engine.py`) : authentification, validation stricte, quotas, sessions, orchestration, rapports. Aucun processus utilisateur n'y est lancé. Seule exception : l'analyse statique **Python**
  (`compile()` sans exécution) tourne dans un sous-processus à mémoire (768 Mo) et CPU (20 s) bornés, sans accès aux modules du service (`-S -E`), avec un délai global de 25 s.
* **Runner** : un `RunSpec` structuré (jamais une chaîne shell) → un conteneur neuf → résultat. Trois adaptateurs : `docker` (production), `remote` (client du service runner), `namespace` (développement/tests).
* **Adaptateurs prévus pour d'autres sandboxes** : tout runner qui implémente le contrat `GET /runner/v1/health`, `POST /runner/v1/run`, `POST /runner/v1/cleanup` (voir `runner_service/app.py`) se branche via `RUNNER_BACKEND=remote`. C'est le point d'extension pour une **microVM (Firecracker/Kata)** ou un **fournisseur d'exécution externe** :
  ils ne sont **pas fournis** dans cette version ; seul l'adaptateur Docker (runc ou gVisor) l'est.

## 2. Hugging Face Spaces : ce que le Space peut et ne peut pas faire

D'après la documentation Hugging Face (Docker Spaces) : le conteneur d'un Space s'exécute avec l'**utilisateur 1000**, le port exposé est `app_port` (7860 par défaut), il n'y a pas de stockage persistant intégré ; des échanges publics sur le forum Hugging Face indiquent que l'accès root/`sudo`/`apt` n'est pas disponible au runtime et que Docker-dans-Docker (socket Docker ou mode privilégié) n'est pas disponible.
Je n'ai pas pu tester un Space depuis cet environnement. **Conséquences de conception :**

1. Le Space est utilisé comme **API Gateway uniquement**. `RUNNER_BACKEND=docker` n'y fonctionnerait pas (health « misconfigured/unavailable ») et ne doit pas y être utilisé.
2. L'exécution se fait sur un **runner externe** (`RUNNER_BACKEND=remote`).
3. En production (`APP_ENV=production`), la passerelle **refuse** `RUNNER_BACKEND=namespace` et refuse un runner distant qui n'annonce pas `production_grade: true`. Sans runner sûr, `code_execute`/`code_run_tests` répondent `503 infrastructure_unavailable` : « Aucun backend d'exécution sécurisé n'est disponible ».

## 3. Menaces et protections (avec le test qui le démontre)

| Menace | Protection | Test |
|---|---|---|
| Lire les fichiers de l'hôte / de la passerelle | Aucun montage de l'hôte ; projet envoyé par tar sur stdin dans un tmpfs ; racine en lecture seule (`--read-only`) ; le runner `namespace` reconstruit une racine vide | `test_host_files_are_not_reachable`, `test_cannot_read_or_write_outside_sandbox`, `DockerRunnerContract.test_no_host_filesystem_mount` |
| Voler les secrets (`FILESTUDIO_API_TOKEN`, `API_KEYS`, `SIGNING_SECRET`…) | Environnement construit **à partir de rien** ; variables fournies filtrées (liste de noms sûrs, secrets Mindus et variables de chargeur interdits) ; PID namespace : `/proc` ne montre que le programme ; aucune variable Mindus dans la commande Docker | `test_secrets_not_visible_in_env_or_proc`, `test_mindus_secret_names_cannot_be_injected_as_env`, `test_environment_is_explicit_and_clean` |
| Accès au socket Docker | Jamais monté dans un conteneur d'exécution ; seul le processus runner (sur son hôte) y accède | `test_mandatory_hardening_flags` (aucun `docker.sock`) |
| Connexions réseau sortantes | `--network none` ; installation de dépendances sur un réseau Docker **interne** dont la seule sortie est le miroir ; scripts d'installation désactivés | `test_forbidden_network_connection`, `test_install_phase_uses_dedicated_network_only` |
| Exécuter en root / élévation | Utilisateur non privilégié (10001 en Docker ; UID unique par exécution en `namespace`), `--cap-drop ALL`, `no-new-privileges` | `test_cannot_read_or_write_outside_sandbox` (UID ≠ 0, CapEff = 0) |
| Boucle infinie | Délai maximal côté hôte ; arrêt du groupe de processus ; `docker kill` | `test_infinite_loop_and_timeout` |
| Épuisement mémoire | `--memory` = `--memory-swap` ; `RLIMIT_DATA` en `namespace` | `test_memory_exhaustion`, `test_memory_disk_and_output_limits` |
| Fork bomb | `--pids-limit` ; `RLIMIT_NPROC` par UID unique en `namespace` ; aucun processus orphelin | `test_fork_bomb_is_contained` |
| Remplir le disque / de gros fichiers | `/work` et `/tmp` en tmpfs bornés ; `--ulimit fsize` | `test_memory_disk_and_output_limits` |
| Inonder la sortie | Lecture bornée par flux ; arrêt à 16× la limite | idem |
| Téléchargements excessifs / paquet malveillant | Spécifications « nom + version » seulement ; URL, VCS, chemins, options pip, alias npm refusés ; binaires seulement ; `--ignore-scripts` ; `.npmrc` du projet jamais copié ; `package.json` **fabriqué par le serveur** ; verrou npm accepté seulement s'il pointe vers le registre autorisé ; listes d'autorisation/refus ; nombre plafonné | `test_dependencies.py` |
| Traversée de chemins, liens, archives piégées | Chemins POSIX relatifs normalisés ; tar ne contenant que fichiers/dossiers réguliers, revalidé par le runner | `test_path_traversal_and_bad_paths_blocked_with_event`, `ArchiveSafety` |
| Un utilisateur lit/supprime les sessions d'un autre | Sessions liées à (clé, `X-End-User`) ; 404 pour les autres ; contenus indépendants à chaque exécution | `test_isolation_between_users_and_runs` |
| Abus (quotas) | Cadence par minute, sessions par utilisateur et globales, exécutions simultanées, temps cumulé et corrections par projet | `test_per_user_and_global_quotas`, `test_concurrent_run_limit_returns_busy`, `RepairLoop.test_*budget*` |
| Fuite de clés dans les journaux/rapports | Clés conservées sous forme de condensés SHA-256 ; comparaison à temps constant ; masquage automatique dans les journaux ; rapports d'administration sans secret | `test_secrets_never_logged`, `test_admin_routes_need_admin_key` |
| XSS / exfiltration depuis un aperçu | Jeton aléatoire, expiration, CSP `sandbox allow-scripts` (origine opaque), `connect-src 'none'`, `form-action 'none'`, domaine distinct recommandé ; applications serveur non prévisualisées | `PreviewTests` |
| Faux « validé » | Voir §5 | `test_workflow.py` |
| Runner compromis ou usurpé | Clé dédiée, https obligatoire en production, plafonds propres au runner, validation stricte de la requête, archive revalidée | `RunnerServiceHardening` |

## 4. Niveaux d'isolation (affichés, jamais cachés)

Chaque réponse d'exécution indique `isolation`, et `GET …/report` indique `security.status` : `isolated` (runner de niveau production), `development_isolation_only`, `blocked`, `no_execution`.

| `isolation` | Backend | Niveau |
|---|---|---|
| `container-gvisor` | Docker + `DOCKER_RUNTIME=runsc` | **Recommandé** pour du code non fiable : le noyau de l'hôte n'est pas exposé directement. |
| `container` | Docker (runc) | Durci mais **noyau partagé avec l'hôte** : une faille noyau suffit à s'échapper. Acceptable pour un hôte dédié sans autre donnée ; insuffisant pour du multi-locataire hostile. |
| `container-kata` | Docker + `kata-runtime` | microVM par conteneur : isolation matérielle. |
| `remote:<niveau>` | Service runner | Reprend le niveau annoncé par le runner. |
| `namespace-dev` | Espaces de noms + chroot + rlimits | **Développement/tests uniquement** : même noyau, **pas de seccomp, pas de cgroups** (limite CPU = temps CPU, mémoire par `RLIMIT_DATA`). Refusé en production. Exige root. |

## 5. Honnêteté de la validation

* « Compile » n'est jamais « fonctionne » : `validated` exige les contrôles **obligatoires** configurés, réussis **sur la version courante** du code (les résultats d'une ancienne version ne comptent pas).
* Aucun test exécuté = `partial_success` (jamais `tests_passed`). Sortie illisible = non concluant. Runner indisponible = `infrastructure_unavailable`, jamais un résultat inventé.
* **Limite intrinsèque :** les tests sont écrits par la même IA (ou le même utilisateur) que le code. Un test vide ou trivial réussit. Un programme hostile peut aussi mentir sur sa propre sortie. `validated` atteste « ce projet passe ses propres contrôles dans un bac à sable », pas « ce projet est correct ». Pour plus de confiance : tests écrits séparément (`framework: custom`, ou tests fournis par Forge dans `files`), `REQUIRED_CHECKS=analysis,execution,tests`.
* `code_fix_errors` ne répare rien : il produit un rapport. La correction vient du modèle de Forge, et le nombre de tentatives est borné.

## 6. Limites connues (v1)

1. **Runner Docker non exécuté dans l'environnement de développement** : sa commande est vérifiée par des tests, pas son exécution réelle. Faites passer `tests/test_docker_live.py` sur votre machine runner avant la production.
2. Le runner `docker` en runc partage le noyau de l'hôte (voir §4). Aucun adaptateur Firecracker/fournisseur externe n'est fourni, seulement le contrat pour en brancher un.
3. Appartenir au groupe `docker` équivaut à root sur la machine runner : machine **dédiée**, sans autre donnée, service écoutant sur 127.0.0.1 derrière TLS. Docker « rootless » est une alternative recommandée.
4. Le proxy de dépendances est **à votre charge** (Nexus, Artifactory, devpi, Verdaccio…). Sans lui, l'installation est désactivée. Un paquet légitime du miroir peut être malveillant : utilisez `DEPENDENCY_ALLOWLIST`.
5. État **en mémoire**, un seul worker : un redémarrage supprime les sessions ; la limitation de cadence est par processus. Pas de journal d'audit persistant (les journaux JSON sont sur la sortie standard).
6. Un programme qui sert indéfiniment (serveur web) ne peut pas être validé par `code_execute` ; il doit l'être par des tests.
7. Aucune image de base n'est vérifiée par signature ; épinglez-les par condensé en production.
8. Pas de profil seccomp personnalisé fourni (profil par défaut de Docker) ; `DOCKER_SECCOMP_PROFILE` permet d'en ajouter un.
9. Les langages PHP, Java, Go, Ruby, C/C++ ne sont **pas** pris en charge dans cette version (architecture prête : ajouter une entrée dans `languages.py` et une image).
10. L'analyse statique JavaScript/HTML/CSS est lexicale (expressions régulières/analyseur HTML), pas un analyseur complet : elle peut rater des défauts ou signaler à tort des modules avec alias de chemin ; la syntaxe JS/TS réelle est vérifiée par `node --check` et `tsc` dans le runner.

## 7. Liste de contrôle avant production

- [ ] `APP_ENV=production`, clés ≥ 32 caractères, `ADMIN_API_KEYS` distinct, secrets dans « Secrets ».
- [ ] Runner sur une machine dédiée, `DOCKER_RUNTIME=runsc` (ou microVM), service derrière TLS, `RUNNER_API_TOKEN` fort.
- [ ] `tests/test_docker_live.py` passé sur cette machine ; `GET /health/ready` → 200 avec `isolation: container-gvisor` et `production_grade: true`.
- [ ] `NETWORK_ACCESS_ENABLED=false` tant que le miroir n'est pas en place ; ensuite `DEPENDENCY_ALLOWLIST`.
- [ ] `PREVIEW_PUBLIC_URL` sur un domaine distinct, `PREVIEW_FRAME_ANCESTORS` limité au domaine de Forge.
- [ ] Surveillance : `/api/v1/admin/health` (compteurs `security_events`, `runner_errors`) et alertes sur les journaux `security_event`.

## 8. Signaler une vulnérabilité

Écrire au responsable du dépôt Indpns-plugins sans publier les détails ; fournir une requête minimale reproductible et la version (`GET /health`).
