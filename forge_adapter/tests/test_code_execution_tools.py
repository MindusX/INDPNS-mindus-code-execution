"""Tests de l'adaptateur Forge contre un VRAI service Mindus Code Execution (passerelle + runner namespace de développement) lancé en local.
Dans le dépôt de Forge, copier ce fichier dans tests/ et code_execution_tools.py à la racine."""
import http.server
import json
import logging
import os
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

import requests  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import code_execution_tools as cet  # noqa: E402
from tests.fakes import FakeRunner  # noqa: E402
from tests.helpers import KEY, f, make_app, needs_runner  # noqa: E402

GOOD = [{"path": "main.py", "content": "import util\nprint(util.compute(2))\n"}, {"path": "util.py", "content": "def compute(x):\n    return x * 21\n"}]
BAD = [{"path": "main.py", "content": "import util\nprint(util.compute(2))\n"}, {"path": "util.py", "content": "def compute(x):\n    return x * undefined_factor\n"}]


class Serve:
    def __init__(self, app):
        self.srv = make_server("127.0.0.1", 0, app, threaded=True)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def configure(url, token=KEY, **extra):
    env = {"CODE_EXECUTION_URL": url, "CODE_EXECUTION_API_TOKEN": token, "CODE_EXECUTION_ALLOW_HTTP": "1", "CODE_EXECUTION_RETRIES": "1",
           "CODE_EXECUTION_READ_TIMEOUT": "60", "CODE_EXECUTION_RATE_PER_MIN": "1000"}
    env.update(extra)
    return mock.patch.dict(os.environ, env)


class Definitions(unittest.TestCase):
    def test_not_configured_exposes_nothing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cet.tools_definition(), [])
            self.assertFalse(cet.is_configured())
            r = cet.execute("code_execute", {"files": GOOD}, 1)
            self.assertEqual((r["success"], r["code"]), (False, "NOT_CONFIGURED"))
            self.assertFalse(cet.health()["configured"])

    def test_https_required_http_only_for_localhost_with_flag(self):
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_URL": "http://evil.example", "CODE_EXECUTION_API_TOKEN": "t", "CODE_EXECUTION_ALLOW_HTTP": "1"}):
            self.assertFalse(cet.is_configured())
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_URL": "http://127.0.0.1:9", "CODE_EXECUTION_API_TOKEN": "t"}, clear=True):
            self.assertFalse(cet.is_configured())
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_URL": "https://ce.example", "CODE_EXECUTION_API_TOKEN": "t"}, clear=True):
            self.assertTrue(cet.is_configured())

    def test_schemas(self):
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_URL": "https://ce.example", "CODE_EXECUTION_API_TOKEN": "t"}, clear=True):
            defs = cet.tools_definition()
        names = [d["function"]["name"] for d in defs]
        self.assertEqual(set(names), cet.TOOL_NAMES)
        self.assertEqual(len(names), len(set(names)))
        for d in defs:
            fn = d["function"]
            self.assertEqual(d["type"], "function")
            self.assertEqual(fn["parameters"]["type"], "object")
            self.assertTrue(fn["description"])
            json.dumps(d)
        for required in ("code_analyze", "code_execute", "code_install_dependencies", "code_run_tests", "code_fix_errors", "code_preview",
                         "code_get_report", "code_cleanup"):
            self.assertIn(required, names)

    def test_independent_from_filestudio(self):
        src = open(os.path.join(os.path.dirname(HERE), "code_execution_tools.py"), encoding="utf-8").read()
        for needle in ("FILESTUDIO", "filestudio", "fs_"):
            self.assertNotIn(needle, src.replace("fs_ \"", ""), needle) if needle != "fs_" else None
        forge = os.environ.get("FORGE_REPO_PATH")
        if forge and os.path.exists(os.path.join(forge, "filestudio_tools.py")):
            sys.path.insert(0, forge)
            try:
                import filestudio_tools as fs
            finally:
                sys.path.remove(forge)
            self.assertFalse(cet.TOOL_NAMES & fs.TOOL_NAMES)
            with mock.patch.dict(os.environ, {"FILESTUDIO_API_TOKEN": "fs-token-xyz", "FILESTUDIO_URL": "https://fs.example",
                                              "CODE_EXECUTION_URL": "https://ce.example", "CODE_EXECUTION_API_TOKEN": "ce-token-abc"}):
                names = [d["function"]["name"] for d in fs.tools_definition() + cet.tools_definition()]
                self.assertEqual(len(names), len(set(names)))                       # les deux jeux d'outils coexistent sans collision
        else:
            self.skipTest("FORGE_REPO_PATH non défini : coexistence avec filestudio_tools non vérifiée")


