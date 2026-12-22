# Intégration dans Mindus Forge

## 1. Ce qui a été relevé dans le dépôt MindusAI (audit de `MindusAI-main.zip`)

Rien ci-dessous n'est supposé : tout vient des fichiers du dépôt.

| Constat | Fichier |
|---|---|
| FileStudio est un **service HTTP distant** (Space HF) appelé par un module Forge : préfixe `fs_`, `tools_definition()` (vide si non configuré), `TOOL_NAMES`, `execute(tool_name, tool_args, user_id, user_message)` qui renvoie toujours `{'success': bool, ...}`, `health()`, `diagnostics()`, en-têtes `Authorization: Bearer` et `X-End-User: mindus-<id>`, variables `FILESTUDIO_*`. | `filestudio_tools.py` |
| Les outils d'une famille sont ajoutés à la liste des outils du modèle par concaténation, et routés par nom dans le répartiteur. | `chat_tools.py` : `get_tools_definition()` (fin de liste), `_filestudio_tools()`, `_filestudio_tool_names()`, branche `elif tool_name in _filestudio_tool_names()` de `execute_tool()` |
| La santé de FileStudio est exposée aux administrateurs. | `admin_api_routes.py` : `/filestudio/health` |
| Le routage « l'utilisateur veut un fichier », `render_report`, `strip_unproven_urls` sont **propres à FileStudio**. | `agent_engine.py` (non modifié) |
| Forge exécute déjà un test local de backend sur **son propre serveur** (`unshare`) et vérifie/répare les projets avec l'IA. | `backend_sandbox.py`, `forge_verifier.verify_and_repair(files, brief, ask_ai, report=…, …)`, appelé dans `forge_engine._produce_project` |
| Les modèles envoient parfois `files` en chaîne JSON ou en dict ; Forge normalise déjà. | `chat_tools_handlers._coerce_files` (le même comportement est repris dans l'adaptateur, sans dépendance) |

**Choix retenus :** l'adaptateur suit exactement le patron de `filestudio_tools.py` (même forme, mêmes conventions de retour, mêmes en-têtes) mais reste **indépendant** : autre module, autre jeton, autres variables, préfixe `code_`.
`backend_sandbox.py` n'est ni remplacé ni modifié : il continue de servir `_backend_check`. Le nouveau service ajoute une exécution **hors du serveur de Forge**, avec tests, rapports et boucle de correction.

## 2. Fichiers livrés côté Forge

| Fichier | Rôle |
|---|---|
| `forge_adapter/code_execution_tools.py` → à copier à la **racine** de MindusAI | client HTTP (authentification, délais, reprise contrôlée), 9 outils (`code_analyze`, `code_execute`, `code_install_dependencies`, `code_run_tests`, `code_fix_errors`, `code_preview`, `code_get_report`, `code_cleanup` + `code_validate`), mémoire de session par utilisateur, conversion des résultats en messages pour le modèle, `health()`, `diagnostics()`, `render_report()`, `validate_with_repair()` |
| `forge_adapter/patches/0001-chat_tools-register-code-execution.patch` | 3 ajouts dans `chat_tools.py` (liste d'outils, deux fonctions utilitaires, branche du répartiteur) |
| `forge_adapter/patches/0002-admin-code-execution-health.patch` | route admin `/code-execution/health` dans `admin_api_routes.py` |
| `forge_adapter/tests/test_code_execution_tools.py` → `tests/` de MindusAI | 31 tests contre un vrai service local |

Les patchs n'ajoutent que des lignes (aucune ligne existante n'est modifiée sauf la ligne de concaténation des outils, qui reçoit `+ _code_execution_tools()`). FileStudio n'est pas touché ; ses 23 tests existants donnent le même résultat avant et après les patchs.

## 3. Procédure

```bash
# 1. dans le dépôt MindusAI
cp /chemin/code-execution/forge_adapter/code_execution_tools.py .
patch -p1 < /chemin/code-execution/forge_adapter/patches/0001-chat_tools-register-code-execution.patch
patch -p1 < /chemin/code-execution/forge_adapter/patches/0002-admin-code-execution-health.patch
cp /chemin/code-execution/forge_adapter/tests/test_code_execution_tools.py tests/   # facultatif
git diff --stat      # chat_tools.py, admin_api_routes.py, code_execution_tools.py

# 2. Render → Environment : variables de deploy/runner/forge.env.example
#    (CODE_EXECUTION_URL, CODE_EXECUTION_API_TOKEN = MINDUS_FORGE_API_TOKEN de la passerelle, …)

# 3. vérifier
curl -H "Authorization: Bearer <session admin>" https://<forge>/admin/api/code-execution/health        # état + runner
curl -H "Authorization: Bearer <session admin>" "https://<forge>/admin/api/code-execution/health?deep=1"  # nécessite CODE_EXECUTION_ADMIN_TOKEN
```

(Le blueprint `admin_api_bp` de Forge a pour préfixe `/admin/api` : la route est donc `/admin/api/code-execution/health`, comme `/admin/api/filestudio/health`.)
Tant que `CODE_EXECUTION_URL`/`CODE_EXECUTION_API_TOKEN` ne sont pas définis, `tools_definition()` renvoie `[]` : le modèle ne voit aucun outil `code_*` et rien ne change pour les utilisateurs.

**Retour arrière :** supprimer `code_execution_tools.py` et inverser les deux patchs (`patch -R -p1 < …`).

## 4. Ce que fait l'adaptateur

* **Authentification** : `Authorization: Bearer $CODE_EXECUTION_API_TOKEN`, `X-End-User: mindus-<id>`. Jamais d'envoi vers un hôte non https (sauf localhost avec `CODE_EXECUTION_ALLOW_HTTP=1`). Le jeton n'est ni journalisé ni renvoyé au modèle.
* **Délais** : connexion 8 s, lecture 240 s. **Reprise contrôlée** (1 par défaut) uniquement pour : erreur de connexion avant envoi, 429 `rate_limited`, 503 `busy` (rejets *avant* tout travail). **Jamais** après un délai de lecture (l'exécution a peut-être eu lieu : le résultat est déclaré « INCONNU », pas réessayé). `infrastructure_unavailable` n'est pas répété.
* **Sessions** : l'identifiant renvoyé est mémorisé par utilisateur pendant 25 min ; un appel sans `files` ni `session_id` réutilise la dernière session. (Mémoire du processus : avec plusieurs workers Forge, le modèle doit repasser `session_id`.)
* **Messages pour le modèle** : erreurs traduites en codes stables (`AUTH`, `INFRASTRUCTURE_UNAVAILABLE`, `BLOCKED_BY_SECURITY`, `SESSION_EXPIRED`, `BUDGET_EXCEEDED`, `QUOTA_EXCEEDED`, `BUSY`, `TIMEOUT`, `UNAVAILABLE`, `INVALID`…) avec une phrase explicite ; sorties tronquées à 3000 caractères ; `code_validate` ajoute `validated` et un `verdict` sans ambiguïté (« NON VALIDÉ : … Ne présente pas ce projet comme fonctionnel. »).
* **Vérité** : `capabilities_notice()` (à ajouter au prompt système si vous le souhaitez) et `render_report(history_calls, lang)` écrivent le compte rendu **à partir des résultats réels** des outils, comme `filestudio_tools.render_report`.
* **Panne** : si le service ou le runner est indisponible, le résultat dit « le code N'A PAS été vérifié ».

## 5. Utilisation dans la génération de projets (facultatif — non appliqué automatiquement)

`validate_with_repair(files, brief, ask_ai, user_id, …)` a la **même forme** que `forge_verifier.verify_and_repair` : mêmes `ask_ai(messages, require)` et `report(clé, état, détail)`, retour `{'files','passed','blocking','warnings','rounds','fixed','message', …}`, ne lève jamais.
Elle valide, demande à l'IA de corriger d'après le rapport d'erreurs (réponse JSON `{"files":[…fichiers modifiés…]}`), applique, revalide, dans la limite `CODE_EXECUTION_MAX_FIXES` / `CODE_EXECUTION_BUDGET_S`, puis nettoie la session.

Je n'ai pas branché cet appel dans `forge_engine.py` : il change le comportement de génération de **tous** les projets et doit être activé délibérément. Point d'insertion identifié — après l'étape 3 (`forge_verifier`, ligne ~1514 de `_produce_project`), avant `_backend_check` :

```python
# forge_engine.py — dans _produce_project, après le bloc « 3. tests de bout en bout »
if passed and not gen.get('fallback'):
    try:
        import code_execution_tools as cet
        if cet.is_configured() and os.environ.get('FORGE_USE_CODE_EXECUTION', '0') == '1':
            forge_jobs.set_phase(task_id, 'verifying', 'Running your code in a secure sandbox')
            cres = cet.validate_with_repair(files, user_prompt, self.make_ask_ai(model_id), user_id, report=report)
            files = cres['files']
            if not cres['passed'] and cres['status'] not in ('infrastructure_unavailable',):
                passed, message = False, cres['message']
    except Exception as e:      # le service ne doit JAMAIS bloquer une tâche
        logger.error(f"Code Execution (ignoré): {e}", exc_info=True)
```

À adapter : `_produce_project` ne reçoit pas l'identifiant de l'utilisateur — il faut le transmettre depuis l'appelant ou le lire depuis la tâche (je n'ai pas inventé de fonction pour cela). Pour les projets **web statiques**, `validate_with_repair` valide l'analyse (références HTML/CSS) et ne peut pas « exécuter » : le statut reste `analysis_passed`.

## 6. Coexistence avec FileStudio

| | FileStudio | Code Execution |
|---|---|---|
| Module Forge | `filestudio_tools.py` | `code_execution_tools.py` |
| Préfixe d'outils | `fs_` | `code_` (aucun nom commun ; vérifié par test avec le vrai `filestudio_tools`) |
| Variables | `FILESTUDIO_*` | `CODE_EXECUTION_*` (aucune lecture de `FILESTUDIO_*`, vérifié par test) |
| Jeton | `FILESTUDIO_API_TOKEN` | `CODE_EXECUTION_API_TOKEN` (clé distincte) |
| Service | Space FileStudio | Space Code Execution + runner |
| Fichiers | stockés par FileStudio | jamais partagés : les programmes exécutés n'ont accès ni aux fichiers ni aux secrets de FileStudio |

Les deux jeux d'outils sont exposés simultanément au modèle (`fs_*` et `code_*`) ; la liste ci-dessus a été obtenue en important le `chat_tools` patché.
