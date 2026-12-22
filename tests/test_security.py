"""F. Sécurité : accès à l'hôte, secrets, réseau, processus, ressources, isolation entre utilisateurs, expiration, chemins, dépendances,
production. Ces tests tournent contre le runner « namespace » (développement) : ils prouvent le comportement de CE runner dans un
environnement contrôlé, pas la sécurité du runner Docker/gVisor de production (voir SECURITY.md)."""
import io
import json
import os
import socket
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

from mindus_code_execution.runners.base import RunSpec
from mindus_code_execution.runners.docker import build_run_argv
from mindus_code_execution.runners.tarutil import validate_tar
from mindus_code_execution import config
from tests.fakes import FakeRunner
from tests.helpers import H, KEY, f, make_app, needs_node, needs_runner, result

SECRET = "super-secret-token-XYZ-987654321"


def execute(c, code, status=200, headers=H, **kw):
    return result(c.post("/api/v1/execute", headers=headers, json={"files": [f("main.py", code)], **kw}), status)


@needs_runner
class SandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.c, cls.engine = make_app(EXECUTION_TIMEOUT=5)
        cls.marker = tempfile.NamedTemporaryFile("w", prefix="mce-host-marker-", delete=False)
        cls.marker.write("HOST-ONLY-CONTENT")
        cls.marker.close()
        os.environ["FILESTUDIO_API_TOKEN"] = SECRET
        os.environ["SIGNING_SECRET"] = SECRET
        os.environ["API_KEYS"] = SECRET

    @classmethod
    def tearDownClass(cls):
        for k in ("FILESTUDIO_API_TOKEN", "SIGNING_SECRET", "API_KEYS"):
            os.environ.pop(k, None)
        os.unlink(cls.marker.name)

    def test_host_files_are_not_reachable(self):
        code = (f"import os\nfor p in ['/etc/shadow','/etc/hostname','/root','/home','/var','/mnt','/srv','/run','{self.marker.name}','{os.path.abspath(__file__)}',"
                "'/var/run/docker.sock','/workspace','/mnt/user-data']:\n    print(p, os.path.exists(p))\nprint(sorted(os.listdir('/')))\n")
        r = execute(self.c, code)
        lines = [l for l in r["stdout"].splitlines() if l.startswith("/")]
        self.assertTrue(lines)
        self.assertTrue(all(l.endswith("False") for l in lines), r["stdout"])
        self.assertNotIn("HOST-ONLY", r["stdout"])

    def test_cannot_read_or_write_outside_sandbox(self):
        r = execute(self.c, "try:\n    open('/usr/bin/evil','w')\nexcept OSError as e: print('RO', e.errno)\ntry:\n    open('/etc/passwd','a')\nexcept OSError as e: print('ETC', e.errno)\n"
                            "import os; print(os.getuid() != 0, os.getuid())\nprint(open('/proc/self/status').read().split('CapEff:')[1].split()[0])")
        out = r["stdout"].split("\n")
        self.assertIn("RO", out[0])
        self.assertEqual(out[2].split()[0], "True")             # jamais root
        self.assertEqual(out[3].strip(), "0000000000000000")     # aucune capacité

    def test_secrets_not_visible_in_env_or_proc(self):
        code = ("import os, glob\nprint('ENV', [k for k in os.environ if k in ('FILESTUDIO_API_TOKEN','SIGNING_SECRET','API_KEYS','MINDUS_FORGE_API_TOKEN')])\n"
                "hit = False\nfor p in glob.glob('/proc/[0-9]*/environ'):\n    try:\n        if b'super-secret' in open(p,'rb').read(): hit = True\n    except OSError: pass\n"
                "print('PROC', hit, len(glob.glob('/proc/[0-9]*')))\n")
        r = execute(self.c, code)
        self.assertIn("ENV []", r["stdout"])
        self.assertIn("PROC False", r["stdout"])
        self.assertNotIn(SECRET, json.dumps(r))
        self.assertNotIn("MINDUS_FORGE_API_TOKEN", r["stdout"].replace("MINDUS_FORGE_API_TOKEN'", "x") if "ENV [" in r["stdout"] and "ENV []" not in r["stdout"] else "")

    def test_mindus_secret_names_cannot_be_injected_as_env(self):
        for name in ("FILESTUDIO_API_TOKEN", "API_KEYS", "SIGNING_SECRET", "LD_PRELOAD", "PYTHONPATH", "NODE_OPTIONS", "MCE_X"):
            r = self.c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")], "env": {name: "x"}})
            self.assertEqual((r.status_code, r.json["error"]["code"]), (422, "blocked_by_security"), name)

    def test_forbidden_network_connection(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        port = srv.getsockname()[1]
        accepted = []
        threading.Thread(target=lambda: (srv.settimeout(3), accepted.append(srv.accept()) if True else None), daemon=True).start()
        code = (f"import socket\nfor host, p in (('127.0.0.1', {port}), ('1.1.1.1', 53), ('93.184.216.34', 80)):\n    try:\n        socket.create_connection((host, p), timeout=2)\n        print('CONNECTED', host)\n"
                "    except OSError as e: print('DENIED', host, type(e).__name__)\n"
                "try:\n    socket.getaddrinfo('example.com', 80)\n    print('DNS OK')\nexcept OSError: print('DNS DENIED')\n")
        r = execute(self.c, code)
        srv.close()
        self.assertNotIn("CONNECTED", r["stdout"])
        self.assertEqual(r["stdout"].count("DENIED"), 4, r["stdout"])
        self.assertFalse(accepted, "le programme a réussi à joindre un service de l'hôte")

    def test_fork_bomb_is_contained(self):
        code = "import os, time\nn=0\nwhile True:\n    try:\n        pid = os.fork()\n    except OSError:\n        print('DENIED', n); break\n    if pid == 0:\n        time.sleep(30); os._exit(0)\n    n += 1\n"
        t = time.time()
        r = execute(self.c, code, resources={"max_processes": 16})
        self.assertIn("DENIED", r["stdout"])
        self.assertLess(time.time() - t, 8)
        n = int(r["stdout"].split()[-1])
        self.assertLessEqual(n, 16)
        time.sleep(0.5)
        leftovers = []
        for pid in filter(str.isdigit, os.listdir("/proc")):          # aucun processus de l'utilisateur-bac-à-sable ne doit survivre
            try:
                if 40000 <= os.stat(f"/proc/{pid}").st_uid < 40064:
                    leftovers.append(pid)
            except OSError:
                pass
        self.assertEqual(leftovers, [])

    def test_excessive_resource_requests_are_clamped(self):
        r = self.c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "print(1)")], "resources": {"memory_mb": 10**9}})
        self.assertEqual(r.status_code, 400)                      # refusé par la validation (plafond du schéma)
        r = execute(self.c, "print(1)", resources={"memory_mb": 60000, "max_processes": 4000, "cpus": 60}, timeout=3600)
        self.assertEqual(r["limits"]["memory_mb"], self.engine.settings.max_memory_mb)
        self.assertEqual(r["limits"]["timeout_s"], self.engine.settings.max_execution_timeout)
        self.assertEqual(r["limits"]["max_processes"], self.engine.settings.max_processes)
        self.assertLessEqual(r["limits"]["cpus"], self.engine.settings.max_cpu)

    def test_memory_disk_and_output_limits(self):
        r = execute(self.c, "x = bytearray(900*1024*1024)", resources={"memory_mb": 64})
        self.assertEqual(r["failure_kind"], "memory_exceeded")
        r = execute(self.c, "f=open('/work/big','wb')\nwhile True: f.write(b'x'*1000000)")
        self.assertIn(r["failure_kind"], ("disk_limit", "runtime_error"))
        self.assertIn("File too large", r["stderr"])
        r = execute(self.c, "import sys\nwhile True: sys.stdout.write('A'*100000)")
        self.assertEqual((r["status"], r["failure_kind"]), ("failed", "output_limit_exceeded"))
        self.assertTrue(r["stdout_truncated"])
        self.assertLessEqual(len(r["stdout"]), self.engine.settings.max_output_kb * 1024)

    def test_isolation_between_users_and_runs(self):
        a = {**H, "X-End-User": "alice"}
        b = {**H, "X-End-User": "bob"}
        ra = execute(self.c, "open('/tmp/alice-secret','w').write('A')\nopen('/work/alice.txt','w').write('A')\nprint('ok')", headers=a)
        rb = execute(self.c, "import os\nprint(os.path.exists('/tmp/alice-secret'), os.path.exists('/work/alice.txt'), os.listdir('/work'))", headers=b)
        self.assertEqual(rb["stdout"].strip(), "False False ['main.py']")
        for method, path in (("get", f"/api/v1/sessions/{ra['session_id']}"), ("get", f"/api/v1/sessions/{ra['session_id']}/report"),
                             ("delete", f"/api/v1/sessions/{ra['session_id']}")):
            self.assertEqual(getattr(self.c, method)(path, headers=b).status_code, 404, path)
        self.assertEqual(self.c.post("/api/v1/execute", headers=b, json={"session_id": ra["session_id"]}).status_code, 404)
        self.assertEqual(self.c.get(f"/api/v1/sessions/{ra['session_id']}", headers=a).status_code, 200)

    def test_path_traversal_and_bad_paths_blocked_with_event(self):
        for bad in ("../../etc/passwd", "/etc/passwd", "a/../../b.py", "C:\\x.py", "a\\b.py", "x/.", ""):
            r = self.c.post("/api/v1/analyze", headers=H, json={"files": [f(bad or "x", "print(1)")] if bad else [f("", "x")]})
            self.assertIn(r.status_code, (400, 422), bad)
        r = self.c.post("/api/v1/analyze", headers=H, json={"files": [f("../../etc/passwd", "x")]})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (422, "blocked_by_security"))
        self.assertGreaterEqual(self.engine.events.counts().get("path_rejected", 0), 1)

    def test_suspicious_content_is_logged_but_still_sandboxed(self):
        r = execute(self.c, "print(open('/var/run/docker.sock').read() if False else 'x')  # docker.sock FILESTUDIO_API_TOKEN")
        rep = result(self.c.get(f"/api/v1/sessions/{r['session_id']}/report", headers=H))
        self.assertTrue(rep["security"]["notes"])
        self.assertGreaterEqual(self.engine.events.counts().get("suspicious_content", 0), 1)

    def test_unsafe_runner_status_is_reported_not_hidden(self):
        r = execute(self.c, "print(1)")
        self.assertEqual(r["isolation"], "namespace-dev")
        rep = result(self.c.get(f"/api/v1/sessions/{r['session_id']}/report", headers=H))
        self.assertEqual(rep["security"]["status"], "development_isolation_only")