@needs_runner
class LiveService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, _, cls.engine = make_app()
        cls.server = Serve(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        cfg = configure(self.server.url)
        cfg.start()
        self.addCleanup(cfg.stop)
        cet._last_session.clear()

    def run_tool(self, name, args, user=1):
        return cet.execute(name, args, user)

    def test_validate_good_project(self):
        r = self.run_tool("code_validate", {"files": GOOD})
        self.assertTrue(r["success"], r)
        d = r["data"]
        self.assertTrue(d["validated"])
        self.assertIn("VALIDÉ", d["verdict"])
        self.assertEqual(d["execution"]["stdout"].strip(), "42")

    def test_validate_bad_project_gives_actionable_report_never_validated(self):
        r = self.run_tool("code_validate", {"files": BAD})
        d = r["data"]
        self.assertTrue(r["success"])
        self.assertFalse(d["validated"])
        self.assertIn("NON VALIDÉ", d["verdict"])
        self.assertEqual(d["errors_report"]["findings"][0]["file"], "util.py")

    def test_fix_loop_with_tools(self):
        d = self.run_tool("code_validate", {"files": BAD})["data"]
        sid = d["session_id"]
        rep = self.run_tool("code_fix_errors", {"session_id": sid})
        self.assertTrue(rep["success"])
        self.assertEqual(rep["data"]["findings"][0]["line"], 2)
        fixed = self.run_tool("code_fix_errors", {"session_id": sid, "updated_files": [{"path": "util.py", "content": "def compute(x):\n    return x * 21\n"}], "rerun": True})
        self.assertTrue(fixed["success"], fixed)
        self.assertTrue(fixed["data"]["validation_run"]["validation"]["validated"])

    def test_session_memory_reuses_last_session(self):
        a = self.run_tool("code_analyze", {"files": GOOD})
        self.assertTrue(a["success"])
        e = self.run_tool("code_execute", {})                                  # sans files ni session_id : session mémorisée
        self.assertEqual(e["data"]["stdout"].strip(), "42")
        self.assertEqual(e["data"]["session_id"], a["data"]["session_id"])
        other = self.run_tool("code_execute", {}, user=2)                      # un autre utilisateur n'hérite pas de la session
        self.assertEqual((other["success"], other["code"]), (False, "INVALID"))

    def test_all_eight_tools_end_to_end(self):
        a = self.run_tool("code_analyze", {"files": GOOD})
        self.assertEqual(a["data"]["status"], "analysis_passed")
        e = self.run_tool("code_execute", {"timeout": 5})
        self.assertEqual(e["data"]["status"], "execution_passed")
        t = self.run_tool("code_run_tests", {"files": GOOD + [{"path": "tests/test_u.py", "content": "import unittest, util\nclass T(unittest.TestCase):\n    def test(self): self.assertEqual(util.compute(1), 21)\n"}],
                                              "framework": "unittest"})
        self.assertEqual(t["data"]["status"], "tests_passed")
        i = self.run_tool("code_install_dependencies", {})
        self.assertTrue(i["success"])
        self.assertIn(i["data"]["status"], ("skipped", "cached", "installed"))
        rep = self.run_tool("code_get_report", {})
        self.assertTrue(rep["success"])
        self.assertIn("security", rep["data"])
        p = self.run_tool("code_preview", {"files": [{"path": "index.html", "content": "<!doctype html><title>x</title><p>hi</p>"}]})
        self.assertTrue(p["success"] and p["data"]["url"].endswith("index.html"), p)
        c = self.run_tool("code_cleanup", {"scope": "mine"})
        self.assertTrue(c["success"])
        self.assertTrue(c["data"]["deleted"])
        self.assertEqual(self.engine.store.stats()["active"], 0)

    def test_user_isolation_via_end_user_header(self):
        a = self.run_tool("code_analyze", {"files": GOOD}, user=10)
        r = self.run_tool("code_get_report", {"session_id": a["data"]["session_id"]}, user=11)
        self.assertEqual((r["success"], r["code"]), (False, "SESSION_EXPIRED"))

    def test_error_mapping(self):
        r = self.run_tool("code_analyze", {"files": [{"path": "../../etc/passwd", "content": "x"}]})
        self.assertEqual((r["success"], r["code"], r.get("status")), (False, "BLOCKED_BY_SECURITY", "blocked_by_security"))
        r = self.run_tool("code_get_report", {"session_id": "ses_doesnotexist00"})
        self.assertEqual(r["code"], "SESSION_EXPIRED")
        r = self.run_tool("code_execute", {"files": "not-a-project"})
        self.assertFalse(r["success"])
        r = self.run_tool("code_unknown", {})
        self.assertFalse(r["success"])
        r = cet.execute("code_execute", "pas un objet", 1)
        self.assertFalse(r["success"])
        r = self.run_tool("code_execute", {"files": [{"path": "a.py", "content": "x=1"}, {"path": "b.py", "content": "y=1"}], "language": "python"})
        self.assertEqual(r["success"], False)                                   # point d'entrée introuvable : message exploitable
        self.assertIn("entrypoint", r["error"].lower() + r["code"].lower())

    def test_files_coercion_from_models(self):
        r = self.run_tool("code_execute", {"files": json.dumps({"main.py": "print('dict')"})})
        self.assertEqual(r["data"]["stdout"].strip(), "dict")
        r = self.run_tool("code_execute", {"files": json.dumps([{"path": "main.py", "content": "print('str')"}])})
        self.assertEqual(r["data"]["stdout"].strip(), "str")

    def test_health_and_diagnostics_do_not_leak_secrets(self):
        h = cet.health()
        self.assertTrue(h["reachable"] and h["auth_ok"] and h["ready"], h)
        self.assertEqual(h["runner"]["state"], "available")
        self.assertIn("python", h["languages"])
        self.assertNotIn(KEY, json.dumps(h))
        self.assertFalse(cet.diagnostics()["ok"])
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_ADMIN_TOKEN": "admin-key-0123456789abcdef0123"}):
            d = cet.diagnostics()
        self.assertTrue(d["ok"], d)
        self.assertNotIn("admin-key", json.dumps(d))

    def test_wrong_token(self):
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_API_TOKEN": "wrong-token-value"}):
            r = cet.execute("code_validate", {"files": GOOD}, 1)
        self.assertEqual((r["success"], r["code"]), (False, "AUTH"))
        self.assertNotIn("wrong-token-value", json.dumps(r))

    def test_local_rate_limit(self):
        with mock.patch.dict(os.environ, {"CODE_EXECUTION_RATE_PER_MIN": "2"}):
            codes = [cet.execute("code_analyze", {"files": GOOD}, 777).get("code") for _ in range(4)]
        self.assertEqual(codes[:2], [None, None])
        self.assertEqual(codes[2], "RATE_LIMIT")

    def test_report_is_written_from_real_results(self):
        bad = self.run_tool("code_validate", {"files": BAD})
        txt = cet.render_report([{"name": "code_validate", "result": bad}], "fr")["text"]
        self.assertIn("NON validé", txt)
        self.assertNotIn("Validé :", txt)
        good = self.run_tool("code_validate", {"files": GOOD})
        txt = cet.render_report([{"name": "code_validate", "result": good}], "fr")["text"]
        self.assertIn("Validé", txt)
        self.assertEqual(cet.render_report([{"name": "other_tool", "result": {"success": True}}])["text"], "")


@needs_runner
class RepairLoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, _, cls.engine = make_app(MAX_REPAIR_ATTEMPTS=6)
        cls.server = Serve(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        cfg = configure(self.server.url)
        cfg.start()
        self.addCleanup(cfg.stop)

    def test_ai_fixes_the_project(self):
        calls = []

        def ask_ai(messages, require):
            calls.append(messages)
            return json.dumps({"files": [{"path": "util.py", "content": "def compute(x):\n    return x * 21\n"}]})
        steps = []
        out = cet.validate_with_repair(BAD, "calcule 2*21", ask_ai, 5, report=lambda *a: steps.append(a))
        self.assertTrue(out["passed"], out)
        self.assertEqual((out["rounds"], len(calls)), (1, 1))
        self.assertEqual(out["status"], "execution_passed")
        self.assertEqual([a["attempt"] for a in out["attempts"]], [1, 2])
        self.assertEqual(out["attempts"][1]["comparison"]["trend"], "improved")
        self.assertIn("undefined_factor", json.dumps(calls[0]))                # l'IA a bien reçu l'erreur et l'extrait de code
        self.assertEqual(next(f for f in out["files"] if f["path"] == "util.py")["content"].strip().split("\n")[-1], "    return x * 21")
        self.assertEqual(self.engine.store.stats()["active"], 0)               # session nettoyée à la fin

    def test_ai_cannot_fix_is_bounded_and_not_passed(self):
        n = {"i": 0}

        def ask_ai(messages, require):
            n["i"] += 1
            return json.dumps({"files": [{"path": "util.py", "content": f"def compute(x):\n    return x * still_broken_{n['i']}\n"}]})
        out = cet.validate_with_repair(BAD, "brief", ask_ai, 6, max_fixes=2)
        self.assertFalse(out["passed"])
        self.assertEqual((out["rounds"], n["i"]), (2, 2))                     # jamais plus de corrections que la limite
        self.assertNotEqual(out["status"], "execution_passed")
        self.assertTrue(out["blocking"])
        self.assertIn("limite", out["message"])

    def test_unusable_ai_answers_stop_the_loop(self):
        for answer in ("", "désolé, je ne peux pas", "```json\n{\"files\": []}\n```"):
            out = cet.validate_with_repair(BAD, "b", lambda m, r, a=answer: a, 7)
            self.assertFalse(out["passed"], answer)
            self.assertEqual(out["rounds"], 0)
        same = cet.validate_with_repair(BAD, "b", lambda m, r: json.dumps({"files": [BAD[1]]}), 7)
        self.assertFalse(same["passed"])
        self.assertIn("aucun fichier", same["message"])

    def test_ask_ai_exception_is_contained(self):
        def boom(m, r):
            raise RuntimeError("ia en panne")
        out = cet.validate_with_repair(BAD, "b", boom, 8)
        self.assertFalse(out["passed"])

    def test_already_good_project_needs_no_ai(self):
        out = cet.validate_with_repair(GOOD, "b", lambda m, r: self.fail("l'IA ne doit pas être appelée"), 9)
        self.assertTrue(out["passed"])
        self.assertEqual(out["rounds"], 0)

    def test_required_tests_must_exist(self):
        out = cet.validate_with_repair(GOOD, "b", lambda m, r: "", 9, required_checks=["analysis", "execution", "tests"])
        self.assertFalse(out["passed"])                                         # compile + s'exécute, mais aucun test : jamais « validé »
        self.assertEqual(out["status"], "partial_success")


class InfrastructureFailures(unittest.TestCase):
    def test_runner_down_is_reported_as_unverified_not_passed(self):
        app, _, _ = make_app(runner=FakeRunner(state="unavailable"))
        srv = Serve(app)
        try:
            with configure(srv.url):
                r = cet.execute("code_execute", {"files": GOOD}, 1)
                self.assertEqual((r["success"], r["code"], r["status"]), (False, "INFRASTRUCTURE_UNAVAILABLE", "infrastructure_unavailable"))
                self.assertIn("N'A PAS été vérifié", r["error"])
                out = cet.validate_with_repair(GOOD, "b", lambda m, rq: self.fail("pas d'appel IA"), 1)
                self.assertFalse(out["passed"])
                self.assertEqual(out["status"], "partial_success")             # l'analyse statique a réussi, rien d'autre : jamais « validé »
                h = cet.health()
                self.assertFalse(h["ready"])
                self.assertEqual(h["runner"]["state"], "unavailable")
        finally:
            srv.close()

    def test_service_unreachable(self):
        with configure("http://127.0.0.1:9", CODE_EXECUTION_CONNECT_TIMEOUT="1"):
            r = cet.execute("code_analyze", {"files": GOOD}, 1)
            self.assertEqual((r["success"], r["code"], r["status"]), (False, "UNAVAILABLE", "infrastructure_unavailable"))
            out = cet.validate_with_repair(GOOD, "b", lambda m, rq: "", 1)
            self.assertFalse(out["passed"])
            h = cet.health()
            self.assertEqual((h["reachable"], h["ready"]), (False, False))


class Scripted(http.server.BaseHTTPRequestHandler):
    script = []
    seen = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        self.rfile.read(n)
        Scripted.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "user": self.headers.get("X-End-User")})
        step = Scripted.script.pop(0) if Scripted.script else (200, {"ok": True, "result": {"session_id": "ses_scripted00", "status": "analysis_passed"}}, 0, {})
        status, body, delay, headers = step
        time.sleep(delay)
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            pass

    def log_message(self, *a):
        pass


