"""Workflow de validation : tentatives, budgets, historique, comparaison, statuts, rapport d'erreurs pour le modèle IA."""
import unittest

from mindus_code_execution import results as R
from mindus_code_execution.runners.base import RunResult
from tests.fakes import FakeRunner
from tests.helpers import H, f, make_app, needs_runner, result

BAD = [f("main.py", "import util\nprint(util.compute(2))\n"), f("util.py", "def compute(x):\n    return x * undefined_factor\n")]
GOOD = [f("main.py", "import util\nprint(util.compute(2))\n"), f("util.py", "def compute(x):\n    return x * 21\n")]
TEST = f("tests/test_util.py", "import unittest\nimport util\nclass T(unittest.TestCase):\n    def test_c(self): self.assertEqual(util.compute(2), 42)\n")


def post(c, path, payload, status=200, headers=H):
    return result(c.post(path, headers=headers, json=payload), status)


@needs_runner
class RepairLoop(unittest.TestCase):
    def test_fail_then_fix_then_validated_with_history_and_comparison(self):
        _, c, _ = make_app()
        v1 = post(c, "/api/v1/validate", {"files": BAD})
        self.assertFalse(v1["validation"]["validated"])
        self.assertEqual(v1["execution"]["failure_kind"], "runtime_error")
        rep = v1["errors_report"]
        self.assertGreaterEqual(rep["issue_count"], 1)
        top = rep["findings"][0]
        self.assertEqual((top["file"], top["line"]), ("util.py", 2))
        self.assertIn("snippet", top)
        self.assertTrue(any(l["error"] and "undefined_factor" in l["text"] for l in top["snippet"]["lines"]))
        self.assertIn("modèle IA de Mindus Forge", rep["note"])           # le plugin ne prétend jamais corriger lui-même
        sid = v1["session_id"]
        v2 = post(c, "/api/v1/validate", {"session_id": sid, "files": GOOD})
        self.assertEqual(v2["attempt"], 2)
        self.assertTrue(v2["validation"]["validated"])
        self.assertEqual(v2["validation"]["status"], "execution_passed")
        cmp_ = v2["comparison"]
        self.assertEqual((cmp_["from_attempt"], cmp_["to_attempt"], cmp_["trend"]), (1, 2, "improved"))
        self.assertGreater(len(cmp_["resolved"]), 0)
        self.assertEqual(cmp_["introduced"], [])
        report = result(c.get(f"/api/v1/sessions/{sid}/report", headers=H))
        self.assertEqual([a["attempt"] for a in report["attempts"]], [1, 2])
        self.assertFalse(report["attempts"][0]["validation"]["validated"])
        self.assertTrue(report["attempts"][1]["validation"]["validated"])
        self.assertEqual(report["timing"]["attempts_used"], 2)

    def test_put_files_with_rerun(self):
        _, c, _ = make_app()
        sid = post(c, "/api/v1/validate", {"files": BAD})["session_id"]
        r = post(c, f"/api/v1/sessions/{sid}/files".replace("/files", "/files"), {}, 400) if False else None
        resp = c.put(f"/api/v1/sessions/{sid}/files", headers=H, json={"files": [f("util.py", "def compute(x):\n    return x * 21\n")], "rerun": True})
        out = result(resp)
        self.assertTrue(out["changed"])
        self.assertEqual(out["changed_files"], ["util.py"])
        self.assertTrue(out["validation_run"]["validation"]["validated"])
        same = result(c.put(f"/api/v1/sessions/{sid}/files", headers=H, json={"files": [f("util.py", "def compute(x):\n    return x * 21\n")]}))
        self.assertFalse(same["changed"])                                  # un contenu identique n'est pas une nouvelle tentative
        d = result(c.put(f"/api/v1/sessions/{sid}/files", headers=H, json={"delete": ["util.py"]}))
        self.assertEqual(d["changed_files"], ["util.py"])

    def test_repair_attempt_budget_is_enforced(self):
        _, c, _ = make_app(MAX_REPAIR_ATTEMPTS=2)
        sid = post(c, "/api/v1/analyze", {"files": [f("a.py", "x=1")]})["session_id"]
        for i in (2, 3):
            post(c, "/api/v1/analyze", {"session_id": sid, "files": [f("a.py", f"x={i}")]})
        r = c.post("/api/v1/analyze", headers=H, json={"session_id": sid, "files": [f("a.py", "x=4")]})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (429, "budget_exceeded"))
        again = c.post("/api/v1/analyze", headers=H, json={"session_id": sid, "files": [f("a.py", "x=3")]})   # même instantané : pas une tentative
        self.assertEqual(again.status_code, 200)
        rep = result(c.get(f"/api/v1/sessions/{sid}/report", headers=H))                                         # le rapport final reste lisible
        self.assertEqual(rep["timing"]["attempts_used"], 3)

    def test_time_budget_is_enforced(self):
        _, c, eng = make_app(PROJECT_TIME_BUDGET_SECONDS=10)
        sid = post(c, "/api/v1/execute", {"files": [f("main.py", "print(1)")]})["session_id"]
        eng.store.get("forge:u1", sid).runner_seconds = 10.5
        r = c.post("/api/v1/execute", headers=H, json={"session_id": sid})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (429, "budget_exceeded"))

    def test_old_results_do_not_validate_new_code(self):
        _, c, _ = make_app(REQUIRED_CHECKS="analysis,execution,tests")
        sid = post(c, "/api/v1/validate", {"files": GOOD + [TEST]})["session_id"]
        r = result(c.get(f"/api/v1/sessions/{sid}/report", headers=H))
        self.assertTrue(r["validation"]["validated"])
        self.assertEqual(r["validation"]["status"], "tests_passed")
        post(c, "/api/v1/analyze", {"session_id": sid, "files": GOOD + [TEST, f("extra.py", "y=2")]})
        r = result(c.get(f"/api/v1/sessions/{sid}/report", headers=H))
        self.assertFalse(r["validation"]["validated"])                       # les tests d'une ancienne version ne comptent pas
        self.assertIn("execution", " ".join(r["validation"]["reasons"]))

    def test_compiling_is_not_enough_when_tests_required(self):
        _, c, _ = make_app(REQUIRED_CHECKS="analysis,execution,tests")
        v = post(c, "/api/v1/validate", {"files": [f("main.py", "print(1)")]})        # sans tests
        self.assertFalse(v["validation"]["validated"])
        self.assertEqual(v["validation"]["status"], "partial_success")

    def test_required_checks_can_be_set_per_request(self):
        _, c, _ = make_app()
        v = post(c, "/api/v1/validate", {"files": GOOD + [TEST], "required_checks": ["analysis", "execution", "tests"]})
        self.assertTrue(v["validation"]["validated"])
        self.assertEqual(v["validation"]["status"], "tests_passed")

    def test_html_project_is_never_marked_executed(self):
        _, c, _ = make_app()
        v = post(c, "/api/v1/validate", {"files": [f("index.html", "<!doctype html><title>t</title><p>x</p>")], "language": "html"})
        self.assertTrue(v["validation"]["validated"])
        self.assertEqual(v["validation"]["status"], "analysis_passed")           # jamais « execution_passed » pour du HTML
        self.assertEqual(v["validation"]["not_applicable"], ["execution"])

    def test_error_report_from_raw_output(self):
        _, c, _ = make_app()
        tb = 'Traceback (most recent call last):\n  File "/work/main.py", line 3, in <module>\n    run()\n  File "/work/app/core.py", line 7, in run\n    return data["k"]\nKeyError: \'k\'\n'
        r = post(c, "/api/v1/errors/analyze", {"stderr": tb, "files": [f("app/core.py", "a=1\nb=2\n\n\n\n\ndef run():\n    return data['k']\n")]})
        fi = r["findings"][0]
        self.assertEqual((fi["check"], fi["file"], fi["line"]), ("python.KeyError", "app/core.py", 7))
        self.assertTrue(any(l["error"] for l in fi["snippet"]["lines"]))
        self.assertTrue(r["suggested_next_steps"])
        self.assertEqual(r["files"][0]["file"], "app/core.py")


