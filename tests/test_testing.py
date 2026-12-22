"""E. Tests : tous passent, un échoue, rapport vide/illisible, projet sans tests, frameworks, commande personnalisée."""
import json
import unittest

from mindus_code_execution import testing_engine as T
from mindus_code_execution.runners.base import RunResult
from tests.fakes import FakeRunner
from tests.helpers import H, f, make_app, needs_node, needs_runner, result

TEST_OK = "import unittest\nfrom calc import add\nclass T(unittest.TestCase):\n    def test_add(self): self.assertEqual(add(1,2),3)\n    def test_neg(self): self.assertEqual(add(-1,-1),-2)\n"
CALC = "def add(a,b):\n    return a+b\n"


def run_tests(c, files, **kw):
    return result(c.post("/api/v1/tests/run", headers=H, json={"files": files, **kw}))


@needs_runner
class TestRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.c, cls.engine = make_app()

    def test_all_pass(self):
        r = run_tests(self.c, [f("calc.py", CALC), f("tests/test_calc.py", TEST_OK)], framework="unittest")
        self.assertEqual(r["status"], "tests_passed")
        self.assertEqual((r["tests"]["executed"], r["tests"]["passed"], r["tests"]["failed"], r["tests"]["skipped"]), (2, 2, 0, 0))
        self.assertTrue(r["tests"]["report_parsed"])

    def test_one_fails_with_precise_location(self):
        bad = TEST_OK + "    def test_wrong(self): self.assertEqual(add(1,1),3)\n"
        r = run_tests(self.c, [f("calc.py", CALC), f("tests/test_calc.py", bad)], framework="unittest")
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "test_failures"))
        self.assertEqual((r["tests"]["executed"], r["tests"]["passed"], r["tests"]["failed"]), (3, 2, 1))
        fl = r["failures"][0]
        self.assertEqual((fl["file"], fl["line"]), ("tests/test_calc.py", 6))
        self.assertIn("2 != 3", fl["message"])

    def test_errors_and_skips_counted(self):
        src = ("import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_boom(self): raise ValueError('x')\n"
               "    @unittest.skip('later')\n    def test_s(self): pass\n")
        r = run_tests(self.c, [f("tests/test_x.py", src)], framework="unittest")
        self.assertEqual((r["tests"]["passed"], r["tests"]["errors"], r["tests"]["skipped"]), (1, 1, 1))
        self.assertEqual(r["status"], "failed")

    def test_project_without_tests_is_partial_never_passed(self):
        r = run_tests(self.c, [f("main.py", "print(1)")], framework="unittest")
        self.assertEqual((r["status"], r["failure_kind"]), ("partial_success", "no_tests_found"))
        self.assertEqual(r["tests"]["executed"], 0)
        self.assertIn("Aucun test", r["note"])

    def test_missing_framework_reported_honestly(self):
        r = run_tests(self.c, [f("tests/test_a.py", "import pytest\ndef test_a(): assert True\n")], framework="pytest")
        if r["status"] != "tests_passed":               # pytest peut être absent du runner de développement
            self.assertEqual((r["status"], r["failure_kind"]), ("failed", "test_runner_unavailable"))
            self.assertIn("pytest", r["note"])

    def test_auto_detection_picks_unittest(self):
        r = run_tests(self.c, [f("calc.py", CALC), f("tests/test_calc.py", TEST_OK)])
        self.assertEqual(r["framework"], "unittest")

    def test_custom_command(self):
        r = run_tests(self.c, [f("check.py", "import sys\nsys.exit(0)")], framework="custom", command=["python3", "check.py"])
        self.assertEqual((r["status"], r["tests"]["passed"]), ("tests_passed", 1))
        r = run_tests(self.c, [f("check.py", "import sys\nprint('bad', file=sys.stderr)\nsys.exit(3)")], framework="custom", command=["python3", "check.py"])
        self.assertEqual((r["status"], r["tests"]["failed"]), ("failed", 1))
        r2 = self.c.post("/api/v1/tests/run", headers=H, json={"files": [f("a.py", "x=1")], "framework": "custom", "command": ["bash", "-c", "id"]})
        self.assertEqual(r2.status_code, 422)             # seuls python/node sont autorisés comme exécutable

    def test_test_timeout_is_failure(self):
        r = run_tests(self.c, [f("tests/test_slow.py", "import unittest,time\nclass T(unittest.TestCase):\n    def test_a(self): time.sleep(30)\n")],
                      framework="unittest", timeout=2)
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "timeout"))


@needs_node
class NodeTestRunner(unittest.TestCase):
    def test_node_builtin_runner(self):
        _, c, _ = make_app()
        files = [f("sum.js", "exports.sum=(a,b)=>a+b;"), f("sum.test.js", "const t=require('node:test'),a=require('node:assert'),{sum}=require('./sum');\n"
                                                                          "t('adds',()=>a.strictEqual(sum(1,2),3));\nt('fails',()=>a.strictEqual(sum(1,2),5));\n")]
        r = run_tests(c, files, language="javascript", framework="node-test")
        self.assertEqual((r["status"], r["tests"]["passed"], r["tests"]["failed"]), ("failed", 1, 1))
        self.assertEqual((r["failures"][0]["file"], r["failures"][0]["line"]), ("sum.test.js", 3))