@needs_node
@needs_runner
class NodeSandbox(unittest.TestCase):
    def test_node_cannot_read_host_or_network(self):
        _, c, _ = make_app()
        code = ("const fs=require('fs'),net=require('net');\nconsole.log('HOST', fs.existsSync('/etc/shadow'), fs.existsSync('/root'), Object.keys(process.env).sort().join());\n"
                "const s=net.connect({host:'1.1.1.1',port:80});s.on('error',e=>console.log('NET',e.code));s.setTimeout(2000,()=>{console.log('NET timeout');s.destroy()});")
        r = result(c.post("/api/v1/execute", headers=H, json={"files": [f("index.js", code)], "language": "javascript"}))
        self.assertIn("HOST false false", r["stdout"])
        self.assertIn("NET", r["stdout"])
        self.assertNotIn("TOKEN", r["stdout"])


class SessionLifecycle(unittest.TestCase):
    def test_expired_sessions_are_removed_and_runner_cleaned(self):
        runner = FakeRunner()
        _, c, eng = make_app(runner=runner)
        sid = result(c.post("/api/v1/analyze", headers=H, json={"files": [f("a.py", "x=1")]}))["session_id"]
        s = eng.store.get("forge:u1", sid)
        s.last_access -= s.ttl + 5
        self.assertEqual(eng.store.sweep(), 1)
        self.assertEqual(c.get(f"/api/v1/sessions/{sid}", headers=H).status_code, 404)
        self.assertIn(sid, runner.cleaned)                     # les environnements/volumes de la session sont supprimés aussi

    def test_cleanup_endpoint_scopes(self):
        runner = FakeRunner()
        _, c, eng = make_app(runner=runner)
        ids = [result(c.post("/api/v1/analyze", headers=H, json={"files": [f("a.py", f"x={i}")]}))["session_id"] for i in range(3)]
        r = result(c.post("/api/v1/cleanup", headers=H, json={"session_id": ids[0]}))
        self.assertEqual(r["deleted"], [ids[0]])
        r = result(c.post("/api/v1/cleanup", headers=H, json={"scope": "mine"}))
        self.assertEqual(sorted(r["deleted"]), sorted(ids[1:]))
        self.assertEqual(c.post("/api/v1/cleanup", headers=H, json={"session_id": ids[0]}).status_code, 404)
        self.assertEqual(sorted(runner.cleaned), sorted(ids))

    def test_per_user_and_global_quotas(self):
        _, c, _ = make_app(runner=FakeRunner(), MAX_SESSIONS_PER_USER=2, MAX_CONCURRENT_SESSIONS=3)
        mk = lambda user, i: c.post("/api/v1/analyze", headers={**H, "X-End-User": user}, json={"files": [f("a.py", f"x={i}")]})
        self.assertEqual([mk("u1", 1).status_code, mk("u1", 2).status_code], [200, 200])
        r = mk("u1", 3)
        self.assertEqual((r.status_code, r.json["error"]["code"]), (429, "quota_exceeded"))
        self.assertEqual(mk("u2", 1).status_code, 200)
        r = mk("u3", 1)
        self.assertEqual((r.status_code, r.json["error"]["code"]), (429, "quota_exceeded"))

    def test_concurrent_run_limit_returns_busy(self):
        gate = threading.Event()
        from mindus_code_execution.runners.base import RunResult

        def slow(spec):
            gate.wait(5)
            return RunResult(exit_code=0, duration_s=0.1)
        _, c, eng = make_app(runner=FakeRunner(handler=slow), MAX_CONCURRENT_RUNS=1, RUN_QUEUE_WAIT_SECONDS=0)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("a", c.post("/api/v1/execute", headers=H, json={"files": [f("main.py", "x=1")]})))
        t.start()
        time.sleep(0.4)
        r = c.post("/api/v1/execute", headers={**H, "X-End-User": "u2"}, json={"files": [f("main.py", "x=2")]})
        gate.set(); t.join()
        self.assertEqual((r.status_code, r.json["error"]["code"]), (503, "busy"))
        self.assertEqual(out["a"].status_code, 200)

    def test_same_session_cannot_run_twice_concurrently(self):
        gate = threading.Event()
        from mindus_code_execution.runners.base import RunResult
        _, c, _ = make_app(runner=FakeRunner(handler=lambda s: (gate.wait(5), RunResult(exit_code=0, duration_s=0.1))[1]), MAX_CONCURRENT_RUNS=2)
        sid = result(c.post("/api/v1/analyze", headers=H, json={"files": [f("main.py", "x=1")]}))["session_id"]
        t = threading.Thread(target=lambda: c.post("/api/v1/execute", headers=H, json={"session_id": sid}))
        t.start(); time.sleep(0.4)
        r = c.post("/api/v1/execute", headers=H, json={"session_id": sid})
        gate.set(); t.join()
        self.assertEqual((r.status_code, r.json["error"]["code"]), (409, "conflict"))


