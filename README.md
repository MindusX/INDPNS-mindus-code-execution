---
title: Mindus Code Execution
emoji: 🧪
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
short_description: Run, test and validate code for Mindus Forge (API gateway)
---

# Mindus Code Execution v1

A standalone service that lets **Mindus Forge** (an AI that writes code) *run, test and validate* that code before presenting it to a user:
generate → analyze → install allowed dependencies → execute → run tests → return a precise report → let the AI fix → re-test (bounded).
It never claims a project works unless the mandatory checks really passed on the current version of the code.

> French documentation: **[LISEZMOI.md](LISEZMOI.md)**. This file is the English overview.

## How it is built

```
Mindus Forge ──HTTPS──▶ API Gateway (Hugging Face Space) ──HTTPS──▶ Runner service (dedicated machine) ──▶ one fresh hardened container per run
                         validates · authenticates · quotas          its own hard caps                      no network · read-only · non-root
                         NEVER runs user code                        Docker (+ gVisor recommended)           pids / memory / cpu / disk limited
```

| Component | Where |
|---|---|
| API Gateway (Flask, strict validation, OpenAPI/Swagger, structured logs) | `mindus_code_execution/gateway/` |
| Execution Manager (sessions, quotas, budgets, workflow) | `engine.py`, `sessions.py`, `results.py` |
| Language runtimes (Python, JavaScript/Node, TypeScript; HTML/CSS analysis & preview) | `languages.py`, `images/` |
| Testing engine (pytest, unittest, Jest, Vitest, node:test, custom) and error extraction | `testing_engine.py`, `error_extract.py`, `analysis.py` |
| Security manager (paths, env, archives, events) and runners (`docker`, `remote`, `namespace`) | `security.py`, `runners/`, `runner_service/` |
| Forge adapter (HTTP client, 9 tools, repair loop) + wiring patches | `forge_adapter/` |

## The eight tools (+ `code_validate`)

`code_analyze` · `code_execute` · `code_install_dependencies` · `code_run_tests` · `code_fix_errors` (builds an error report — **it never claims to fix anything**; the Forge model writes the fix) · `code_preview` · `code_get_report` · `code_cleanup`.
Result statuses: `analysis_passed`, `execution_passed`, `tests_passed`, `partial_success`, `failed`, `blocked_by_security`, `infrastructure_unavailable`.

## Quick start (development)

```bash
pip install -r requirements.txt
# the 'namespace' runner is for development/tests ONLY (Linux, root); production refuses it
APP_ENV=development RUNNER_BACKEND=namespace MINDUS_FORGE_API_TOKEN=dev-key-0123456789abcdef python app.py
curl -s localhost:7860/health/ready
curl -s localhost:7860/api/v1/execute -H "Authorization: Bearer dev-key-0123456789abcdef" -H "Content-Type: application/json" \
     -d '{"files":[{"path":"main.py","content":"print(6*7)"}]}'
```
Swagger UI: `/docs` · OpenAPI: `/openapi.json`. Tests: `python scripts/run_all_tests.py` (see [TESTING.md](TESTING.md)).

## Honest status of this release

* Verified by real execution here: gateway, validation, sessions/quotas, Python/JavaScript/TypeScript execution and tests (unittest, `node --test`), dependency installation (pip, from a local mirror), remote runner path, preview, Forge adapter against a live service — see [TEST_REPORT.md](TEST_REPORT.md).
* **Not** executed here: the Docker runner against a real Docker daemon (its command is verified; `tests/test_docker_live.py` proves it on *your* machine), the Dockerfiles/images, gunicorn, a real Hugging Face Space, pytest/Jest/Vitest (their parsers are tested on documented-format fixtures).
* A shared-kernel container is not a perfect boundary: use gVisor/Kata/microVM for hostile multi-tenant code. See [SECURITY.md](SECURITY.md) for threats, protections, limits and the pre-production checklist.

## Documentation

[LISEZMOI.md](LISEZMOI.md) (FR, complete) · [API.md](API.md) · [SECURITY.md](SECURITY.md) · [DEPLOY_HUGGINGFACE.md](DEPLOY_HUGGINGFACE.md) · [INTEGRATION_MINDUS.md](INTEGRATION_MINDUS.md) · [ENVIRONMENT.md](ENVIRONMENT.md) · [TESTING.md](TESTING.md) · [TROUBLESHOOTING.md](TROUBLESHOOTING.md)

License: to be defined by the repository owner.
