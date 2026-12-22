"""Runners (distant, service runner), aperçu sécurisé, observabilité. Le chemin « passerelle → service runner → exécution » est testé
de bout en bout sur la machine locale ; le backend Docker lui-même n'est PAS exécutable ici (voir test_security.DockerRunnerContract)."""
import base64
import json
import threading
import time
import unittest

from werkzeug.serving import make_server

from mindus_code_execution import config
from mindus_code_execution.runners.base import AVAILABLE, RunSpec
from mindus_code_execution.runners.namespace import NamespaceRunner
from mindus_code_execution.runners.remote import RemoteRunner
from runner_service.app import create_runner_app
from tests.fakes import FakeRunner
from tests.helpers import ADMIN, H, HA, RUNNER_OK, f, make_app, needs_runner, result

RTOKEN = "runner-token-0123456789abcdef0123"


class RunnerServer:
    def __init__(self, token=RTOKEN, runner=None, backend_dev=True):
        st = config.load_settings({"RUNNER_API_TOKEN": token, "LOG_LEVEL": "CRITICAL"})
        self.runner = runner or NamespaceRunner(st)
        self.app = create_runner_app(st, self.runner)
        self.srv = make_server("127.0.0.1", 0, self.app, threaded=True)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@needs_runner
class RemoteRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = RunnerServer()

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def gw(self, **over):
        return make_app(RUNNER_BACKEND="remote", RUNNER_ENDPOINT=self.server.url, RUNNER_API_TOKEN=RTOKEN, **over)

    def test_full_path_gateway_to_runner_service(self):
        _, c, eng = self.gw()
        ready = c.get("/health/ready")
        self.assertEqual(ready.json["runner"]["state"], "available")
        self.assertEqual(ready.json["runner"]["isolation"], "namespace-dev")
        r = result(c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print('via runner service', 6*7)")]}))
        self.assertEqual((r["status"], r["stdout"].strip()), ("execution_passed", "via runner service 42"))
        self.assertTrue(r["isolation"].startswith("remote:"))
        t = result(c.post("/api/v1/tests/run", headers=H, json={"files": [f("a.py", "def a(): return 1"), f("tests/test_a.py",
                   "import unittest, a\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(a.a(), 1)\n")], "framework": "unittest"}))
        self.assertEqual(t["status"], "tests_passed")

    def test_timeouts_and_failures_travel_through_the_service(self):
        _, c, _ = self.gw()
        r = result(c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "while True: pass")], "timeout": 2}))
        self.assertEqual((r["failure_kind"], r["timed_out"]), ("timeout", True))
        r = result(c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "raise SystemExit(3)")]}))
        self.assertEqual((r["status"], r["exit_code"]), ("failed", 3))

    def test_wrong_token_is_reported_as_misconfigured(self):
        _, c, _ = make_app(RUNNER_BACKEND="remote", RUNNER_ENDPOINT=self.server.url, RUNNER_API_TOKEN="x" * 30)
        ready = c.get("/health/ready")
        self.assertEqual(ready.json["runner"]["state"], "misconfigured")
        self.assertIn("RUNNER_API_TOKEN", ready.json["runner"]["detail"])
        r = c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")]})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (503, "infrastructure_unavailable"))

    def test_unreachable_runner_is_unavailable(self):
        _, c, _ = make_app(RUNNER_BACKEND="remote", RUNNER_ENDPOINT="http://127.0.0.1:9", RUNNER_API_TOKEN=RTOKEN)
        self.assertEqual(c.get("/health/ready").json["runner"]["state"], "unavailable")
        self.assertEqual(c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")]}).status_code, 503)

    def test_wrong_endpoint_is_misconfigured(self):
        gw, _, _ = make_app()
        other = make_server("127.0.0.1", 0, gw, threaded=True)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        try:
            _, c, _ = make_app(RUNNER_BACKEND="remote", RUNNER_ENDPOINT=f"http://127.0.0.1:{other.server_port}", RUNNER_API_TOKEN=RTOKEN)
            self.assertEqual(c.get("/health/ready").json["runner"]["state"], "misconfigured")
        finally:
            other.shutdown()

    def test_production_rejects_non_production_grade_remote_runner(self):
        _, c, _ = make_app(APP_ENV="production", MINDUS_FORGE_API_TOKEN="p" * 32, ADMIN_API_KEYS="a:" + "a" * 32, RUNNER_BACKEND="remote",
                           RUNNER_ENDPOINT=self.server.url, RUNNER_API_TOKEN=RTOKEN)
        ready = c.get("/health/ready")
        self.assertEqual(ready.json["runner"]["state"], "misconfigured")      # https exigé en production, et runner « namespace-dev » refusé

    def test_runner_not_https_blocked_in_production(self):
        st = config.load_settings({"APP_ENV": "production", "RUNNER_BACKEND": "remote", "RUNNER_ENDPOINT": "http://runner.example", "RUNNER_API_TOKEN": RTOKEN,
                                   "MINDUS_FORGE_API_TOKEN": "p" * 32})
        self.assertIn("RUNNER_ENDPOINT_NOT_HTTPS", [p["code"] for p in st.blocking_problems("runner")])

    def test_cleanup_reaches_runner(self):
        _, c, _ = self.gw()
        sid = result(c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")]}))["session_id"]
        self.assertEqual(c.delete(f"/api/v1/sessions/{sid}", headers=H).status_code, 200)


@needs_runner
class RunnerServiceHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = RunnerServer()
        cls.c = cls.server.app.test_client()
        cls.auth = {"Authorization": f"Bearer {RTOKEN}"}

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def body(self, tar=None, **spec):
        from mindus_code_execution.security import Project
        base = {"run_id": "r1", "session_id": "ses_abcdefgh12", "runtime": "python", "argv": ["python3", "-c", "print(1)"], "timeout_s": 5}
        base.update(spec)
        return {"spec": base, "files_tar_b64": base64.b64encode(tar if tar is not None else Project({}).to_tar()).decode()}

    def test_auth_required_everywhere(self):
        self.assertEqual(self.c.get("/runner/v1/health").status_code, 401)
        self.assertEqual(self.c.post("/runner/v1/run", json=self.body()).status_code, 401)
        self.assertEqual(self.c.post("/runner/v1/cleanup", json={"session_id": "ses_abcdefgh12"}).status_code, 401)
        self.assertEqual(self.c.get("/runner/v1/health", headers={"Authorization": "Bearer nope"}).status_code, 401)
        self.assertEqual(self.c.get("/healthz").status_code, 200)

    def test_valid_run(self):
        r = self.c.post("/runner/v1/run", headers=self.auth, json=self.body())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json["result"]["stdout"].strip(), "1")

    def test_malicious_archive_rejected(self):
        import io
        import tarfile
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w") as t:
            ti = tarfile.TarInfo("link"); ti.type = tarfile.SYMTYPE; ti.linkname = "/etc/passwd"; t.addfile(ti)
        r = self.c.post("/runner/v1/run", headers=self.auth, json=self.body(tar=b.getvalue()))
        self.assertEqual(r.status_code, 400)

    def test_forbidden_env_and_unknown_fields_rejected(self):
        self.assertEqual(self.c.post("/runner/v1/run", headers=self.auth, json=self.body(env={"LD_PRELOAD": "/x"})).status_code, 422)
        self.assertEqual(self.c.post("/runner/v1/run", headers=self.auth, json=self.body(privileged=True)).status_code, 400)
        self.assertEqual(self.c.post("/runner/v1/run", headers=self.auth, json=self.body(runtime="ruby")).status_code, 400)

    def test_runner_applies_its_own_caps_not_the_gateways(self):
        import os
        os.environ["RUNNER_MAX_TIMEOUT"] = "2"
        try:
            st = config.load_settings({"RUNNER_API_TOKEN": RTOKEN, "LOG_LEVEL": "CRITICAL"})
            app = create_runner_app(st, NamespaceRunner(st))
        finally:
            os.environ.pop("RUNNER_MAX_TIMEOUT")
        t = time.time()
        r = app.test_client().post("/runner/v1/run", headers=self.auth, json=self.body(argv=["python3", "-c", "while True: pass"], timeout_s=3000))
        self.assertTrue(r.json["result"]["timed_out"])
        self.assertLess(time.time() - t, 8)

    def test_no_token_configured_refuses_everything(self):
        st = config.load_settings({"LOG_LEVEL": "CRITICAL"})
        app = create_runner_app(st, FakeRunner())
        self.assertEqual(app.test_client().get("/runner/v1/health", headers={"Authorization": "Bearer "}).status_code, 401)


class RemoteProductionGrade(unittest.TestCase):
    """Un runner distant qui annonce une isolation de développement est refusé en production, même s'il répond « available »."""

    def _health(self, payload, env="production"):
        from unittest import mock
        st = config.load_settings({"APP_ENV": env, "RUNNER_BACKEND": "remote", "RUNNER_ENDPOINT": "https://runner.example", "RUNNER_API_TOKEN": RTOKEN,
                                   "MINDUS_FORGE_API_TOKEN": "p" * 32})
        r = RemoteRunner(st)
        resp = mock.Mock(status_code=200)
        resp.json.return_value = payload
        with mock.patch.object(r._session, "get", return_value=resp):
            return r.health()

    def test_dev_isolation_refused_in_production(self):
        h = self._health({"state": "available", "isolation": "namespace-dev", "production_grade": False, "languages": ["python"]})
        self.assertEqual(h.state, "misconfigured")
        self.assertIn("niveau production", h.detail)

    def test_container_isolation_accepted_in_production(self):
        h = self._health({"state": "available", "isolation": "container-gvisor", "production_grade": True, "languages": ["python"]})
        self.assertEqual((h.state, h.isolation), ("available", "container-gvisor"))

    def test_dev_isolation_tolerated_in_development(self):
        h = self._health({"state": "available", "isolation": "namespace-dev", "production_grade": False, "languages": ["python"]}, env="development")
        self.assertEqual(h.state, "available")


class PreviewTests(unittest.TestCase):
    HTML = '<!doctype html><title>Demo</title><link rel="stylesheet" href="style.css"><h1 id="t">Hi</h1><script src="app.js"></script><img src="logo.png">'

    def setUp(self):
        self.app, self.c, self.eng = make_app(runner=FakeRunner(), PUBLIC_URL="https://ce.example")

    def make(self, files=None):
        files = files or [f("index.html", self.HTML), f("style.css", "h1{color:red}"), f("app.js", "document.title='x'")]
        return result(self.c.post("/api/v1/preview", headers=H, json={"files": files}), 201)

    def test_preview_served_with_strict_csp(self):
        p = self.make()
        self.assertTrue(p["url"].startswith("https://ce.example/preview/"))
        path = p["url"].replace("https://ce.example", "")
        r = self.c.get(path)
        self.assertEqual(r.status_code, 200)
        csp = r.headers["Content-Security-Policy"]
        for needle in ("sandbox allow-scripts", "default-src 'none'", "connect-src 'none'", "form-action 'none'", "base-uri 'none'"):
            self.assertIn(needle, csp)
        self.assertNotIn("allow-same-origin", csp)
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.c.get(path.rsplit("/", 1)[0] + "/style.css").content_type, "text/css; charset=utf-8")
        self.assertEqual([i["check"] for i in p["issues"]], ["html.reference_missing"])      # logo.png absent : signalé

    def test_wrong_token_unknown_file_traversal_and_expiry(self):
        p = self.make()
        base = p["url"].replace("https://ce.example", "").rsplit("/", 1)[0]
        pid = base.split("/")[2]
        self.assertEqual(self.c.get(f"/preview/{pid}/wrongtoken/index.html").status_code, 404)
        self.assertEqual(self.c.get(base + "/secret.txt").status_code, 404)
        self.assertIn(self.c.get(base + "/..%2f..%2fetc/passwd").status_code, (400, 404))
        self.assertEqual(self.c.get(base + "/%2e%2e/index.html").status_code in (400, 404), True)
        self.eng.previews._items[pid]["expires"] = time.time() - 1
        self.assertEqual(self.c.get(base + "/index.html").status_code, 404)

    def test_preview_needs_auth_to_create_and_dies_with_session(self):
        self.assertEqual(self.c.post("/api/v1/preview", json={"files": [f("index.html", "x")]}).status_code, 401)
        p = self.make()
        path = p["url"].replace("https://ce.example", "")
        self.assertEqual(self.c.get(path).status_code, 200)
        self.c.delete(f"/api/v1/sessions/{p['session_id']}", headers=H)
        self.assertEqual(self.c.get(path).status_code, 404)

    def test_server_applications_are_not_previewed_and_say_why(self):
        r = self.c.post("/api/v1/preview", headers=H, json={"files": [f("app.py", "print(1)")]})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (422, "unsupported_operation"))
        self.assertIn("code_execute", r.json["error"]["message"])

    def test_preview_does_not_expose_internal_filesystem(self):
        p = self.make()
        base = p["url"].replace("https://ce.example", "").rsplit("/", 1)[0]
        for probe in ("/etc/passwd", "/../../../etc/passwd", "/mindus_code_execution/config.py", "/app.py"):
            r = self.c.get(base + probe)
            self.assertNotIn(b"root:", r.data)
            self.assertNotIn(b"Settings", r.data)


