# Déploiement : passerelle sur Hugging Face Spaces + runner isolé

**Principe.** Un Space Docker tourne en utilisateur 1000, sans root ni accès au démon Docker (voir `SECURITY.md` §2) : il ne peut donc pas exécuter du code non fiable de façon sûre.
Le Space héberge l'**API Gateway** ; le code s'exécute sur un **runner indépendant** (machine dédiée avec Docker, idéalement gVisor). Sans runner, le service répond honnêtement « aucun backend d'exécution sécurisé » et ne propose que l'analyse statique.

> Ces procédures n'ont pas pu être rejouées de bout en bout depuis l'environnement de développement (pas d'accès réseau ni à vos comptes) : chaque étape se termine par une **vérification** à faire avant de passer à la suivante.

## Partie A — Le runner (à faire en premier)

Prérequis : machine Debian/Ubuntu **dédiée** (aucun autre service ni secret), Docker installé, nom de domaine, 2 vCPU / 2 Go de RAM minimum.

1. Copier le dossier `code-execution/` sur la machine.
2. (Recommandé) installer gVisor et l'enregistrer dans Docker (`runsc install`, puis redémarrer Docker) — voir la documentation de gVisor. Vérifier : `docker run --rm --runtime=runsc alpine uname -a`.
3. Lancer l'installateur : `sudo sh deploy/runner/install-runner.sh`. Il crée l'utilisateur `mce-runner`, l'environnement Python, construit `mindus-ce-python:1` et `mindus-ce-node:1`, crée le réseau interne `mce-install`, installe le service systemd.
4. Éditer `/etc/mindus-ce/runner.env` : `RUNNER_API_TOKEN` (≥ 32 caractères aléatoires), `DOCKER_RUNTIME=runsc` si gVisor est installé. `sudo systemctl restart mce-runner`.
5. Placer un proxy TLS devant (`deploy/runner/Caddyfile.example`) : `https://runner.votre-domaine.com`.
6. **Vérifier** :
   ```bash
   curl -s -H "Authorization: Bearer $RUNNER_API_TOKEN" https://runner.votre-domaine.com/runner/v1/health
   # attendu : {"state":"available","isolation":"container-gvisor","production_grade":true,"languages":["python","javascript","node","typescript"],…}
   cd code-execution && MCE_TEST_DOCKER=1 DOCKER_RUNTIME=runsc python -m unittest tests.test_docker_live -v      # preuve d'isolation sur VOTRE machine
   ```
   `state` doit valoir `available`. Si `misconfigured`/`unavailable`, le champ `detail` dit pourquoi (voir `TROUBLESHOOTING.md`).

*(Facultatif — installation de dépendances)* Déployer un miroir de paquets (Nexus, Artifactory, devpi, Verdaccio…) rattaché au réseau `mce-install` **et** à un réseau avec sortie vers les registres publics. Sans miroir, laissez `NETWORK_ACCESS_ENABLED=false` : les projets doivent alors se limiter à la bibliothèque standard.

## Partie B — Le Space (passerelle)

1. Créer un Space : *New Space → SDK **Docker** → « Blank »*, matériel **CPU basic** suffit (la passerelle n'exécute rien). Visibilité : privée recommandée.
2. Pousser le contenu du dossier `code-execution/` **à la racine** du dépôt du Space (le `README.md` contient l'en-tête YAML `sdk: docker` / `app_port: 7860`) :
   ```bash
   git clone https://huggingface.co/spaces/<compte>/<space> hf-space && cd hf-space
   cp -r /chemin/code-execution/. . && git add -A && git commit -m "Mindus Code Execution v1" && git push
   ```
   Le `.dockerignore` exclut tests, runner, documentation et adaptateur Forge de l'image.
3. *Settings → Variables and secrets* :
   * **Secrets** : `MINDUS_FORGE_API_TOKEN`, `ADMIN_API_KEYS` (`admin:<clé>`), `RUNNER_API_TOKEN`.
   * **Variables** : `APP_ENV=production`, `RUNNER_BACKEND=remote`, `RUNNER_ENDPOINT=https://runner.votre-domaine.com`, `PUBLIC_URL=https://<compte>-<space>.hf.space`, puis les limites de `.env.example` si vous voulez en changer.
4. Attendre la construction (onglet *Logs*). Le journal doit afficher `service démarré` (JSON) et **aucune** ligne `configuration : … ` de gravité ERROR.
5. **Vérifier** :
   ```bash
   curl -s https://<compte>-<space>.hf.space/health                 # {"status":"ok",…}
   curl -s https://<compte>-<space>.hf.space/health/ready           # ready:true, runner.state:"available"
   curl -s -H "Authorization: Bearer $ADMIN" https://<compte>-<space>.hf.space/api/v1/admin/health
   curl -s -X POST https://<compte>-<space>.hf.space/api/v1/execute -H "Authorization: Bearer $FORGE_TOKEN" \
        -H "Content-Type: application/json" -d '{"files":[{"path":"main.py","content":"print(6*7)"}]}'     # stdout "42", isolation "remote:container-gvisor"
   ```
   Un `ready:false` n'est pas une panne du Space : lisez `runner.state`/`problems`.

## Partie C — Connecter Forge

Voir `INTEGRATION_MINDUS.md` : variables `CODE_EXECUTION_URL` (= l'URL du Space) et `CODE_EXECUTION_API_TOKEN` (= `MINDUS_FORGE_API_TOKEN`) dans Render, puis `GET /admin/code-execution/health`.

## Exploitation

* **Redémarrer** : Space → *Settings → Restart* ; runner : `sudo systemctl restart mce-runner`. Les sessions (en mémoire) sont perdues, Forge les rouvre avec `files`.
* **Diagnostic** : `GET /health/ready`, `GET /api/v1/admin/health`, journaux du Space (JSON, `request_id`), `journalctl -u mce-runner`, `TROUBLESHOOTING.md`.
* **Mise à jour** : pousser sur le Space (reconstruction automatique) ; sur le runner, recopier le dossier, relancer `install-runner.sh` (idempotent) et `systemctl restart mce-runner`.
* **Sommeil des Spaces gratuits** : un Space inactif s'endort ; le premier appel de Forge peut dépasser le délai de connexion. Avec `CODE_EXECUTION_RETRIES=1` et `CODE_EXECUTION_READ_TIMEOUT=240`, c'est géré ; un matériel payant « toujours actif » évite ce cas.
* **Un seul worker** (`--workers 1 --threads 8`) : l'état est en mémoire. Pour plus de capacité, augmentez `MAX_CONCURRENT_RUNS` et le nombre de runners, pas le nombre de workers.
