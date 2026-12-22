"""Spécification OpenAPI 3.0 générée à partir des MÊMES schémas que la validation (aucune dérive possible)."""
from __future__ import annotations

from . import schemas as S
from .version import API_VERSION, __version__

ERR = {"type": "object", "properties": {"ok": {"type": "boolean", "enum": [False]}, "request_id": {"type": "string"},
                                          "error": {"type": "object", "properties": {"code": {"type": "string"}, "message": {"type": "string"},
                                                                                      "details": {"type": "array", "items": {"type": "object"}}}}}}
OK = {"type": "object", "properties": {"ok": {"type": "boolean", "enum": [True]}, "request_id": {"type": "string"}, "result": {"type": "object"}}}


def _post(summary, tool, schema_name, desc, admin=False, method="post"):
    op = {"summary": summary, "description": desc, "tags": [tool or "service"], "operationId": summary.lower().replace(" ", "_"),
          "security": [{"ApiKey": []}],
          "responses": {"200": {"description": "Succès", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Ok"}}}},
                        **{c: {"description": d, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
                           for c, d in (("400", "Requête invalide"), ("401", "Clé API absente ou invalide"), ("404", "Session introuvable ou expirée"),
                                        ("413", "Projet trop volumineux"), ("422", "Bloqué par la sécurité / opération non prise en charge"),
                                        ("429", "Limite, quota ou budget atteint"), ("503", "Infrastructure d'exécution indisponible"))}}}
    if schema_name:
        op["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema_name}"}}}}
    return op


def build_spec(public_url: str = "") -> dict:
    schemas = {n: getattr(S, n).openapi() for n in ("AnalyzeRequest", "ExecuteRequest", "InstallRequest", "TestsRequest", "ValidateRequest",
                                                      "ErrorsRequest", "PutFilesRequest", "PreviewRequest", "CleanupRequest")}
    schemas.update({"FileItem": S.FileItem.openapi(), "Error": ERR, "Ok": OK})
    sid = {"name": "session_id", "in": "path", "required": True, "schema": {"type": "string"}}
    admin_param = {"name": "X-End-User", "in": "header", "required": False, "schema": {"type": "string"},
                   "description": "Identifiant de l'utilisateur final côté Forge (isolation des sessions entre utilisateurs)."}
    paths = {
        "/health": {"get": {"summary": "Liveness", "tags": ["service"], "security": [], "responses": {"200": {"description": "Le processus répond"}}}},
        "/health/ready": {"get": {"summary": "Readiness (runner réellement disponible ?)", "tags": ["service"], "security": [],
                                   "responses": {"200": {"description": "Prêt"}, "503": {"description": "Non prêt : état du runner et problèmes de configuration"}}}},
        "/api/v1/capabilities": {"get": _post("Capabilities", "service", None, "Langages, limites, état du runner.")},
        "/api/v1/analyze": {"post": _post("Analyze", "code_analyze", "AnalyzeRequest", "Analyse statique (syntaxe, imports, dépendances, structure).")},
        "/api/v1/execute": {"post": _post("Execute", "code_execute", "ExecuteRequest", "Exécution dans un environnement isolé.")},
        "/api/v1/dependencies/install": {"post": _post("Install dependencies", "code_install_dependencies", "InstallRequest",
                                                         "Installation vérifiée des dépendances (proxy autorisé, sans scripts).")},
        "/api/v1/tests/run": {"post": _post("Run tests", "code_run_tests", "TestsRequest", "pytest, unittest, Jest, Vitest, node:test, commande personnalisée.")},
        "/api/v1/validate": {"post": _post("Validate", "workflow", "ValidateRequest", "Une tentative complète : analyse → exécution → tests → verdict.")},
        "/api/v1/errors/analyze": {"post": _post("Analyze errors", "code_fix_errors", "ErrorsRequest",
                                                  "Rapport d'erreurs structuré pour le modèle IA (ne corrige rien).")},
        "/api/v1/preview": {"post": _post("Preview", "code_preview", "PreviewRequest", "Aperçu statique sécurisé (HTML/CSS/JS).")},
        "/api/v1/cleanup": {"post": _post("Cleanup", "code_cleanup", "CleanupRequest", "Supprime sessions, fichiers et environnements.")},
        "/api/v1/sessions/{session_id}": {"parameters": [sid], "get": _post("Get session", "sessions", None, "État d'une session."),
                                           "delete": _post("Delete session", "code_cleanup", None, "Supprime la session et ses environnements.")},
        "/api/v1/sessions/{session_id}/files": {"parameters": [sid], "put": _post("Put files", "code_fix_errors", "PutFilesRequest",
                                                                                  "Applique les fichiers corrigés (nouvelle tentative) et relance éventuellement les contrôles.")},
        "/api/v1/sessions/{session_id}/report": {"parameters": [sid], "get": _post("Get report", "code_get_report", None, "Rapport complet de la session.")},
        "/api/v1/admin/health": {"get": {**_post("Admin health", "admin", None, "Santé détaillée (clé d'administration requise, aucun secret)."),
                                         "parameters": [admin_param]}},
    }
    return {"openapi": "3.0.3", "info": {"title": "Mindus Code Execution", "version": __version__,
                                          "description": "Service d'exécution, de test et de validation de code pour Mindus Forge. Le code utilisateur "
                                                         "n'est jamais exécuté dans cette API mais dans un runner isolé."},
            "servers": [{"url": public_url or "/"}], "paths": paths,
            "components": {"schemas": schemas, "securitySchemes": {"ApiKey": {"type": "http", "scheme": "bearer",
                                                                              "description": "Clé API (en-tête Authorization: Bearer … ou X-API-Key)."}}},
            "tags": [{"name": t} for t in ("code_analyze", "code_execute", "code_install_dependencies", "code_run_tests", "code_fix_errors",
                                           "code_preview", "code_get_report", "code_cleanup", "workflow", "sessions", "service", "admin")]}


SWAGGER_HTML = """<!doctype html><html lang="fr"><head><meta charset="utf-8"><title>Mindus Code Execution — API</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui.css"></head>
<body><div id="ui"></div>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui-bundle.js"></script>
<script>window.ui = SwaggerUIBundle({url: "/openapi.json", dom_id: "#ui", deepLinking: false});</script></body></html>"""
