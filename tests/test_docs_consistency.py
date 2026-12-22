"""Cohérence documentation ↔ code : toute variable d'environnement lue par le code doit être documentée (.env.example et ENVIRONMENT.md)."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as fh:
        return fh.read()


class EnvDocumentation(unittest.TestCase):
    def code_vars(self, path, pattern):
        return set(re.findall(pattern, read(path)))

    def test_gateway_variables_documented(self):
        used = self.code_vars("mindus_code_execution/config.py", r'(?:_int|_float|_bool|_list)\(e, "([A-Z_]+)"|e\.get\("([A-Z_]+)"\)')
        used = {a or b for a, b in used}
        env_example, doc = read(".env.example"), read("ENVIRONMENT.md")
        self.assertGreater(len(used), 40)
        for v in sorted(used):
            self.assertRegex(env_example, rf"(?m)^{v}=", f"{v} absent de .env.example")
            self.assertIn(v, doc, f"{v} absent de ENVIRONMENT.md")

    def test_runner_service_variables_documented(self):
        used = set(re.findall(r'_cap\("([A-Z_]+)"', read("runner_service/app.py"))) | set(re.findall(r'os\.environ\.get\("(RUNNER_[A-Z_]+)"', read("runner_service/app.py")))
        env_example, doc = read("deploy/runner/runner.env.example"), read("ENVIRONMENT.md")
        for v in sorted(used):
            self.assertIn(v, env_example, f"{v} absent de runner.env.example")
            self.assertIn(v, doc, f"{v} absent de ENVIRONMENT.md")

    def test_forge_variables_documented(self):
        used = set(re.findall(r'getenv\("(CODE_EXECUTION_[A-Z_]+)"', read("forge_adapter/code_execution_tools.py")))
        env_example, doc = read("deploy/runner/forge.env.example"), read("ENVIRONMENT.md")
        for v in sorted(used - {"CODE_EXECUTION_ALLOW_HTTP"}):
            self.assertIn(v, env_example, f"{v} absent de forge.env.example")
            self.assertIn(v, doc, f"{v} absent de ENVIRONMENT.md")

    def test_env_example_has_no_real_secret_values(self):
        for line in read(".env.example").splitlines():
            m = re.match(r"^(MINDUS_FORGE_API_TOKEN|API_KEYS|ADMIN_API_KEYS|RUNNER_API_TOKEN)=(\S*)", line)
            if m:
                self.assertEqual(m.group(2), "", f"{m.group(1)} ne doit pas avoir de valeur dans .env.example")

    def test_no_secret_like_literals_in_source(self):
        bad = re.compile(r"(hf_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})")
        for base, _, files in os.walk(ROOT):
            if "/tests" in base or "__pycache__" in base:
                continue
            for fn in files:
                if fn.endswith((".py", ".md", ".sh", ".yml", ".example", ".service", "Dockerfile")):
                    self.assertIsNone(bad.search(open(os.path.join(base, fn), encoding="utf-8", errors="ignore").read()), fn)


if __name__ == "__main__":
    unittest.main()