class RetryAndTimeouts(unittest.TestCase):
    def setUp(self):
        Scripted.script, Scripted.seen = [], []
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.addCleanup(self.srv.shutdown)

    def err(self, status, code, headers=None):
        return (status, {"ok": False, "error": {"code": code, "message": code}}, 0, headers or {})

    def test_busy_is_retried_once_then_succeeds(self):
        Scripted.script = [self.err(503, "busy", {"Retry-After": "0"})]
        with configure(self.url):
            r = cet.execute("code_analyze", {"files": GOOD}, 1)
        self.assertTrue(r["success"], r)
        self.assertEqual(len(Scripted.seen), 2)

    def test_busy_twice_gives_up_cleanly(self):
        Scripted.script = [self.err(503, "busy", {"Retry-After": "0"}), self.err(503, "busy", {"Retry-After": "0"})]
        with configure(self.url):
            r = cet.execute("code_analyze", {"files": GOOD}, 1)
        self.assertEqual((r["success"], r["code"]), (False, "BUSY"))
        self.assertEqual(len(Scripted.seen), 2)                                 # jamais de reprise sans fin

    def test_infrastructure_unavailable_is_not_retried(self):
        Scripted.script = [self.err(503, "infrastructure_unavailable")]
        with configure(self.url):
            r = cet.execute("code_execute", {"files": GOOD}, 1)
        self.assertEqual(r["code"], "INFRASTRUCTURE_UNAVAILABLE")
        self.assertEqual(len(Scripted.seen), 1)

    def test_read_timeout_is_never_retried_and_never_reported_as_success(self):
        Scripted.script = [(200, {"ok": True, "result": {}}, 3, {})]
        with configure(self.url, CODE_EXECUTION_READ_TIMEOUT="1"):
            r = cet.execute("code_execute", {"files": GOOD}, 1)
        self.assertEqual((r["success"], r["code"]), (False, "TIMEOUT"))
        self.assertIn("INCONNU", r["error"])
        time.sleep(0.2)
        self.assertEqual(len(Scripted.seen), 1)                                 # pas d'exécution en double

    def test_client_errors_not_retried(self):
        Scripted.script = [self.err(400, "invalid_request")]
        with configure(self.url):
            r = cet.execute("code_analyze", {"files": GOOD}, 1)
        self.assertEqual(r["code"], "INVALID_REQUEST")
        self.assertEqual(len(Scripted.seen), 1)

    def test_correct_credentials_and_only_code_execution_token_is_sent(self):
        with configure(self.url, CODE_EXECUTION_API_TOKEN="the-code-exec-token"), mock.patch.dict(os.environ, {"FILESTUDIO_API_TOKEN": "filestudio-secret"}):
            cet.execute("code_analyze", {"files": GOOD}, 42)
        self.assertEqual(Scripted.seen[0]["auth"], "Bearer the-code-exec-token")
        self.assertEqual(Scripted.seen[0]["user"], "mindus-42")
        self.assertNotIn("filestudio-secret", json.dumps(Scripted.seen))

    def test_token_never_logged(self):
        records = []

        class Grab(logging.Handler):
            def emit(self, rec):
                records.append(rec.getMessage())
        h = Grab()
        logging.getLogger("code_execution_tools").addHandler(h)
        logging.getLogger("code_execution_tools").setLevel(logging.DEBUG)
        Scripted.script = [self.err(500, "boom")]
        try:
            with configure(self.url, CODE_EXECUTION_API_TOKEN="log-me-not-token-123"):
                cet.execute("code_analyze", {"files": GOOD}, 1)
        finally:
            logging.getLogger("code_execution_tools").removeHandler(h)
        self.assertNotIn("log-me-not-token-123", " ".join(records))


if __name__ == "__main__":
    unittest.main()
