# Adaptateur Mindus Forge

* `code_execution_tools.py` — module à copier à la **racine** du dépôt MindusAI (même place que `filestudio_tools.py`).
* `patches/` — deux patchs à appliquer avec `patch -p1` depuis la racine de MindusAI (`chat_tools.py`, `admin_api_routes.py`). Ils ont été générés par comparaison avec l'archive `MindusAI-main.zip` fournie, et vérifiés (`patch --dry-run`, compilation, tests FileStudio inchangés, import de `chat_tools` exposant `fs_*` et `code_*`).
* `tests/test_code_execution_tools.py` — tests de l'adaptateur contre un vrai service local ; à copier dans `tests/` de MindusAI ou à lancer ici : `python -m unittest forge_adapter.tests.test_code_execution_tools`.

Procédure complète : `../INTEGRATION_MINDUS.md`.
