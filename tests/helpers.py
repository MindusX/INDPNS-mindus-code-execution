"""Utilitaires de test. Les tests d'exécution utilisent le runner « namespace » (développement) quand il est disponible ;
sinon ils sont marqués SKIPPED (jamais « réussis » sans avoir tourné)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mindus_code_execution import config  # noqa: E402
from mindus_code_execution.gateway.app import create_app  # noqa: E402
from mindus_code_execution.runners.namespace import NamespaceRunner  # noqa: E402

KEY = "test-forge-key-0123456789abcdef"
ADMIN = "admin-key-0123456789abcdef0123"
H = {"Authorization": f"Bearer {KEY}", "X-End-User": "u1"}
HA = {"Authorization": f"Bearer {ADMIN}"}

_probe = NamespaceRunner().health()
RUNNER_OK = _probe.available
RUNNER_WHY = _probe.detail
needs_runner = unittest.skipUnless(RUNNER_OK, f"runner namespace indisponible : {RUNNER_WHY}")
HAS_TSC = RUNNER_OK and "typescript" in _probe.languages
needs_tsc = unittest.skipUnless(HAS_TSC, "tsc indisponible dans le runner")
HAS_NODE = RUNNER_OK and "javascript" in _probe.languages
needs_node = unittest.skipUnless(HAS_NODE, "node indisponible dans le runner")


def env(**over):
    base = {"APP_ENV": "development", "RUNNER_BACKEND": "namespace", "MINDUS_FORGE_API_TOKEN": KEY, "ADMIN_API_KEYS": f"adm:{ADMIN}",
            "LOG_LEVEL": "CRITICAL", "RATE_LIMIT_PER_MINUTE": "100000", "MAX_SESSIONS_PER_USER": "1000", "MAX_CONCURRENT_SESSIONS": "1000", "EXECUTION_TIMEOUT": "5", "MAX_EXECUTION_TIMEOUT": "20"}
    base.update({k: str(v) for k, v in over.items()})
    return base


def make_app(runner=None, **over):
    st = config.load_settings(env(**over))
    app = create_app(st, runner=runner, start_janitor=False)
    return app, app.test_client(), app.extensions["mce"]["engine"]


def f(path, content, encoding="utf-8"):
    return {"path": path, "content": content, "encoding": encoding}


def result(resp, status=200):
    assert resp.status_code == status, f"HTTP {resp.status_code} : {resp.get_data(as_text=True)[:600]}"
    return resp.json["result"] if resp.json.get("ok") else resp.json
