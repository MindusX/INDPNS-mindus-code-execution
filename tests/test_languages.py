"""B, C, D. Python, JavaScript, TypeScript : programme valide, erreurs de syntaxe, dépendances manquantes, exceptions, délais, mémoire."""
import json
import unittest

from tests.helpers import H, f, make_app, needs_node, needs_runner, needs_tsc, result


def post(c, path, payload, status=200):
    return result(c.post(path, headers=H, json=payload), status)


@needs_runner
class PythonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.c, cls.engine = make_app(EXECUTION_TIMEOUT=3)

    def test_valid_program(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "import sys\nprint('ok', sys.argv[1:])")], "args": ["a"]})
        self.assertEqual((r["status"], r["exit_code"], r["failure_kind"]), ("execution_passed", 0, None))
        self.assertEqual(r["stdout"].strip(), "ok ['a']")
        self.assertGreater(r["execution_time"], 0)
        self.assertEqual(r["network"], "disabled")

    def test_stdin_and_env(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "import os,sys\nprint(sys.stdin.read().upper(), os.environ['GREETING'])")],
                                             "stdin": "abc", "env": {"GREETING": "salut"}})
        self.assertEqual(r["stdout"].strip(), "ABC salut")

    def test_syntax_error_detected_by_analysis_and_blocks_execution_in_pipeline(self):
        a = post(self.c, "/api/v1/analyze", {"files": [f("main.py", "def f(:\n  pass\n")]})
        self.assertEqual(a["status"], "failed")
        fi = [x for x in a["findings"] if x["check"] == "python.syntax"][0]
        self.assertEqual((fi["file"], fi["line"]), ("main.py", 1))
        v = post(self.c, "/api/v1/validate", {"files": [f("main.py", "def f(:\n  pass\n")]})
        self.assertFalse(v["validation"]["validated"])
        self.assertNotIn("execution", v)
        self.assertIn("syntaxe", v["skipped"][0]["reason"])

    def test_syntax_error_at_runtime_is_classified(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "print('a'\n")]})
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "syntax_error"))
        self.assertEqual(r["errors"][0]["file"], "main.py")

    def test_missing_import_static_and_runtime(self):
        src = "import requests_not_installed\nprint(1)\n"
        a = post(self.c, "/api/v1/analyze", {"files": [f("main.py", src)]})
        self.assertTrue(any(x["check"] == "python.dependency_missing" for x in a["findings"]))
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", src)]})
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "dependency_error"))
        self.assertIn("ModuleNotFoundError", r["stderr"])
        self.assertIn("requirements.txt", r["errors"][0]["hint"])

    def test_nonexistent_local_function_is_caught_statically(self):
        a = post(self.c, "/api/v1/analyze", {"files": [f("main.py", "import util\nutil.nope()\n"), f("util.py", "def real():\n    pass\n")]})
        self.assertTrue(any(x["check"] == "python.attribute_missing" for x in a["findings"]))

    def test_exception_gives_file_line_and_hint(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "d = {}\nprint(d['k'])\n")]})
        self.assertEqual((r["status"], r["exit_code"], r["failure_kind"]), ("failed", 1, "runtime_error"))
        e = r["errors"][0]
        self.assertEqual((e["check"], e["file"], e["line"]), ("python.KeyError", "main.py", 2))

    def test_infinite_loop_and_timeout(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "while True: pass")], "timeout": 2})
        self.assertEqual((r["status"], r["failure_kind"], r["timed_out"]), ("failed", "timeout", True))
        self.assertLess(r["execution_time"], 4)

    def test_memory_exhaustion(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "l=[]\nwhile True: l.append(bytearray(10**7))")], "resources": {"memory_mb": 64}})
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "memory_exceeded"))

    def test_session_reuse_and_report(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.py", "print(1)")]})
        r2 = post(self.c, "/api/v1/execute", {"session_id": r["session_id"]})
        self.assertEqual(r2["session_id"], r["session_id"])
        rep = result(self.c.get(f"/api/v1/sessions/{r['session_id']}/report", headers=H))
        self.assertEqual(rep["language"], "python")
        self.assertIn("execution", rep["checks"])
        self.assertIn("security", rep)
        self.assertEqual(rep["security"]["production_grade"], False)       # le runner de test n'est PAS de niveau production, et le dit

    def test_static_language_cannot_be_executed(self):
        r = self.c.post("/api/v1/execute", headers=H, json={"files": [f("index.html", "<p>x</p>")], "language": "html"})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (422, "unsupported_operation"))

    def test_entrypoint_not_found(self):
        r = self.c.post("/api/v1/execute", headers=H, json={"files": [f("lib.py", "x=1"), f("other.py", "y=2")], "language": "python"})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (400, "entrypoint_not_found"))


