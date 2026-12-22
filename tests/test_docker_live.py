"""Tests du runner DOCKER contre un vrai démon Docker. Désactivés par défaut (SKIPPED) : à lancer sur la machine runner.

    docker build -t mindus-ce-python:1 images/python && docker build -t mindus-ce-node:1 images/node
    MCE_TEST_DOCKER=1 [DOCKER_RUNTIME=runsc] python -m unittest tests.test_docker_live -v

⚠ Ce fichier n'a PAS pu être exécuté dans l'environnement où le plugin a été développé (pas de démon Docker) : il est fourni pour que
vous puissiez prouver l'isolation sur VOTRE infrastructure avant la production."""
import os
import shutil
import socket
import subprocess
import unittest

from mindus_code_execution import config
from mindus_code_execution.runners.base import RunSpec
from mindus_code_execution.runners.docker import DockerRunner
from mindus_code_execution.security import Project

WANT = os.environ.get("MCE_TEST_DOCKER") == "1" and shutil.which(os.environ.get("DOCKER_BIN", "docker")) is not None


@unittest.skipUnless(WANT, "MCE_TEST_DOCKER=1 et un démon Docker sont requis")
class DockerLive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = config.load_settings({"DOCKER_RUNTIME": os.environ.get("DOCKER_RUNTIME", ""), "LOG_LEVEL": "CRITICAL"})
        cls.runner = DockerRunner(cls.settings)
        h = cls.runner.health()
        if not h.available:
            raise unittest.SkipTest(f"runner Docker non disponible : {h.state} — {h.detail}")

    def run_py(self, code, **kw):
        spec = RunSpec(run_id="live", session_id="ses_dockerlive01", runtime="python", argv=["python3", "-u", "main.py"],
                       files_tar=Project({"main.py": code.encode()}).to_tar(), timeout_s=kw.pop("timeout_s", 15),
                       memory_mb=kw.pop("memory_mb", 128), max_processes=kw.pop("max_processes", 32), **kw)
        return self.runner.run(spec)

    def test_runs_and_is_not_root(self):
        r = self.run_py("import os; print('ok', os.getuid())")
        self.assertIsNone(r.runner_error, r.runner_error)
        self.assertEqual(r.exit_code, 0)
        self.assertEqual(r.stdout.split()[1], "10001")

    def test_no_network(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        r = self.run_py(f"import socket\nfor h,p in (('1.1.1.1',53),('127.0.0.1',{srv.getsockname()[1]})):\n    try:\n        socket.create_connection((h,p),timeout=2); print('CONNECTED',h)\n    except OSError: print('DENIED',h)\n")
        srv.close()
        self.assertNotIn("CONNECTED", r.stdout)

    def test_no_host_files_no_secrets_read_only(self):
        os.environ["FILESTUDIO_API_TOKEN"] = "docker-live-secret-123"
        try:
            r = self.run_py("import os\nprint(os.path.exists('/var/run/docker.sock'), [k for k in os.environ if 'TOKEN' in k or 'SECRET' in k or 'KEY' in k])\n"
                            "try:\n    open('/usr/x','w')\nexcept OSError as e: print('RO', e.errno)\n")
        finally:
            os.environ.pop("FILESTUDIO_API_TOKEN")
        self.assertIn("False []", r.stdout)
        self.assertIn("RO", r.stdout)
        self.assertNotIn("docker-live-secret", r.stdout + r.stderr)

    def test_timeout_memory_and_fork_bomb(self):
        r = self.run_py("while True: pass", timeout_s=3)
        self.assertTrue(r.timed_out)
        r = self.run_py("l=[]\nwhile True: l.append(bytearray(10**7))", memory_mb=64)
        self.assertTrue(r.oom_killed or "MemoryError" in r.stderr or r.exit_code in (137, 1))
        r = self.run_py("import os,time\nn=0\nwhile True:\n    try: pid=os.fork()\n    except OSError: print('DENIED',n); break\n    if pid==0: time.sleep(20); os._exit(0)\n    n+=1\n", max_processes=16)
        self.assertIn("DENIED", r.stdout)
        out = subprocess.run([self.settings.docker_bin, "ps", "-q", "--filter", "label=mce.managed=1"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "", "des conteneurs d'exécution subsistent après la fin des exécutions")

    def test_cleanup_all_removes_nothing_left(self):
        self.runner.cleanup_all()
        left = subprocess.run([self.settings.docker_bin, "volume", "ls", "-q", "--filter", "label=mce.managed=1"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(left, "")


if __name__ == "__main__":
    unittest.main()
