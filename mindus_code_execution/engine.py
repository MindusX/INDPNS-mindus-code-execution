"""Execution Manager : orchestre analyse, installation de dépendances, exécution, tests, validation et aperçu.
Ne lance jamais de code utilisateur lui-même : tout passe par le runner isolé."""
from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import urlparse

from . import analysis as A
from . import dependencies as D
from . import error_extract as E
from . import languages as L
from . import results as R
from . import testing_engine as T
from .errors import (BadRequest, Busy, BlockedBySecurity, BudgetExceeded, Conflict, InfrastructureUnavailable, NotFound,
                     Unsupported)
from .logging_setup import session_id_var
from .metrics import Metrics
from .runners.base import RunResult, Runner, RunSpec
from .security import Project, SecurityEvents, sanitize_env
from .sessions import PreviewStore, Session, SessionStore
from .version import API_VERSION, __version__

logger = logging.getLogger("mce.engine")
TOOLS = ["code_analyze", "code_execute", "code_install_dependencies", "code_run_tests", "code_fix_errors", "code_preview",
         "code_get_report", "code_cleanup"]


@dataclass
class Ctx:
    request_id: str
    principal: str
    end_user: str

    @property
    def owner(self) -> str:
        return f"{self.principal}:{self.end_user}"


def _tail(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else "[…]\n" + s[-n:]


class Engine:
    def __init__(self, settings, runner: Runner, metrics: Optional[Metrics] = None, events: Optional[SecurityEvents] = None):
        self.settings, self.runner = settings, runner
        self.metrics = metrics or Metrics()
        self.events = events or SecurityEvents()
        self.store = SessionStore(settings, on_remove=self._on_session_removed)
        self.previews = PreviewStore(settings.preview_ttl_seconds)
        self._sem = threading.BoundedSemaphore(settings.max_concurrent_runs)
        self._inflight = 0
        self._inflight_lock = threading.Lock()

    # ------------------------------------------------------------------ infrastructure
    def _on_session_removed(self, s: Session) -> None:
        self.previews.delete_for_session(s.id)
        self.runner.cleanup_session(s.id)
        self.metrics.inc("sessions_removed")

    def _health(self):
        return self.runner.health()

    def _require_runner(self, runtime: str, language: str):
        h = self._health()
        if not h.available:
            self.metrics.inc("infra_unavailable")
            raise InfrastructureUnavailable(f"Aucun backend d'exécution sécurisé n'est disponible (runner {h.state} : {h.detail}).",
                                            details=[{"runner": h.to_dict()}])
        if h.languages and language not in h.languages:
            raise Unsupported(f"Le langage « {language} » n'est pas disponible sur ce runner (disponibles : {', '.join(h.languages)}).")
        return h

    def _require_for(self, sess: Session, check: str, op: str, runtime, language: str):
        """Comme _require_runner, mais enregistre l'indisponibilité dans la session (le rapport ne dira jamais « non exécuté » à tort)."""
        try:
            return self._require_runner(runtime, language)
        except InfrastructureUnavailable as exc:
            sess.record_check(check, R.check_record(check, R.INFRA, {"reason": exc.message}, extra={"reason": exc.message}))
            sess.log(op, R.INFRA)
            raise

    def _ts_info(self) -> dict:
        h = self._health()
        return (h.runtime or {}).get("typescript", {}) if h.available else {}

    def _limits(self, timeout: Optional[int], resources: Optional[dict], default_timeout: Optional[int] = None) -> dict:
        s = self.settings
        res = resources or {}
        return {"timeout_s": max(1, min(int(timeout or default_timeout or s.execution_timeout), s.max_execution_timeout)),
                "memory_mb": max(16, min(int(res.get("memory_mb") or s.default_memory_mb), s.max_memory_mb)),
                "cpus": max(0.1, min(float(res.get("cpus") or s.default_cpu), s.max_cpu)),
                "max_processes": max(4, min(int(res.get("max_processes") or s.max_processes), s.max_processes))}

    def _spec(self, sess: Session, plan, project: Project, kind: str, limits: dict, env=None, stdin="", deps="none", network="none",
              tmp_mb=32, disk_mb=None, files_override: Optional[Project] = None) -> RunSpec:
        s = self.settings
        proj = files_override if files_override is not None else project
        return RunSpec(run_id=uuid.uuid4().hex[:12], session_id=sess.id, runtime=plan.runtime, argv=plan.argv,
                       files_tar=proj.to_tar(plan.extra_files), env=env or {}, stdin=stdin, kind=kind, timeout_s=limits["timeout_s"],
                       memory_mb=limits["memory_mb"], cpus=limits["cpus"], max_processes=limits["max_processes"],
                       max_output_bytes=s.max_output_kb * 1024, max_file_bytes=s.max_file_size_mb * 1024 * 1024,
                       disk_mb=disk_mb or s.max_disk_mb, tmp_mb=tmp_mb, network=network, deps=deps,
                       proxy_url=s.dependency_proxy_url, install_network=s.docker_install_network)

    def _run(self, sess: Session, spec: RunSpec) -> RunResult:
        if sess.runner_seconds >= self.settings.project_time_budget_seconds:
            raise BudgetExceeded("Budget de temps d'exécution du projet épuisé. Consultez le rapport final.",
                                 details=[{"session_id": sess.id, "used_seconds": round(sess.runner_seconds, 1),
                                           "budget_seconds": self.settings.project_time_budget_seconds}])
        if not self._sem.acquire(timeout=self.settings.run_queue_wait_seconds):
            self.metrics.inc("busy")
            raise Busy("Le service d'exécution est occupé. Réessayez dans un instant.", headers={"Retry-After": "5"})
        with self._inflight_lock:
            self._inflight += 1
        try:
            rr = self.runner.run(spec)
        finally:
            with self._inflight_lock:
                self._inflight -= 1
            self._sem.release()
        sess.runner_seconds += max(rr.duration_s, 0.0)
        sess.isolation = rr.isolation or sess.isolation
        h = self._health()
        sess.production_grade = h.production_grade
        ok = rr.exit_code == 0 and not rr.timed_out and not rr.runner_error
        self.metrics.run_done(rr.duration_s, ok)
        if rr.runner_error:
            self.metrics.runner_error(rr.runner_error)
        return rr

    def _infra(self, sess: Session, check: str, rr: RunResult, op: str):
        sess.record_check(check, R.check_record(check, R.INFRA, {"reason": rr.runner_error}, extra={"reason": rr.runner_error}))
        sess.log(op, R.INFRA)
        raise InfrastructureUnavailable(f"Le runner n'a pas pu exécuter la demande : {rr.runner_error}",
                                        details=[{"runner": self._health().to_dict()}])

    # ------------------------------------------------------------------ sessions
    @contextlib.contextmanager
    def _session(self, ctx: Ctx, req: dict, language_hint: Optional[str] = None, need_files: bool = True):
        sid, files = req.get("session_id"), req.get("files")
        if sid:
            sess = self.store.get(ctx.owner, sid)
        else:
            if files is None:
                raise BadRequest("Fournissez « files » (nouveau projet) ou « session_id » (projet déjà envoyé).")
            project = Project.from_request(files, self.settings, self.events, ctx.owner)
            if not project.files:
                raise BadRequest("Le projet ne contient aucun fichier.")
            sess = self.store.create(ctx.owner, project)
            self.metrics.inc("sessions_created")
            files = None
        if not sess.lock.acquire(blocking=False):
            raise Conflict("Une opération est déjà en cours sur cette session.")
        token = session_id_var.set(sess.id)
        try:
            if files is not None:
                new = Project.from_request(files, self.settings, self.events, ctx.owner)
                sess.apply_snapshot(new, self.settings.max_repair_attempts)
            if req.get("required_checks"):
                sess.required_checks = list(dict.fromkeys(req["required_checks"]))
            sus = sess.project.scan_suspicious()
            if sus and sus != sess.suspicious:
                sess.suspicious = sus
                self.events.record("suspicious_content", ctx.owner, "; ".join(sus)[:250], sess.id)
            lang_name = L.canonical(req.get("language")) or sess.language
            if not lang_name:
                lang_name = L.detect_language(sess.project)
            elif req.get("language") and not L.canonical(req.get("language")):
                raise Unsupported(f"Langage non pris en charge : {req.get('language')}.")
            sess.language = lang_name
            yield sess, sess.project, L.get(lang_name)
        finally:
            session_id_var.reset(token)
            sess.touch()
            sess.lock.release()

    def _entry(self, lang, project, req) -> Optional[str]:
        return L.detect_entry(lang, project, req.get("entrypoint"))

    # ------------------------------------------------------------------ dépendances
    def _plan(self, sess, lang, project, extra=None) -> D.DepPlan:
        eco_lang = lang.name if lang.dep_ecosystem else None
        plan = D.build_plan(project, eco_lang, extra, self.settings)
        if plan.blocked:
            sess.blocked = True
            self.events.record("dependency_blocked", sess.owner, "; ".join(f.code for f in plan.blocked)[:200], sess.id)
        return plan

    @staticmethod
    def _plan_hash(plan: D.DepPlan, project: Project) -> str:
        h = hashlib.sha256(((plan.ecosystem or "") + "|" + "|".join(sorted(plan.packages))).encode())
        if plan.use_lock and plan.lock_file:
            h.update(project.files.get(plan.lock_file, b""))
        return h.hexdigest()[:16]

    def _install_spec(self, sess, plan: D.DepPlan, project: Project, timeout: int):
        s = self.settings
        limits = self._limits(timeout, {"memory_mb": min(s.max_memory_mb * 2, 1024), "cpus": s.max_cpu}, default_timeout=s.install_timeout)
        limits["timeout_s"] = max(10, min(int(timeout or s.install_timeout), s.install_timeout))
        limits["memory_mb"] = max(limits["memory_mb"], 512)
        if plan.ecosystem == "python":
            argv = ["python3", "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check", "--no-input", "--only-binary=:all:",
                    "--upgrade", "--target", "/deps/py"]
            if s.pip_index_url:
                argv += ["--index-url", s.pip_index_url]
                if s.pip_index_url.startswith("http://"):
                    argv += ["--trusted-host", urlparse(s.pip_index_url).hostname or ""]
            argv += plan.packages
            pl = L.Plan("python", argv)
            inst = Project({})
        else:
            files = {"package.json": D.synthetic_package_json(plan)}
            if plan.use_lock and plan.lock_file:
                files["package-lock.json"] = project.files[plan.lock_file]
            script = ('mkdir -p /deps/node && cp package.json /deps/node/ && { [ ! -f package-lock.json ] || cp package-lock.json /deps/node/; } '
                      '&& cd /deps/node && exec npm "$@"')
            argv = ["/bin/sh", "-c", script, "sh", "ci" if plan.use_lock else "install", "--ignore-scripts", "--no-audit", "--no-fund",
                    "--no-update-notifier"]
            if s.npm_registry_url:
                argv += ["--registry", s.npm_registry_url]
            pl = L.Plan("node", argv)
            inst = Project(files)
        return self._spec(sess, pl, inst, "install", limits, deps="rw", network="proxy", tmp_mb=256, disk_mb=64)

    def _install(self, ctx, sess, lang, project, plan: D.DepPlan, timeout=None) -> dict:
        """Installe les dépendances VÉRIFIÉES ; ne lève que pour un blocage de sécurité ou une panne d'infrastructure."""
        s = self.settings
        if plan.blocked:
            raise BlockedBySecurity("Dépendances refusées par la politique de sécurité.", details=[f.to_dict() for f in plan.blocked])
        if plan.empty:
            return {"status": "skipped", "reason": "no_dependencies", "installed": False, "ecosystem": plan.ecosystem}
        ph = self._plan_hash(plan, project)
        if sess.deps.get("hash") == ph and sess.deps.get("installed"):
            return {"status": "cached", "installed": True, "ecosystem": plan.ecosystem, "packages": len(plan.packages)}
        if not s.network_access_enabled:
            return {"status": "skipped", "reason": "network_disabled", "installed": False, "ecosystem": plan.ecosystem,
                    "packages": plan.packages[:50],
                    "message": "Installation désactivée par la politique du serveur (NETWORK_ACCESS_ENABLED=false) : aucun accès réseau n'est accordé."}
        self._require_runner(L.LANGS["python" if plan.ecosystem == "python" else "javascript"].name, "python" if plan.ecosystem == "python" else "javascript")
        spec = self._install_spec(sess, plan, project, timeout)
        rr = self._run(sess, spec)
        if rr.runner_error:
            self._infra(sess, "execution", rr, "install")
        ok = rr.exit_code == 0 and not rr.timed_out
        rep = {"status": "installed" if ok else "failed", "installed": ok, "ecosystem": plan.ecosystem, "packages": len(plan.packages),
               "duration_s": rr.duration_s, "exit_code": rr.exit_code, "timed_out": rr.timed_out}
        if ok:
            sess.deps = {"hash": ph, "installed": True, "ecosystem": plan.ecosystem, "packages": len(plan.packages), "at": time.time()}
        else:
            rep["failure_kind"] = "timeout" if rr.timed_out else "install_failed"
            rep["log_tail"] = _tail((rr.stderr or rr.stdout), 1500)
            m = re.search(r"No matching distribution found for ([^\s]+)|Could not find a version that satisfies the requirement ([^\s]+)|404 Not Found - GET [^\s]*/([^\s/]+)", rr.stderr + rr.stdout)
            if m:
                rep["hint"] = f"Paquet ou version introuvable : {next(g for g in m.groups() if g)}. Vérifiez le nom et la version (paquets binaires uniquement)."
        sess.log("install", rep["status"], rr.duration_s)
        return rep

    def _ensure_deps(self, ctx, sess, lang, project, extra, install: bool, timeout=None):
        """Retourne (rapport d'installation | None, mode de montage /deps, installation_impossible)."""
        if not lang.dep_ecosystem:
            return None, "none", False
        plan = self._plan(sess, lang, project, extra)
        if plan.blocked:
            raise BlockedBySecurity("Dépendances refusées par la politique de sécurité.", details=[f.to_dict() for f in plan.blocked])
        if plan.empty or not install:
            return None, "none", False
        rep = self._install(ctx, sess, lang, project, plan, timeout)
        if rep["status"] in ("installed", "cached"):
            return rep, "ro", False
        return rep, "none", True

    # ------------------------------------------------------------------ classification
    def _classify(self, rr: RunResult, lang_name: str, deps_unavailable: bool, project: Project):
        text = rr.stderr + "\n" + rr.stdout
        findings = E.extract(rr.stdout, rr.stderr, project, lang_name)
        kind = E.kind_of(text, rr.exit_code, rr.timed_out, rr.oom_killed, rr.output_limit_hit)
        if rr.exit_code == 0 and not rr.timed_out and not rr.output_limit_hit:
            kind = ""
        if kind == "dependency_error" and deps_unavailable:
            for f in findings:
                f.hint = ((f.hint + " ") if f.hint else "") + "Note : l'installation de dépendances est indisponible sur ce serveur ; utilisez uniquement la bibliothèque standard."
        if kind == "timeout" and not findings:
            findings.append(A.Finding("error", "runtime", "run.timeout", "Le programme n'a pas terminé dans le temps imparti.", "", 0, 0,
                                      "Boucle infinie ou attente bloquante ? Un serveur qui tourne en continu ne peut pas être validé par code_execute : testez-le avec des tests automatisés.", "runtime"))
        elif kind in ("memory_exceeded", "output_limit_exceeded", "process_limit", "disk_limit", "killed") and not findings:
            msgs = {"memory_exceeded": "Mémoire maximale dépassée.", "output_limit_exceeded": "Volume de sortie excessif : le programme a été arrêté.",
                    "process_limit": "Limite du nombre de processus atteinte.", "disk_limit": "Limite d'espace disque / de taille de fichier atteinte.",
                    "killed": f"Le programme a été arrêté par le système (code {rr.exit_code})."}
            findings.append(A.Finding("error", "runtime", f"run.{kind}", msgs[kind], "", 0, 0, "Réduisez la consommation de ressources du programme.", "runtime"))
        return kind, findings

    def _store_output(self, sess, name, rr: RunResult, findings, failures=None):
        sess.outputs[name] = {"stdout": rr.stdout, "stderr": rr.stderr, "exit_code": rr.exit_code,
                              "findings": [f.to_dict() for f in findings], "failures": failures or []}

    # ------------------------------------------------------------------ outils
    def analyze(self, ctx: Ctx, req: dict) -> dict:
        t0 = time.time()
        with self._session(ctx, req) as (sess, project, lang):
            entry = self._entry(lang, project, req)
            if lang.static and not entry:
                entry = next((p for p in project.paths if p.endswith((".html", ".htm"))), None) if lang.name == "html" else None
            plan = self._plan(sess, lang, project)
            rep = A.static_analyze(project, lang.name, entry, plan)
            skipped = list(rep.skipped)
            cp = L.check_plan(lang, project, self._ts_info())
            if cp:
                h = self._health()
                check_name = "js.syntax" if lang.name == "javascript" else "ts.compile"
                if not h.available or (h.languages and lang.name not in h.languages):
                    skipped.append({"check": check_name, "reason": f"vérification réelle indisponible : runner {h.state} ({h.detail})"})
                else:
                    try:
                        deps_mode, installed = "none", bool(sess.deps.get("installed"))
                        if installed:
                            deps_mode = "ro"
                        spec = self._spec(sess, cp, project, "check", self._limits(30, None), deps=deps_mode, tmp_mb=64)
                        rr = self._run(sess, spec)
                        sess.log("analyze:runner", "done", rr.duration_s)
                        if rr.runner_error:
                            skipped.append({"check": check_name, "reason": rr.runner_error})
                        else:
                            for f in E.extract(rr.stdout, rr.stderr, project, lang.name):
                                if not installed and f.check in ("ts.TS2307", "ts.TS7016") and plan.packages:
                                    f.severity = "warning"
                                    f.message += " (dépendances non installées : non vérifiable ici)"
                                f.source = "compile"
                                rep.findings.append(f)
                    except (BudgetExceeded, Busy) as exc:
                        skipped.append({"check": check_name, "reason": exc.message})
            rep.skipped = skipped
            counts = rep.counts()
            if plan.blocked:
                status = R.BLOCKED
            elif counts["errors"]:
                status = R.FAILED
            elif skipped:
                status = R.PARTIAL
            else:
                status = R.ANALYSIS_PASSED
            keys = [f.to_dict()["key"] for f in rep.findings if f.severity == "error"]
            sess.record_check("analysis", R.check_record("analysis", status, {**counts, "skipped": [x["check"] for x in skipped],
                                                                              "reason": "; ".join(x["reason"] for x in skipped)[:200] if skipped else ""},
                                                         keys, seconds=time.time() - t0))
            sess.log("analyze", status, time.time() - t0)
            order = {"error": 0, "warning": 1, "info": 2}
            fl = sorted(rep.findings, key=lambda f: (order.get(f.severity, 3), f.file, f.line))
            sess.outputs["analysis"] = {"stdout": "", "stderr": "", "exit_code": None, "findings": [f.to_dict() for f in fl[:200]], "failures": []}
            self.metrics.inc("analyses")
            return {"status": status, "session_id": sess.id, "attempt": sess.attempt["attempt"], "language": lang.name,
                    "files_analyzed": rep.files_analyzed, "summary": {**counts, "skipped_checks": skipped},
                    "findings": [f.to_dict() for f in fl[:200]], "findings_truncated": len(fl) > 200,
                    "dependencies": plan.summary(), "structure": rep.structure, "duration_s": round(time.time() - t0, 3)}

    def install_dependencies(self, ctx: Ctx, req: dict) -> dict:
        t0 = time.time()
        with self._session(ctx, req) as (sess, project, lang):
            if not lang.dep_ecosystem:
                raise Unsupported(f"Le langage « {lang.name} » n'a pas de dépendances à installer.")
            plan = self._plan(sess, lang, project, req.get("dependencies"))
            if plan.blocked:
                sess.log("install", R.BLOCKED)
                raise BlockedBySecurity("Dépendances refusées par la politique de sécurité : aucun paquet n'a été installé.",
                                        details=[f.to_dict() for f in plan.blocked])
            rep = self._install(ctx, sess, lang, project, plan, req.get("timeout"))
            status = {"installed": "execution_passed", "cached": "execution_passed", "skipped": R.PARTIAL, "failed": R.FAILED}[rep["status"]]
            rep.update({"session_id": sess.id, "attempt": sess.attempt["attempt"], "plan": plan.summary(),
                        "outcome": {"installed": "dependencies_installed", "cached": "dependencies_installed", "skipped": "not_installed",
                                    "failed": "install_failed"}[rep["status"]]})
            rep["status"] = rep["status"]
            sess.log("install", rep["status"], time.time() - t0)
            return rep

    def execute(self, ctx: Ctx, req: dict) -> dict:
        t0 = time.time()
        with self._session(ctx, req) as (sess, project, lang):
            if lang.static:
                raise Unsupported(f"« {lang.name} » est un langage statique : utilisez code_analyze et code_preview (rien à exécuter).")
            h = self._require_for(sess, "execution", "execute", lang.runtime, lang.name)
            entry = self._entry(lang, project, req)
            if not entry or not project.has(entry):
                raise BadRequest(f"Point d'entrée introuvable{(' : ' + entry) if entry else ''}. Indiquez « entrypoint » (ex. main.py).",
                                 code="entrypoint_not_found")
            env = sanitize_env(req.get("env"))
            limits = self._limits(req.get("timeout"), req.get("resources"))
            inst, deps_mode, deps_unavail = self._ensure_deps(ctx, sess, lang, project, req.get("dependencies"), req.get("install_dependencies", True))
            plan = L.exec_plan(lang, entry, req.get("args") or [], project, self._ts_info())
            rr = self._run(sess, self._spec(sess, plan, project, "exec", limits, env=env, stdin=req.get("stdin") or "", deps=deps_mode,
                                            tmp_mb=64 if lang.name == "typescript" else 32))
            if rr.runner_error:
                self._infra(sess, "execution", rr, "execute")
            kind, findings = self._classify(rr, lang.name, deps_unavail, project)
            ok = rr.exit_code == 0 and not rr.timed_out and not rr.output_limit_hit and not rr.oom_killed
            status = R.EXECUTION_PASSED if ok else R.FAILED
            keys = [f.to_dict()["key"] for f in findings]
            sess.record_check("execution", R.check_record("execution", status, {"exit_code": rr.exit_code, "failure_kind": kind, "errors": len(findings)},
                                                          keys, seconds=rr.duration_s))
            self._store_output(sess, "execution", rr, findings)
            sess.log("execute", status, rr.duration_s)
            self.metrics.inc("executions")
            out = {"status": status, "session_id": sess.id, "attempt": sess.attempt["attempt"], "language": lang.name, "entrypoint": entry,
                   "exit_code": rr.exit_code, "stdout": rr.stdout, "stderr": rr.stderr, "stdout_truncated": rr.stdout_truncated,
                   "stderr_truncated": rr.stderr_truncated, "execution_time": rr.duration_s, "timed_out": rr.timed_out,
                   "failure_kind": kind or None, "errors": [f.to_dict() for f in findings[:30]], "install": inst,
                   "limits": {k: limits[k] for k in ("timeout_s", "memory_mb", "cpus", "max_processes")}, "network": "disabled",
                   "isolation": rr.isolation}
            return out

    def run_tests(self, ctx: Ctx, req: dict) -> dict:
        t0 = time.time()
        with self._session(ctx, req) as (sess, project, lang):
            return self._tests(ctx, sess, project, lang, req, t0)

    def _tests(self, ctx, sess, project, lang, req, t0) -> dict:
        if lang.static:
            raise Unsupported(f"« {lang.name} » est un langage statique : il n'a pas de tests exécutables.")
        self._require_for(sess, "tests", "tests", lang.runtime, lang.name)
        fw = L.detect_framework(lang, project, req.get("framework", "auto"))
        paths = []
        for p in req.get("test_paths") or []:
            from .security import normalize_path
            try:
                paths.append(normalize_path(p))
            except ValueError:
                raise BadRequest(f"Chemin de test invalide : {p!r}")
        cmd = req.get("command")
        plan = L.test_plan(lang, project, fw, paths, cmd, self._ts_info())
        limits = self._limits(req.get("timeout"), req.get("resources"), default_timeout=min(self.settings.max_execution_timeout, max(self.settings.execution_timeout, 30)))
        env = sanitize_env(req.get("env"))
        inst, deps_mode, deps_unavail = self._ensure_deps(ctx, sess, lang, project, None, req.get("install_dependencies", True))
        rr = self._run(sess, self._spec(sess, plan, project, "test", limits, env=env, deps=deps_mode, tmp_mb=64))
        if rr.runner_error:
            self._infra(sess, "tests", rr, "tests")
        rep = T.parse(plan.framework or fw, rr.exit_code, rr.stdout, rr.stderr)
        kind, findings = self._classify(rr, lang.name, deps_unavail, project)
        runner_missing = rr.exit_code == 127 or bool(re.search(r"No module named '?(pytest|_pytest)|jest: not found|vitest: not found|npm error.*could not determine executable|npx.*not found|jest not installed", rr.stderr + rr.stdout))
        not_applicable = False
        if runner_missing and not rep.executed:
            status, kind = R.FAILED, "test_runner_unavailable"
            rep.note = f"Le framework « {rep.framework} » n'est pas disponible dans l'environnement (ajoutez-le aux dépendances ou choisissez un autre framework)."
        elif rr.timed_out or rr.output_limit_hit or rr.oom_killed:
            status = R.FAILED
        elif rep.parsed and rep.executed and not rep.failed and not rep.errors and rr.exit_code in (0, None):
            status, kind = R.TESTS_PASSED, ""
        elif rep.failed or rep.errors:
            status, kind = R.FAILED, "test_failures"
        elif rep.parsed and not rep.executed:
            status, kind = R.PARTIAL, "no_tests_found"
            rep.note = "Aucun test n'a été exécuté : le projet n'est pas vérifié par des tests."
            not_applicable = bool(req.get("allow_no_tests"))
        elif rr.exit_code not in (0, None):
            status, kind = R.FAILED, kind or "test_runner_error"
        else:
            status, kind = R.PARTIAL, "report_unreadable"
            rep.note = "La sortie du framework de tests n'a pas pu être lue : résultat non concluant."
        keys = [f.to_dict()["key"] for f in findings] + [f"test:{x['name']}" for x in rep.failures]
        sess.record_check("tests", R.check_record("tests", status, {**rep.to_dict(), "failure_kind": kind or None, "reason": rep.note},
                                                  keys, applicable=True, seconds=rr.duration_s, extra={"not_applicable": not_applicable}))
        self._store_output(sess, "tests", rr, findings, rep.failures)
        sess.log("tests", status, rr.duration_s)
        self.metrics.inc("test_runs")
        return {"status": status, "session_id": sess.id, "attempt": sess.attempt["attempt"], "language": lang.name, "framework": rep.framework,
                "tests": rep.to_dict(), "failures": rep.failures[:50], "cases": rep.cases[:300], "exit_code": rr.exit_code,
                "failure_kind": kind or None, "duration_s": rr.duration_s, "execution_time": rr.duration_s,
                "stdout": _tail(rr.stdout, 6000), "stderr": _tail(rr.stderr, 4000), "errors": [f.to_dict() for f in findings[:30]],
                "install": inst, "note": rep.note or None, "isolation": rr.isolation}

    # ------------------------------------------------------------------ pipeline de validation (une tentative)
    def validate(self, ctx: Ctx, req: dict) -> dict:
        t0 = time.time()
        req = dict(req)
        checks_req = req.pop("checks", None)
        fw = req.pop("framework", "auto")
        timeout, resources, inst = req.pop("timeout", None), req.pop("resources", None), req.pop("install_dependencies", True)
        a = self.analyze(ctx, req)
        sid = a["session_id"]
        base = {"session_id": sid}
        sess = self.store.get(ctx.owner, sid)
        out = {"session_id": sid, "attempt": a["attempt"], "language": a["language"], "analysis": _compact_analysis(a)}
        lang = L.get(a["language"])
        has_tests = a["structure"].get("has_tests")
        required = sess.required_checks or list(self.settings.required_checks)
        wanted = list(checks_req) if checks_req else ["analysis", "execution"] + (["tests"] if has_tests else [])
        for c in required:
            if c not in wanted:
                wanted.append(c)
        syntax_errors = any(f["check"].endswith("syntax") or f["check"].startswith(("python.syntax", "node.SyntaxError")) for f in a["findings"] if f["severity"] == "error")
        skipped = []
        entry = a["structure"].get("entrypoint")

        def na(name, reason):
            with sess.lock:
                sess.record_check(name, R.check_record(name, R.PARTIAL, {"reason": reason}, applicable=False))
            skipped.append({"check": name, "reason": reason})

        if "execution" in wanted:
            if lang.static:
                na("execution", f"« {lang.name} » est statique : rien à exécuter (voir code_preview)")
            elif a["status"] == R.BLOCKED:
                skipped.append({"check": "execution", "reason": "bloqué par la politique de sécurité"})
            elif syntax_errors:
                skipped.append({"check": "execution", "reason": "erreurs de syntaxe : corrigez-les d'abord"})
            elif not entry and has_tests:
                na("execution", "aucun point d'entrée : projet de type bibliothèque, validé par ses tests")
            else:
                try:
                    out["execution"] = _compact_exec(self.execute(ctx, {**base, "timeout": timeout, "resources": resources, "install_dependencies": inst}))
                except InfrastructureUnavailable as exc:
                    out["execution"] = {"status": R.INFRA, "error": exc.message}
                except (BadRequest, BlockedBySecurity, BudgetExceeded, Busy) as exc:
                    out["execution"] = {"status": R.BLOCKED if isinstance(exc, BlockedBySecurity) else R.FAILED, "error": exc.message, "code": exc.code}
        if "tests" in wanted:
            if lang.static:
                na("tests", f"« {lang.name} » est statique : pas de tests exécutables")
            elif a["status"] == R.BLOCKED:
                skipped.append({"check": "tests", "reason": "bloqué par la politique de sécurité"})
            elif syntax_errors:
                skipped.append({"check": "tests", "reason": "erreurs de syntaxe : corrigez-les d'abord"})
            else:
                try:
                    out["tests"] = _compact_tests(self.run_tests(ctx, {**base, "framework": fw, "timeout": timeout, "resources": resources,
                                                                     "install_dependencies": inst}))
                except InfrastructureUnavailable as exc:
                    out["tests"] = {"status": R.INFRA, "error": exc.message}
                except (BadRequest, BlockedBySecurity, BudgetExceeded, Busy, Unsupported) as exc:
                    out["tests"] = {"status": R.BLOCKED if isinstance(exc, BlockedBySecurity) else R.FAILED, "error": exc.message, "code": exc.code}
        sess = self.store.get(ctx.owner, sid)
        report = R.build_report(sess, self.settings, self._health(), self.events.counts())
        out.update({"validation": report["validation"], "comparison": report["comparison"], "skipped": skipped,
                    "errors_report": None, "timing": report["timing"], "duration_s": round(time.time() - t0, 3)})
        if not report["validation"]["validated"]:
            out["errors_report"] = self._errors_for_session(sess)
        self.metrics.inc("validations")
        return out

    # ------------------------------------------------------------------ correction : rapport structuré (aucune « magie »)
    def _errors_for_session(self, sess: Session) -> dict:
        findings, failures = [], []
        for name, o in sess.outputs.items():
            for d in o.get("findings", []):
                if d.get("severity") == "error":
                    findings.append(A.Finding(d["severity"], d["category"], d["check"], d["message"], d.get("file", ""), d.get("line", 0), d.get("column", 0),
                                              d.get("hint", ""), d.get("source", "")))
            failures += o.get("failures", [])
        uniq, seen = [], set()
        for f in findings:
            k = f.to_dict()["key"]
            if k not in seen:
                seen.add(k); uniq.append(f)
        return E.build_error_report(uniq, sess.project, failures)

    def analyze_errors(self, ctx: Ctx, req: dict) -> dict:
        sid = req.get("session_id")
        stdout, stderr = req.get("stdout") or "", req.get("stderr") or ""
        project, sess = None, None
        if sid:
            sess = self.store.get(ctx.owner, sid)
            project = sess.project
        elif req.get("files") is not None:
            project = Project.from_request(req["files"], self.settings, self.events, ctx.owner)
        if sess and not (stdout or stderr):
            rep = self._errors_for_session(sess)
            if not rep["findings"] and sess.attempt["checks"]:
                rep["note"] = "Aucune erreur enregistrée pour la tentative courante : " + rep["note"]
        else:
            lang = L.canonical(req.get("language")) or (sess.language if sess else "")
            rep = E.build_error_report(E.extract(stdout, stderr, project, lang), project,
                                       T.parse_unittest(stdout, stderr).failures if "unittest" in (stdout + stderr) else None)
        rep["session_id"] = sess.id if sess else None
        self.metrics.inc("error_reports")
        return rep

    def put_files(self, ctx: Ctx, sid: str, req: dict) -> dict:
        sess = self.store.get(ctx.owner, sid)
        if not sess.lock.acquire(blocking=False):
            raise Conflict("Une opération est déjà en cours sur cette session.")
        try:
            before = sess.project
            merged = before.merged(req.get("files") or [], req.get("delete") or [], self.settings, self.events, ctx.owner)
            changed = merged.hash() != before.hash()
            if changed:
                sess.apply_snapshot(merged, self.settings.max_repair_attempts)
            paths_changed = sorted({p for p in set(merged.files) | set(before.files) if merged.files.get(p) != before.files.get(p)})
        finally:
            sess.lock.release()
        out = {"session_id": sess.id, "attempt": sess.attempt["attempt"], "changed": changed, "changed_files": paths_changed[:200]}
        if req.get("rerun"):
            out["validation_run"] = self.validate(ctx, {"session_id": sess.id, "checks": req.get("checks")})
        return out

    # ------------------------------------------------------------------ aperçu
    def preview(self, ctx: Ctx, req: dict) -> dict:
        with self._session(ctx, req) as (sess, project, lang):
            html = [p for p in project.paths if p.lower().endswith((".html", ".htm")) and "node_modules/" not in p]
            entry = req.get("entrypoint") or ("index.html" if project.has("index.html") else (html[0] if html else None))
            if not entry or not project.has(entry) or not entry.lower().endswith((".html", ".htm")):
                server = any(project.has(p) for p in ("app.py", "main.py", "server.js", "index.js", "package.json"))
                raise Unsupported("Aperçu impossible : aucun fichier HTML d'entrée." + (
                    " Les applications serveur (Flask, Express…) ne sont pas prévisualisées dans la v1 : validez-les avec code_execute / code_run_tests."
                    if server else " Indiquez « entrypoint » (ex. index.html)."))
            findings = [f for f in A.web_checks(project) if f.severity in ("error", "warning")]
            rec = self.previews.create(ctx.owner, sess.id, project, entry)
            base = self.settings.preview_public_url or self.settings.public_url
            url = f"{base}/preview/{rec['id']}/{rec['token']}/{entry}"
            sess.log("preview", "created")
            self.metrics.inc("previews")
            return {"preview_id": rec["id"], "url": url, "session_id": sess.id, "entry": entry, "expires_at": rec["expires"],
                    "sandboxed": True, "network_from_page": "blocked (CSP connect-src 'none')",
                    "issues": [f.to_dict() for f in findings[:30]],
                    "note": "Aperçu statique servi avec une politique CSP stricte (aucune requête réseau depuis la page). Ouvrez-le dans une iframe sandbox."}

    # ------------------------------------------------------------------ rapports, nettoyage, état
    def session_info(self, ctx: Ctx, sid: str) -> dict:
        s = self.store.get(ctx.owner, sid)
        req = s.required_checks or list(self.settings.required_checks)
        return {"session_id": s.id, "language": s.language, "attempt": s.attempt["attempt"], "created": s.created, "expires_at": s.expires_at,
                "busy": s.lock.locked(), "files": len(s.project.files), "snapshot": s.project.hash(),
                "validation": R.compute_validation(R.merged_checks(s), req)}

    def report(self, ctx: Ctx, sid: str) -> dict:
        s = self.store.get(ctx.owner, sid)
        return R.build_report(s, self.settings, self._health(), self.events.counts())

    def cleanup(self, ctx: Ctx, req: dict) -> dict:
        scope = req.get("scope", "session")
        if scope == "session":
            sid = req.get("session_id")
            if not sid:
                raise BadRequest("« session_id » est obligatoire avec scope=session.")
            if not self.store.delete(ctx.owner, sid):
                raise NotFound("Session introuvable ou expirée.")
            return {"deleted": [sid], "scope": scope}
        ids = self.store.delete_mine(ctx.owner, expired_only=(scope == "expired"))
        return {"deleted": ids, "scope": scope}

    def capabilities(self) -> dict:
        h = self._health()
        langs = []
        for name, l in L.LANGS.items():
            langs.append({"name": name, "runtime": l.runtime, "runtime_version": l.version, "static": l.static,
                          "dependency_ecosystem": l.dep_ecosystem, "test_frameworks": list(l.test_frameworks),
                          "available": bool(l.static or (h.available and (not h.languages or name in h.languages))), "notes": l.notes})
        return {"service": "mindus-code-execution", "version": __version__, "api_version": API_VERSION, "tools": TOOLS, "languages": langs,
                "planned_languages": L.PLANNED, "statuses": list(R.STATUSES), "runner": {"state": h.state, "detail": h.detail, "isolation": h.isolation,
                                                                                         "production_grade": h.production_grade},
                "limits": self.settings.limits(), "network": self.settings.public_summary()["network"],
                "workflow": self.settings.public_summary()["workflow"], "required_checks_default": list(self.settings.required_checks)}

    def ready(self) -> dict:
        h = self._health()
        problems = [p for p in self.settings.problems() if p["blocking"]]
        service_ok = not [p for p in problems if p["scope"] == "service"]
        return {"ready": service_ok and h.available, "service": "ok" if service_ok else "misconfigured",
                "runner": {"state": h.state, "detail": h.detail, "isolation": h.isolation, "production_grade": h.production_grade},
                "problems": [{"code": p["code"], "message": p["message"]} for p in problems]}

    def admin_health(self, key_store) -> dict:
        h = self._health()
        with self._inflight_lock:
            inflight = self._inflight
        return {"api": "ok", "version": __version__, "authentication": {"operational": key_store.has_users, "user_keys": len(self.settings.all_user_keys),
                                                                          "admin_keys": len(self.settings.admin_keys)},
                "runner": {**h.to_dict(), "backend": self.settings.runner_backend}, "languages_available": h.languages,
                "capacity": {"max_concurrent_runs": self.settings.max_concurrent_runs, "runs_in_flight": inflight,
                             "sessions": self.store.stats(), "previews": self.previews.count()},
                "configuration": self.settings.public_summary(),
                "configuration_problems": [{"code": p["code"], "message": p["message"], "blocking": p["blocking"]} for p in self.settings.problems()],
                "statistics": self.metrics.snapshot(), "security_events": self.events.counts(),
                "recent_security_events": [{k: v for k, v in e.items() if k != "owner"} for e in self.events.recent(20)]}


def _compact_analysis(a: dict) -> dict:
    return {"status": a["status"], "summary": a["summary"], "findings": [f for f in a["findings"] if f["severity"] != "info"][:60],
            "dependencies": {k: a["dependencies"][k] for k in ("ecosystem", "files", "packages")}}


def _compact_exec(e: dict) -> dict:
    return {"status": e["status"], "exit_code": e["exit_code"], "execution_time": e["execution_time"], "failure_kind": e["failure_kind"],
            "stdout": _tail(e["stdout"], 3000), "stderr": _tail(e["stderr"], 3000), "errors": e["errors"][:15], "install": e.get("install")}


def _compact_tests(t: dict) -> dict:
    return {"status": t["status"], "framework": t["framework"], "tests": t["tests"], "failures": t["failures"][:20], "failure_kind": t["failure_kind"],
            "note": t["note"], "stderr": _tail(t["stderr"], 1500)}