@needs_node
class JavaScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.c, cls.engine = make_app(EXECUTION_TIMEOUT=3)

    def test_valid_program(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("index.js", "console.log([1,2,3].map(x=>x*2).join())")], "language": "javascript"})
        self.assertEqual((r["status"], r["stdout"].strip()), ("execution_passed", "2,4,6"))

    def test_node_alias(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("index.js", "console.log(typeof process.version)")], "language": "node"})
        self.assertEqual((r["language"], r["stdout"].strip()), ("javascript", "string"))

    def test_syntax_error_via_real_node_check(self):
        a = post(self.c, "/api/v1/analyze", {"files": [f("index.js", "const x = ;\n")], "language": "javascript"})
        self.assertEqual(a["status"], "failed")
        fi = [x for x in a["findings"] if x["check"].startswith("node.")][0]
        self.assertEqual((fi["file"], fi["line"]), ("index.js", 1))

    def test_missing_dependency(self):
        src = "const _ = require('lodash');\nconsole.log(_.chunk([1,2],1));\n"
        a = post(self.c, "/api/v1/analyze", {"files": [f("index.js", src)], "language": "javascript"})
        self.assertTrue(any(x["check"] == "js.dependency_missing" for x in a["findings"]))
        r = post(self.c, "/api/v1/execute", {"files": [f("index.js", src)], "language": "javascript"})
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "dependency_error"))

    def test_missing_local_module(self):
        a = post(self.c, "/api/v1/analyze", {"files": [f("index.js", "require('./nope')")], "language": "javascript"})
        self.assertTrue(any(x["check"] == "js.import_unresolved" for x in a["findings"]))

    def test_exception_and_timeout(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("index.js", "function a(){ null.x }\na();")], "language": "javascript"})
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "runtime_error"))
        self.assertEqual(r["errors"][0]["line"], 1)
        r = post(self.c, "/api/v1/execute", {"files": [f("index.js", "while(true){}")], "language": "javascript", "timeout": 2})
        self.assertEqual((r["failure_kind"], r["timed_out"]), ("timeout", True))


@needs_tsc
class TypeScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.c, cls.engine = make_app(EXECUTION_TIMEOUT=15)

    def test_valid_compile_and_run(self):
        files = [f("src/main.ts", "import {greet} from './lib';\nconsole.log(greet('Forge'));\n"),
                 f("src/lib.ts", "export const greet = (n: string): string => `Hello ${n}`;\n")]
        a = post(self.c, "/api/v1/analyze", {"files": files, "language": "typescript"})
        self.assertEqual(a["status"], "analysis_passed", a["findings"])
        r = post(self.c, "/api/v1/execute", {"files": files, "language": "typescript", "entrypoint": "src/main.ts"})
        self.assertEqual((r["status"], r["stdout"].strip()), ("execution_passed", "Hello Forge"))

    def test_type_errors_detected(self):
        files = [f("main.ts", "const n: number = 'x';\nconsole.log(n);\n")]
        a = post(self.c, "/api/v1/analyze", {"files": files, "language": "typescript"})
        self.assertEqual(a["status"], "failed")
        fi = [x for x in a["findings"] if x["check"] == "ts.TS2322"][0]
        self.assertEqual((fi["file"], fi["line"]), ("main.ts", 1))

    def test_failed_compilation_blocks_execution(self):
        r = post(self.c, "/api/v1/execute", {"files": [f("main.ts", "let a: string = 5;\nconsole.log(a)")], "language": "typescript"})
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["errors"][0]["check"], "ts.TS2322")
        self.assertNotIn("\n5\n", "\n" + r["stdout"])           # rien n'a été exécuté malgré l'erreur de typage


if __name__ == "__main__":
    unittest.main()
