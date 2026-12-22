"""Runner Docker : un conteneur NEUF par exécution, durci, sans réseau, sans montage de l'hôte.

Choix de conception (voir SECURITY.md) :
  - le projet est envoyé par l'entrée standard (tar) et extrait dans un tmpfs : AUCUN dossier de l'hôte n'est monté ;
  - le seul stockage persistant est un VOLUME DOCKER nommé par session pour les dépendances (/deps), jamais un chemin hôte ;
  - --network none par défaut ; l'installation de dépendances utilise un réseau Docker dédié (DOCKER_INSTALL_NETWORK) dont
    la seule sortie est le proxy de dépendances ; pip/npm y sont pointés vers ce proxy, scripts d'installation désactivés ;
  - --read-only, --cap-drop ALL, no-new-privileges, utilisateur non root, limites mémoire/CPU/processus/fichiers/disque ;
  - runtime configurable (DOCKER_RUNTIME=runsc pour gVisor, kata…) : un conteneur runc partage le noyau de l'hôte, c'est
    une limite connue, documentée, et la raison pour laquelle gVisor/microVM sont recommandés pour du code hostile.
Le socket Docker n'est JAMAIS donné à un conteneur d'exécution ; seul ce processus runner (sur l'hôte) y accède.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import time
import uuid
from typing import List, Optional

from .base import (AVAILABLE, MISCONFIGURED, UNAVAILABLE, CachedHealth, RunResult, Runner, RunnerHealth, RunSpec,
                   base_env)
from .streams import run_streaming
from .tarutil import append_to_tar, empty_tar

logger = logging.getLogger("mce.runner.docker")

SANDBOX_UID = 10001
EXTRA_PATH = "/opt/tools/node_modules/.bin"
BOOT = 'tar -xf - -C /work --no-same-owner --no-same-permissions && cd /work && exec "$@" {stdin}'
TYPE_ROOTS = "/opt/tools/node_modules/@types"
_NAME_OK = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")


def image_for(settings, runtime: str) -> str:
    return settings.docker_node_image if runtime == "node" else settings.docker_python_image


def build_run_argv(settings, spec: RunSpec, name: str, extra_tar_stdin: bool = False) -> List[str]:
    """Construit la commande `docker run`. Fonction pure : testée sans Docker (flags de sécurité vérifiés un par un)."""
    mem = f"{int(spec.memory_mb)}m"
    net = "none"
    if spec.network == "proxy":
        net = spec.install_network or settings.docker_install_network
    env = base_env(spec, EXTRA_PATH)
    stdin_redir = "< /work/.mce-stdin" if extra_tar_stdin else "< /dev/null"
    argv = [settings.docker_bin, "run", "-i", "--name", name, "--pull", "never", "--init",
            "--network", net,
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--user", f"{SANDBOX_UID}:{SANDBOX_UID}",
            "--memory", mem, "--memory-swap", mem, "--memory-reservation", mem,
            "--cpus", f"{spec.cpus:g}",
            "--pids-limit", str(int(spec.max_processes)),
            "--ulimit", "nofile=256:256", "--ulimit", "core=0:0",
            "--ulimit", f"fsize={int(spec.max_file_bytes)}:{int(spec.max_file_bytes)}",
            "--tmpfs", f"/work:rw,nosuid,nodev,size={int(spec.disk_mb)}m,uid={SANDBOX_UID},gid={SANDBOX_UID},mode=0755",
            "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={int(spec.tmp_mb)}m,uid={SANDBOX_UID},gid={SANDBOX_UID},mode=1777",
            "--workdir", "/work", "--hostname", "sandbox",
            "--label", "mce.managed=1", "--label", f"mce.run={spec.run_id}"]
    if settings.docker_seccomp_profile:
        argv += ["--security-opt", f"seccomp={settings.docker_seccomp_profile}"]
    if settings.docker_runtime:
        argv += ["--runtime", settings.docker_runtime]
    if spec.deps != "none":
        argv += ["-v", f"mce-deps-{spec.deps_key()}:/deps:{'rw' if spec.deps == 'rw' else 'ro'}"]
    for k, v in env.items():
        argv += ["-e", f"{k}={v}"]
    argv += [image_for(settings, spec.runtime), "/bin/sh", "-c", BOOT.format(stdin=stdin_redir), "sh", *spec.argv]
    return argv


class DockerRunner(Runner):
    name = "docker"

    def __init__(self, settings):
        self.settings = settings
        rt = (settings.docker_runtime or "").lower()
        self.isolation_level = "container-gvisor" if rt.startswith("runsc") else "container-kata" if rt.startswith("kata") else "container"
        self.production_grade = True
        self._health = CachedHealth(self._probe, ttl=10.0)

    # ---------------------------------------------------------------- docker CLI
    def _docker(self, *args, timeout=15, check=False) -> subprocess.CompletedProcess:
        return subprocess.run([self.settings.docker_bin, *args], capture_output=True, text=True, timeout=timeout, check=check)

    def _probe(self) -> RunnerHealth:
        s = self.settings
        iso = self.isolation_level
        if not shutil.which(s.docker_bin):
            return RunnerHealth(MISCONFIGURED, f"binaire docker introuvable ({s.docker_bin})", iso, True)
        try:
            v = self._docker("version", "--format", "{{.Server.Version}}", timeout=10)
        except Exception as exc:
            return RunnerHealth(UNAVAILABLE, f"daemon Docker injoignable ({type(exc).__name__})", iso, True)
        if v.returncode != 0:
            return RunnerHealth(UNAVAILABLE, "daemon Docker injoignable ou accès refusé", iso, True)
        if s.docker_runtime:
            info = self._docker("info", "--format", "{{json .Runtimes}}", timeout=10)
            try:
                runtimes = json.loads(info.stdout or "{}")
            except ValueError:
                runtimes = {}
            if s.docker_runtime not in runtimes:
                return RunnerHealth(MISCONFIGURED, f"runtime « {s.docker_runtime} » non installé dans Docker", iso, True)
        langs, missing = [], []
        for runtime, img, names in (("python", s.docker_python_image, ["python"]), ("node", s.docker_node_image, ["javascript", "node", "typescript"])):
            ok = self._docker("image", "inspect", img, "--format", "{{.Id}}", timeout=10).returncode == 0
            (langs.extend(names) if ok else missing.append(img))
        if not langs:
            return RunnerHealth(MISCONFIGURED, "images d'exécution absentes : " + ", ".join(missing) + " (voir images/ et DEPLOY_HUGGINGFACE.md)", iso, True)
        detail = f"Docker {v.stdout.strip()}" + (f" (runtime {s.docker_runtime})" if s.docker_runtime else " (runtime runc : noyau partagé avec l'hôte)")
        if missing:
            detail += " ; images absentes : " + ", ".join(missing)
        return RunnerHealth(AVAILABLE, detail, iso, True, langs, runtime={"typescript": {"tsc": "tsc", "type_roots": TYPE_ROOTS}})

    def health(self) -> RunnerHealth:
        return self._health.get()

    # ---------------------------------------------------------------- exécution
    def run(self, spec: RunSpec) -> RunResult:
        h = self.health()
        if not h.available:
            return RunResult(runner_error=f"runner Docker indisponible : {h.detail}", isolation=self.isolation_level)
        if spec.network == "proxy" and not (spec.install_network or self.settings.docker_install_network):
            return RunResult(runner_error="DOCKER_INSTALL_NETWORK non configuré : installation de dépendances impossible", isolation=self.isolation_level)
        name = f"mce-run-{uuid.uuid4().hex[:16]}"
        assert _NAME_OK.match(name)
        tar = spec.files_tar or empty_tar()
        has_stdin = bool(spec.stdin)
        if has_stdin:
            tar = append_to_tar(tar, {".mce-stdin": spec.stdin.encode("utf-8", "replace")})
        if spec.deps != "none":
            self._ensure_volume(spec)
        argv = build_run_argv(self.settings, spec, name, extra_tar_stdin=has_stdin)
        t0 = time.time()
        res = run_streaming(argv, tar, spec.timeout_s, spec.max_output_bytes,
                            on_timeout=lambda: self._docker("kill", name, timeout=10))
        try:
            ins = self._docker("inspect", name, "--format", "{{.State.OOMKilled}} {{.State.ExitCode}} {{.State.Error}}", timeout=10)
            parts = (ins.stdout or "").strip().split(" ", 2)
            if len(parts) >= 2 and ins.returncode == 0:
                res.oom_killed = parts[0] == "true"
                if res.exit_code in (None, 125) or res.timed_out is False:
                    res.exit_code = int(parts[1]) if parts[1].lstrip("-").isdigit() else res.exit_code
        except Exception:
            pass
        finally:
            try:
                self._docker("rm", "-f", name, timeout=15)
            except Exception:
                logger.warning("docker rm -f a échoué pour %s", name)
        if res.exit_code in (125, 126, 127) and not res.stdout and "docker:" in res.stderr[:200]:
            res.runner_error = "échec du lancement du conteneur : " + res.stderr[:300]
        res.isolation = self.isolation_level
        res.duration_s = round(time.time() - t0, 3)
        return res

    def _ensure_volume(self, spec: RunSpec) -> None:
        vol = f"mce-deps-{spec.deps_key()}"
        try:
            self._docker("volume", "create", "--label", "mce.managed=1", "--label", f"mce.session={spec.deps_key()}", vol, timeout=15)
        except Exception:
            logger.warning("création du volume %s impossible", vol)

    def cleanup_session(self, session_id: str) -> None:
        spec = RunSpec(run_id="x", session_id=session_id, runtime="python", argv=[])
        try:
            self._docker("volume", "rm", "-f", f"mce-deps-{spec.deps_key()}", timeout=20)
        except Exception:
            logger.warning("suppression du volume de la session impossible")

    def cleanup_all(self) -> None:
        try:
            out = self._docker("volume", "ls", "-q", "--filter", "label=mce.managed=1", timeout=20).stdout.split()
            for v in out:
                self._docker("volume", "rm", "-f", v, timeout=20)
            ids = self._docker("ps", "-aq", "--filter", "label=mce.managed=1", timeout=20).stdout.split()
            for c in ids:
                self._docker("rm", "-f", c, timeout=20)
        except Exception:
            logger.warning("nettoyage global Docker incomplet")
