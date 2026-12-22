"""A. API : santé, authentification, paramètres invalides, sessions inexistantes, erreurs serveur."""
import json
import logging
import unittest
from unittest import mock

from tests.helpers import ADMIN, H, HA, KEY, f, make_app, needs_runner, result


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.c, cls.engine = make_app()

    def test_health_and_liveness_alias(self):
        for p in ("/health", "/healthz"):
            r = self.c.get(p)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json["status"], "ok")

    def test_readiness_reports_real_runner_state(self):
        r = self.c.get("/health/ready")
        self.assertIn(r.status_code, (200, 503))
        self.assertIn(r.json["runner"]["state"], ("available", "unavailable", "misconfigured", "starting"))
        self.assertEqual(r.json["ready"], r.status_code == 200)

    def test_valid_authentication_bearer_and_x_api_key(self):
        self.assertEqual(self.c.get("/api/v1/capabilities", headers=H).status_code, 200)
        self.assertEqual(self.c.get("/api/v1/capabilities", headers={"X-API-Key": KEY}).status_code, 200)

    def test_invalid_authentication(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Bearer {KEY}x"}, {"Authorization": KEY}):
            r = self.c.get("/api/v1/capabilities", headers=headers)
            self.assertEqual(r.status_code, 401, headers)
            self.assertEqual(r.json["error"]["code"], "unauthorized")
            self.assertIn("WWW-Authenticate", r.headers)

    def test_admin_routes_need_admin_key(self):
        self.assertEqual(self.c.get("/api/v1/admin/health", headers=H).status_code, 401)
        r = self.c.get("/api/v1/admin/health", headers=HA)
        self.assertEqual(r.status_code, 200)
        body = json.dumps(r.json)
        for secret in (KEY, ADMIN):
            self.assertNotIn(secret, body)                     # jamais de secret dans les rapports d'administration
        self.assertIn("runner", r.json["result"])
        self.assertEqual(r.json["result"]["configuration"]["network"]["direct_internet_from_sandbox"], False)

    def test_admin_disabled_without_admin_keys(self):
        _, c, _ = make_app(ADMIN_API_KEYS="")
        self.assertEqual(c.get("/api/v1/admin/health", headers=HA).status_code, 403)

    def test_invalid_parameters(self):
        cases = [({"files": [f("a.py", "x")], "bogus": 1}, "champ inconnu"), ({"files": "nope"}, "tableau"),
                 ({"files": [{"path": "a.py"}]}, "obligatoire"), ({"files": [f("a.py", "x")], "language": "cobol"}, "valeur attendue"),
                 ({"files": [f("a.py", "x")], "timeout": -3}, "entre"), ({"files": [f("a.py", "x")], "env": {"bad-name": "1"}}, "clé invalide")]
        for payload, expect in cases:
            r = self.c.post("/api/v1/execute", headers=H, json=payload)
            self.assertEqual(r.status_code, 400, payload)
            self.assertEqual(r.json["error"]["code"], "invalid_request")
            self.assertIn(expect, json.dumps(r.json["error"], ensure_ascii=False))

    def test_malformed_and_missing_body(self):
        r = self.c.post("/api/v1/analyze", headers=H, data="{not json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/v1/analyze", headers=H, json={})
        self.assertEqual(r.status_code, 400)           # ni files ni session_id

    def test_unknown_session_is_404(self):
        for method, path in (("get", "/api/v1/sessions/ses_doesnotexist00"), ("get", "/api/v1/sessions/ses_doesnotexist00/report"),
                             ("delete", "/api/v1/sessions/ses_doesnotexist00")):
            r = getattr(self.c, method)(path, headers=H)
            self.assertEqual(r.status_code, 404, path)
            self.assertEqual(r.json["error"]["code"], "not_found")
        self.assertEqual(self.c.get("/api/v1/sessions/..%2f..%2fetc", headers=H).status_code, 404)

    def test_unknown_route_and_method(self):
        self.assertEqual(self.c.get("/nope").status_code, 404)
        self.assertEqual(self.c.get("/api/v1/analyze", headers=H).status_code, 405)
        self.assertEqual(self.c.get("/nope").json["ok"], False)

    def test_server_error_is_generic_and_logged(self):
        with mock.patch.object(self.engine, "analyze", side_effect=RuntimeError("secret-path /srv/x")):
            r = self.c.post("/api/v1/analyze", headers=H, json={"files": [f("a.py", "x=1")]})
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.json["error"]["code"], "internal_error")
        self.assertNotIn("secret-path", json.dumps(r.json))   # aucune fuite de détail interne

    def test_request_id_is_propagated_and_generated(self):
        r = self.c.get("/health", headers={"X-Request-Id": "forge-req-0001"})
        self.assertEqual(r.headers["X-Request-Id"], "forge-req-0001")
        r = self.c.get("/health", headers={"X-Request-Id": "bad id!"})
        self.assertRegex(r.headers["X-Request-Id"], r"^[0-9a-f]{16}$")
        r = self.c.get("/api/v1/capabilities", headers=H)
        self.assertEqual(r.json["request_id"], r.headers["X-Request-Id"])

    def test_payload_too_large(self):
        _, c, _ = make_app(MAX_PROJECT_SIZE_MB=1, MAX_FILE_SIZE_MB=1)
        big = "x" * (2 * 1024 * 1024)
        r = c.post("/api/v1/analyze", headers=H, json={"files": [f("a.py", big)]})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.json["error"]["code"], "payload_too_large")

    def test_rate_limit(self):
        _, c, _ = make_app(RATE_LIMIT_PER_MINUTE=3)
        codes = [c.get("/api/v1/capabilities", headers=H).status_code for _ in range(5)]
        self.assertEqual(codes[:3], [200, 200, 200])
        self.assertEqual(codes[3], 429)

    def test_openapi_and_swagger(self):
        spec = self.c.get("/openapi.json").json
        self.assertEqual(spec["openapi"], "3.0.3")
        for p in ("/api/v1/analyze", "/api/v1/execute", "/api/v1/tests/run", "/api/v1/dependencies/install", "/api/v1/sessions/{session_id}/report"):
            self.assertIn(p, spec["paths"])
        self.assertFalse(spec["components"]["schemas"]["ExecuteRequest"]["additionalProperties"])
        self.assertIn("swagger-ui", self.c.get("/docs").get_data(as_text=True))

    def test_capabilities_lists_tools_languages_limits(self):
        r = result(self.c.get("/api/v1/capabilities", headers=H))
        self.assertEqual(set(r["tools"]), {"code_analyze", "code_execute", "code_install_dependencies", "code_run_tests", "code_fix_errors",
                                           "code_preview", "code_get_report", "code_cleanup"})
        names = {l["name"] for l in r["languages"]}
        self.assertTrue({"python", "javascript", "typescript", "html", "css"} <= names)
        self.assertIn("partial_success", r["statuses"])
        self.assertIn("php", r["planned_languages"])

    def test_misconfigured_service_says_so(self):
        _, c, _ = make_app(MINDUS_FORGE_API_TOKEN="", ADMIN_API_KEYS="")
        r = c.get("/api/v1/capabilities", headers=H)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json["error"]["code"], "service_misconfigured")
        ready = c.get("/health/ready")
        self.assertEqual(ready.status_code, 503)
        self.assertIn("API_KEYS_MISSING", [p["code"] for p in ready.json["problems"]])

    def test_secrets_never_logged(self):
        records = []

        class Grab(logging.Handler):
            def emit(self, rec):
                from mindus_code_execution.logging_setup import JsonFormatter
                records.append(JsonFormatter().format(rec))
        h = Grab()
        logging.getLogger().addHandler(h)
        try:
            self.c.get("/api/v1/capabilities", headers={"Authorization": f"Bearer {KEY}"})
            self.c.get("/api/v1/capabilities", headers={"Authorization": "Bearer wrong-key-123456789"})
            logging.getLogger("mce.test").warning("token=%s Authorization: Bearer %s", KEY, KEY)
        finally:
            logging.getLogger().removeHandler(h)
        blob = "\n".join(records)
        self.assertNotIn(KEY, blob)

    @needs_runner
    def test_end_to_end_execute_over_http(self):
        r = result(self.c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(6*7)")]}))
        self.assertEqual(r["status"], "execution_passed")
        self.assertEqual(r["stdout"].strip(), "42")
        self.assertEqual(r["exit_code"], 0)
        self.assertIsNotNone(r["session_id"])


if __name__ == "__main__":
    unittest.main()