class ReportReliabilityTests(unittest.TestCase):
    """Rapport vide, illisible, framework introuvable : le statut ne peut jamais être « tests_passed » à tort (runner factice)."""

    def _run(self, result_obj, framework="unittest", files=None):
        runner = FakeRunner(handler=lambda spec: result_obj)
        _, c, _ = make_app(runner=runner)
        return result(c.post("/api/v1/tests/run", headers=H, json={"files": files or [f("tests/test_a.py", "x=1"), f("a.py", "y=2")], "framework": framework}))

    def test_empty_report_exit_zero(self):
        r = self._run(RunResult(exit_code=0, stdout="", stderr="", duration_s=0.1))
        self.assertEqual((r["status"], r["failure_kind"]), ("partial_success", "report_unreadable"))
        self.assertFalse(r["tests"]["report_parsed"])

    def test_garbage_report_nonzero_exit(self):
        r = self._run(RunResult(exit_code=1, stdout="???", stderr="Segfault", duration_s=0.1))
        self.assertEqual(r["status"], "failed")

    def test_zero_tests_reported(self):
        r = self._run(RunResult(exit_code=0, stderr="Ran 0 tests in 0.000s\n\nOK\n", duration_s=0.1))
        self.assertEqual((r["status"], r["failure_kind"]), ("partial_success", "no_tests_found"))

    def test_runner_error_is_infrastructure_503(self):
        runner = FakeRunner(handler=lambda s: RunResult(runner_error="docker daemon down"))
        _, c, _ = make_app(runner=runner)
        resp = c.post("/api/v1/tests/run", headers=H, json={"files": [f("a.py", "x=1")], "framework": "unittest"})
        self.assertEqual((resp.status_code, resp.json["error"]["code"]), (503, "infrastructure_unavailable"))


class ParserFixtures(unittest.TestCase):
    """Les sorties pytest/Jest/Vitest ci-dessous sont des FIXTURES au format documenté (ces frameworks ne sont pas installés
    dans l'environnement de développement) : elles valident l'analyseur, pas les frameworks eux-mêmes."""

    PYTEST = ("============================= test session starts ==============================\ncollected 3 items\n\ntests/test_a.py .F.   [100%]\n\n"
              "=================================== FAILURES ===================================\n__________________________________ test_bad ____________________________________\n\n"
              "    def test_bad():\n>       assert add(1, 2) == 4\nE       assert 3 == 4\n\ntests/test_a.py:7: AssertionError\n"
              "=========================== short test summary info ============================\nPASSED tests/test_a.py::test_ok\n"
              "FAILED tests/test_a.py::test_bad - assert 3 == 4\nPASSED tests/test_a.py::test_other\n========================= 1 failed, 2 passed in 0.03s =========================\n")

    def test_pytest_failure(self):
        r = T.parse_pytest(self.PYTEST, "")
        self.assertEqual((r.executed, r.passed, r.failed, r.skipped), (3, 2, 1, 0))
        self.assertEqual((r.failures[0]["file"], r.failures[0]["line"]), ("tests/test_a.py", 7))

    def test_pytest_all_pass_skip_and_empty(self):
        r = T.parse_pytest("=== 4 passed, 1 skipped in 0.50s ===", "")
        self.assertEqual((r.passed, r.skipped, r.failed), (4, 1, 0))
        e = T.parse_pytest("no tests ran in 0.01s\n", "")
        self.assertEqual((e.parsed, e.executed), (True, 0))
        self.assertFalse(T.parse_pytest("", "").parsed)

    def test_pytest_collection_error(self):
        out = "==== ERRORS ====\n___ ERROR collecting tests/test_z.py ___\nE   ImportError: cannot import name 'x'\n==== 1 error in 0.10s ====\n"
        r = T.parse_pytest(out, "")
        self.assertEqual(r.errors, 1)

    def test_jest_and_vitest_json(self):
        data = {"numTotalTests": 3, "numPassedTests": 1, "numFailedTests": 1, "numPendingTests": 1, "numRuntimeErrorTestSuites": 0,
                "testResults": [{"name": "/work/sum.test.js", "status": "failed", "assertionResults": [
                    {"fullName": "adds", "status": "passed", "failureMessages": []},
                    {"fullName": "fails", "status": "failed", "failureMessages": ["Error: expect(received).toBe(expected)\n    at Object.<anonymous> (/work/sum.test.js:5:20)"]},
                    {"fullName": "later", "status": "pending", "failureMessages": []}]}]}
        for fw in ("jest", "vitest"):
            r = T.parse(fw, 1, json.dumps(data), "")
            self.assertEqual((r.passed, r.failed, r.skipped, r.framework), (1, 1, 1, fw))
            self.assertEqual((r.failures[0]["file"], r.failures[0]["line"]), ("sum.test.js", 5))
        self.assertFalse(T.parse("jest", 1, "Cannot find module 'jest'", "").parsed)


if __name__ == "__main__":
    unittest.main()