class ProductionSafety(unittest.TestCase):
    PROD = dict(APP_ENV="production", MINDUS_FORGE_API_TOKEN="p" * 32, ADMIN_API_KEYS="adm:" + "a" * 32)

    def _h(self):
        return {"Authorization": "Bearer " + "p" * 32}

    def test_namespace_runner_refused_in_production(self):
        _, c, _ = make_app(RUNNER_BACKEND="namespace", **self.PROD)
        r = c.post("/api/v1/execute", headers=self._h(), json={"files": [f("main.py", "print(1)")]})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (503, "infrastructure_unavailable"))
        self.assertIn("développement", json.dumps(r.json, ensure_ascii=False))
        ready = c.get("/health/ready")
        self.assertEqual(ready.status_code, 503)
        self.assertEqual(ready.json["runner"]["state"], "misconfigured")

    def test_no_runner_says_no_secure_backend(self):
        _, c, _ = make_app(RUNNER_BACKEND="none", **self.PROD)
        r = c.post("/api/v1/execute", headers=self._h(), json={"files": [f("main.py", "print(1)")]})
        self.assertEqual(r.status_code, 503)
        self.assertIn("Aucun backend d'exécution sécurisé", r.json["error"]["message"])
        a = c.post("/api/v1/analyze", headers=self._h(), json={"files": [f("main.py", "print(1)")]})
        self.assertEqual(a.status_code, 200)                    # l'analyse statique reste utilisable

    def test_short_keys_refused_in_production(self):
        _, c, _ = make_app(APP_ENV="production", MINDUS_FORGE_API_TOKEN="short", RUNNER_BACKEND="none")
        self.assertEqual(c.get("/api/v1/capabilities", headers={"Authorization": "Bearer short"}).status_code, 503)

    def test_network_flag_requires_proxy(self):
        st = config.load_settings({"NETWORK_ACCESS_ENABLED": "true", "MINDUS_FORGE_API_TOKEN": "k" * 30})
        self.assertIn("DEPENDENCY_PROXY_MISSING", [p["code"] for p in st.blocking_problems("runner")])