class InfrastructureStatuses(unittest.TestCase):
    def test_validate_reports_infrastructure_unavailable_without_lying(self):
        _, c, _ = make_app(runner=FakeRunner(state="unavailable"))
        v = post(c, "/api/v1/validate", {"files": [f("main.py", "print(1)")]})
        self.assertFalse(v["validation"]["validated"])
        self.assertEqual(v["execution"]["status"], "infrastructure_unavailable")
        self.assertEqual(v["validation"]["details"]["execution"], "unavailable")
        self.assertEqual(v["analysis"]["status"], "analysis_passed")             # l'analyse statique reste honnête et utilisable

    def test_js_analysis_is_partial_when_real_syntax_check_cannot_run(self):
        _, c, _ = make_app(runner=FakeRunner(state="unavailable"))
        a = post(c, "/api/v1/analyze", {"files": [f("index.js", "console.log(1)")], "language": "javascript"})
        self.assertEqual(a["status"], "partial_success")
        self.assertEqual(a["summary"]["skipped_checks"][0]["check"], "js.syntax")

    def test_runner_error_midway_returns_503(self):
        _, c, _ = make_app(runner=FakeRunner(handler=lambda s: RunResult(runner_error="boom")))
        r = c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")]})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (503, "infrastructure_unavailable"))