class Observability(unittest.TestCase):
    def test_admin_health_and_metrics(self):
        _, c, _ = make_app(runner=FakeRunner())
        result(c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "x=1")]}))
        c.get("/api/v1/capabilities", headers={"Authorization": "Bearer bad-bad-bad-bad"})
        a = result(c.get("/api/v1/admin/health", headers=HA))
        self.assertEqual(a["api"], "ok")
        self.assertTrue(a["authentication"]["operational"])
        self.assertEqual(a["runner"]["state"], "available")
        self.assertIn("python", a["languages_available"])
        self.assertEqual(a["statistics"]["runs"], 1)
        self.assertEqual(a["statistics"]["counters"]["auth_failures"], 1)
        self.assertEqual(a["capacity"]["sessions"]["active"], 1)
        self.assertIn("auth_failure", a["security_events"])
        self.assertEqual(a["version"], "1.0.0")
        self.assertNotIn(ADMIN, json.dumps(a))

    def test_runner_states_are_never_faked(self):
        for state in ("unavailable", "misconfigured"):
            _, c, _ = make_app(runner=FakeRunner(state=state))
            r = c.get("/health/ready")
            self.assertEqual((r.status_code, r.json["runner"]["state"], r.json["ready"]), (503, state, False))
        _, c, _ = make_app(runner=FakeRunner())
        self.assertEqual(c.get("/health/ready").status_code, 200)
        _, c, _ = make_app(runner=FakeRunner(state="starting"))
        self.assertEqual(c.get("/health/ready").json["runner"]["state"], "starting")


if __name__ == "__main__":
    unittest.main()