class DockerRunnerContract(unittest.TestCase):
    """Le runner Docker n'est pas exécutable ici (pas de daemon Docker) : on vérifie la COMMANDE qu'il construirait."""

    def argv(self, **kw):
        st = config.load_settings({"DOCKER_RUNTIME": kw.pop("runtime", ""), "DOCKER_INSTALL_NETWORK": "mce-install", "DOCKER_SECCOMP_PROFILE": kw.pop("seccomp", "")})
        spec = RunSpec(run_id="r1", session_id="ses_abcdefgh12", runtime=kw.pop("runtime_kind", "python"), argv=["python3", "main.py"], memory_mb=128, cpus=0.5,
                       max_processes=32, **kw)
        return build_run_argv(st, spec, "mce-run-test")

    def test_mandatory_hardening_flags(self):
        a = self.argv()
        joined = " ".join(a)
        for needle in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges:true", "--user 10001:10001",
                       "--memory 128m", "--memory-swap 128m", "--cpus 0.5", "--pids-limit 32", "--pull never", "--init"):
            self.assertIn(needle, joined)
        self.assertNotIn("--privileged", a)
        self.assertNotIn("docker.sock", joined)
        self.assertNotIn("--network host", joined)
        self.assertNotIn("--pid host", joined)
        self.assertNotIn("--env-file", a)

    def test_no_host_filesystem_mount(self):
        a = self.argv(deps="ro")
        vols = [a[i + 1] for i, x in enumerate(a) if x in ("-v", "--volume", "--mount")]
        self.assertEqual(len(vols), 1)
        self.assertTrue(vols[0].startswith("mce-deps-") and vols[0].endswith(":/deps:ro"))     # volume Docker nommé, jamais un chemin hôte
        self.assertFalse(any(v.startswith("/") for v in vols))
        self.assertEqual([x for x in self.argv() if x in ("-v", "--volume", "--mount")], [])

    def test_workdir_is_bounded_tmpfs(self):
        a = " ".join(self.argv(disk_mb=48))
        self.assertIn("--tmpfs /work:rw,nosuid,nodev,size=48m", a)
        self.assertIn("--tmpfs /tmp:rw,noexec,nosuid,nodev", a)

    def test_environment_is_explicit_and_clean(self):
        a = self.argv(env={"GREETING": "hi"})
        envs = [a[i + 1] for i, x in enumerate(a) if x == "-e"]
        keys = {e.split("=")[0] for e in envs}
        self.assertIn("GREETING", keys)
        self.assertFalse({"FILESTUDIO_API_TOKEN", "API_KEYS", "SIGNING_SECRET", "MINDUS_FORGE_API_TOKEN", "RUNNER_API_TOKEN"} & keys)

    def test_install_phase_uses_dedicated_network_only(self):
        a = " ".join(self.argv(network="proxy", deps="rw"))
        self.assertIn("--network mce-install", a)
        self.assertNotIn("--network host", a)
        self.assertIn(":/deps:rw", a)

    def test_gvisor_runtime_and_seccomp_are_applied(self):
        a = " ".join(self.argv(runtime="runsc", seccomp="/etc/mce/seccomp.json"))
        self.assertIn("--runtime runsc", a)
        self.assertIn("seccomp=/etc/mce/seccomp.json", a)

    def test_user_argv_is_passed_as_separate_arguments_never_through_a_shell_string(self):
        st = config.load_settings({})
        evil = "main.py; rm -rf / #"
        a = build_run_argv(st, RunSpec(run_id="r", session_id="ses_abcdefgh12", runtime="python", argv=["python3", evil]), "n")
        self.assertEqual(a[-1], evil)
        self.assertEqual(a[-3:-1], ["sh", "python3"])

    def test_health_without_docker_is_not_faked(self):
        from mindus_code_execution.runners.docker import DockerRunner
        st = config.load_settings({"DOCKER_BIN": "/nonexistent/docker"})
        h = DockerRunner(st).health()
        self.assertEqual(h.state, "misconfigured")
        res = DockerRunner(st).run(RunSpec(run_id="r", session_id="ses_abcdefgh12", runtime="python", argv=["true"]))
        self.assertTrue(res.runner_error)