class ValidationLogic(unittest.TestCase):
    rec = staticmethod(R.check_record)

    def test_matrix(self):
        ok = {"analysis": self.rec("analysis", R.ANALYSIS_PASSED), "execution": self.rec("execution", R.EXECUTION_PASSED)}
        self.assertEqual(R.compute_validation(ok, ["analysis", "execution"])["status"], R.EXECUTION_PASSED)
        self.assertEqual(R.compute_validation({**ok, "tests": self.rec("tests", R.TESTS_PASSED)}, ["analysis", "execution", "tests"])["status"], R.TESTS_PASSED)
        self.assertEqual(R.compute_validation({**ok, "execution": self.rec("execution", R.FAILED)}, ["analysis", "execution"])["status"], R.PARTIAL)
        self.assertEqual(R.compute_validation({"analysis": self.rec("analysis", R.FAILED)}, ["analysis"])["status"], R.FAILED)
        self.assertEqual(R.compute_validation({"execution": self.rec("execution", R.INFRA)}, ["execution"])["status"], R.INFRA)
        self.assertEqual(R.compute_validation({"analysis": self.rec("analysis", R.BLOCKED)}, ["analysis"])["status"], R.BLOCKED)
        self.assertFalse(R.compute_validation({}, ["analysis"])["validated"])
        self.assertFalse(R.compute_validation(ok, [])["validated"])

    def test_not_applicable_alone_never_validates(self):
        only_na = {"execution": self.rec("execution", R.PARTIAL, applicable=False)}
        v = R.compute_validation(only_na, ["execution"])
        self.assertFalse(v["validated"])
        self.assertEqual(v["status"], R.PARTIAL)

    def test_comparison_detects_regression(self):
        a1 = {"attempt": 1, "checks": {"execution": self.rec("execution", R.FAILED, finding_keys=["k1"])}}
        a2 = {"attempt": 2, "checks": {"execution": self.rec("execution", R.FAILED, finding_keys=["k1", "k2"])}}
        c = R.compare_attempts(a1, a2)
        self.assertEqual((c["trend"], c["introduced"], c["resolved"]), ("regressed", ["k2"], []))
        self.assertIsNone(R.compare_attempts(None, a2))


if __name__ == "__main__":
    unittest.main()
