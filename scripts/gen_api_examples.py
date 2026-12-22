"""Génère les exemples JSON de API.md à partir de VRAIES réponses du service (runner namespace de développement)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.helpers import H, HA, f, make_app  # noqa: E402


def short(o, depth=0):
    if isinstance(o, str):
        return o if len(o) <= 160 else o[:157] + "…"
    if isinstance(o, list):
        items = [short(x, depth + 1) for x in o[:3]]
        return items + (["…"] if len(o) > 3 else [])
    if isinstance(o, dict):
        return {k: short(v, depth + 1) for k, v in o.items()}
    if isinstance(o, float):
        return round(o, 3)
    return o


app, c, eng = make_app(PUBLIC_URL="https://code-execution.example.hf.space")
ex = {}


def call(name, method, path, payload=None, headers=H, drop=()):
    r = getattr(c, method)(path, headers=headers, **({"json": payload} if payload is not None else {}))
    body = r.json
    for k in drop:
        body.get("result", {}).pop(k, None)
    ex[name] = {"status": r.status_code, "request": payload, "response": short(body)}
    return body


BAD = [f("main.py", "import requests\nimport util\nprint(util.compute(2))\n"), f("util.py", "def compute(x):\n    return x * undefined_factor\n")]
ex["health"] = {"status": 200, "response": c.get("/health").json}
ex["ready"] = {"status": 200, "response": short(c.get("/health/ready").json)}
call("capabilities", "get", "/api/v1/capabilities", drop=("limits", "network", "workflow"))
call("analyze", "post", "/api/v1/analyze", {"files": BAD, "entrypoint": "main.py"}, drop=("structure", "dependencies"))
call("execute_ok", "post", "/api/v1/execute", {"files": [f("main.py", "import sys\nprint('bonjour', sys.argv[1:])")], "args": ["forge"], "timeout": 5})
sid_bad = call("execute_fail", "post", "/api/v1/execute", {"files": [f("main.py", "d = {}\nprint(d['k'])\n")]})["result"]["session_id"]
call("install_skipped", "post", "/api/v1/dependencies/install", {"files": [f("requirements.txt", "requests==2.32.3\n"), f("main.py", "x=1")]})
call("install_blocked", "post", "/api/v1/dependencies/install", {"files": [f("requirements.txt", "git+https://evil.example/x.git\n"), f("main.py", "x=1")]})
call("tests_failed", "post", "/api/v1/tests/run", {"framework": "unittest", "files": [f("calc.py", "def add(a, b):\n    return a + b\n"), f("tests/test_calc.py",
     "import unittest\nfrom calc import add\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(add(1, 2), 3)\n    def test_bad(self): self.assertEqual(add(1, 2), 4)\n")]},
     drop=("cases", "stdout"))
v = call("validate", "post", "/api/v1/validate", {"files": BAD[1:] + [f("main.py", "import util\nprint(util.compute(2))\n")]}, drop=("analysis",))
sid = v["result"]["session_id"]
ex["errors_analyze"] = {"status": 200, "request": {"session_id": sid}, "response": short(c.post("/api/v1/errors/analyze", headers=H, json={"session_id": sid}).json)}
ex["put_files"] = {"status": 200, "request": {"files": [{"path": "util.py", "content": "def compute(x):\n    return x * 21\n"}], "rerun": True},
                   "response": short(c.put(f"/api/v1/sessions/{sid}/files", headers=H, json={"files": [f("util.py", "def compute(x):\n    return x * 21\n")], "rerun": True}).json)}
rep = c.get(f"/api/v1/sessions/{sid}/report", headers=H).json
for k in ("logs", "timeline", "tests", "dependencies", "files"):
    rep["result"].pop(k, None)
ex["report"] = {"status": 200, "response": short(rep)}
ex["session"] = {"status": 200, "response": short(c.get(f"/api/v1/sessions/{sid}", headers=H).json)}
ex["cleanup"] = {"status": 200, "response": short(c.delete(f"/api/v1/sessions/{sid}", headers=H).json)}
ex["preview"] = {"status": 201, "request": {"files": [{"path": "index.html", "content": "<!doctype html><title>Démo</title><h1>Bonjour</h1>"}]},
                 "response": short(c.post("/api/v1/preview", headers=H, json={"files": [f("index.html", "<!doctype html><title>Démo</title><h1>Bonjour</h1>")]}).json)}
ex["err_401"] = {"status": 401, "response": c.get("/api/v1/capabilities").json}
ex["err_400"] = {"status": 400, "response": c.post("/api/v1/execute", headers=H, json={"files": [f("a.py", "x")], "bogus": 1}).json}
ex["err_404"] = {"status": 404, "response": c.get("/api/v1/sessions/ses_doesnotexist00", headers=H).json}
_, c2, _ = make_app(RUNNER_BACKEND="none")
ex["err_503"] = {"status": 503, "response": c2.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")]}).json}
ex["admin"] = {"status": 200, "response": short(c.get("/api/v1/admin/health", headers=HA).json)}
for k, v in ex.items():
    resp = v["response"]
    if isinstance(resp, dict) and "request_id" in resp:
        resp["request_id"] = "3f9c1a7e5b2d4c60"
json.dump(ex, open(os.path.join(os.path.dirname(__file__), "api_examples.json"), "w"), ensure_ascii=False, indent=1)
print("exemples générés :", len(ex))