class ArchiveSafety(unittest.TestCase):
    def _tar(self, mutate):
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w") as t:
            mutate(t)
        return b.getvalue()

    def test_symlink_hardlink_device_and_traversal_rejected(self):
        def sym(t):
            ti = tarfile.TarInfo("evil"); ti.type = tarfile.SYMTYPE; ti.linkname = "/etc/passwd"; t.addfile(ti)

        def hard(t):
            ti = tarfile.TarInfo("evil"); ti.type = tarfile.LNKTYPE; ti.linkname = "/etc/passwd"; t.addfile(ti)

        def dev(t):
            ti = tarfile.TarInfo("dev"); ti.type = tarfile.CHRTYPE; t.addfile(ti)

        def trav(t):
            ti = tarfile.TarInfo("../x"); ti.size = 1; t.addfile(ti, io.BytesIO(b"x"))

        def absol(t):
            ti = tarfile.TarInfo("/etc/x"); ti.size = 1; t.addfile(ti, io.BytesIO(b"x"))
        for m in (sym, hard, dev, trav, absol):
            with self.assertRaises(ValueError, msg=m.__name__):
                validate_tar(self._tar(m), 10**6)

    def test_oversized_archive_rejected(self):
        def big(t):
            ti = tarfile.TarInfo("a"); ti.size = 5000; t.addfile(ti, io.BytesIO(b"x" * 5000))
        with self.assertRaises(ValueError):
            validate_tar(self._tar(big), 1000)


if __name__ == "__main__":
    unittest.main()
