"""Runner « namespace » : isolation par espaces de noms Linux (mount, pid, réseau, ipc, uts) + chroot reconstruit + rlimits.

⚠ RÉSERVÉ AU DÉVELOPPEMENT ET AUX TESTS (isolation_level = "namespace-dev", production_grade = False).
   Il tourne sur le même noyau et sur la même machine que la passerelle, sans seccomp ni cgroups : il n'est pas
   une isolation suffisante pour du code hostile. En production, la passerelle REFUSE de l'utiliser (voir config.py).
   Nécessite root (CAP_SYS_ADMIN) ; sans cela, health() renvoie « misconfigured » au lieu de faire semblant.

Ce que le programme exécuté voit : un système de fichiers racine vide reconstruit en mémoire (tmpfs) avec /usr en lecture
seule, un /work en tmpfs borné, /tmp en tmpfs borné, /dev minimal, un /proc limité à son propre espace de processus,
AUCUNE interface réseau sauf « lo », aucune variable d'environnement héritée, un utilisateur sans privilège dédié à
chaque exécution (UID unique → RLIMIT_NPROC fiable), toutes les capacités retirées, no_new_privs.
"""
from __future__ import annotations

import logging
import os
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import List, Optional

from .base import (AVAILABLE, MISCONFIGURED, UNAVAILABLE, CachedHealth, RunResult, Runner, RunnerHealth, RunSpec,
                   base_env)
from .streams import run_streaming
from .tarutil import append_to_tar as _append_to_tar, empty_tar as _empty_tar

logger = logging.getLogger("mce.runner.namespace")

SETUP_SH = r'''#!/bin/sh
# Construit la racine isolée puis exécute le programme. Arguments :
#   ROOT UID WORK_MB TMP_MB DATA_BYTES NPROC CPU_S FSIZE_BYTES NOFILE DEPS_MODE DEPS_DIR -- COMMANDE...
set -eu
ROOT="$1"; UIDV="$2"; WORK_MB="$3"; TMP_MB="$4"; DATA_B="$5"; NPROC="$6"; CPU_S="$7"; FSIZE_B="$8"; NOFILE="$9"
shift 9
DEPS_MODE="$1"; DEPS_DIR="$2"
shift 3   # saute aussi le séparateur --
mount -t tmpfs -o size=4m,mode=755,nosuid,nodev tmpfs "$ROOT"
cd "$ROOT"
mkdir usr dev proc work tmp etc deps
mount --bind /usr usr
mount -o remount,bind,ro,nosuid,nodev usr
ln -s usr/bin bin; ln -s usr/sbin sbin; ln -s usr/lib lib
[ -e /usr/lib64 ] && ln -s usr/lib64 lib64
OLDIFS="$IFS"; IFS=:
for p in $MCE_RO_BINDS; do
  if [ -n "$p" ] && [ -d "$p" ]; then
    mkdir -p ".$p"; mount --bind "$p" ".$p"; mount -o remount,bind,ro,nosuid,nodev ".$p"
  fi
done
IFS="$OLDIFS"
for d in null zero urandom random; do : > "dev/$d"; mount --bind "/dev/$d" "dev/$d"; done
mount -t proc -o nosuid,nodev,noexec proc proc
mount -t tmpfs -o "size=${WORK_MB}m,mode=755,nosuid,nodev" tmpfs work
mount -t tmpfs -o "size=${TMP_MB}m,mode=1777,nosuid,nodev,noexec" tmpfs tmp
if [ "$DEPS_MODE" != "none" ] && [ -d "$DEPS_DIR" ]; then
  mount --bind "$DEPS_DIR" deps
  if [ "$DEPS_MODE" = "ro" ]; then mount -o remount,bind,ro,nosuid,nodev deps; else mount -o remount,bind,nosuid,nodev deps; fi
fi
printf 'sandbox:x:%s:%s::/work:/bin/sh\n' "$UIDV" "$UIDV" > etc/passwd
printf 'sandbox:x:%s:\n' "$UIDV" > etc/group
printf 'hosts: files\n' > etc/nsswitch.conf
python3 - <<'PY' 2>/dev/null || true
import socket, fcntl, struct
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
fl = struct.unpack('16sH14s', fcntl.ioctl(s, 0x8913, struct.pack('16sH14s', b'lo', 0, b'')))[1]
fcntl.ioctl(s, 0x8914, struct.pack('16sH14s', b'lo', fl | 1, b''))
PY
tar -xf - -C work --no-same-owner --no-same-permissions
chown -R "$UIDV:$UIDV" work
exec chroot "$ROOT" /usr/bin/setpriv --reuid="$UIDV" --regid="$UIDV" --clear-groups --no-new-privs \
  --bounding-set=-all --inh-caps=-all \
  /usr/bin/prlimit --data="$DATA_B" --nproc="$NPROC" --cpu="$CPU_S" --fsize="$FSIZE_B" --nofile="$NOFILE" --core=0 -- "$@"
'''

_TOOLS = ("unshare", "setpriv", "prlimit", "chroot", "tar", "mount")


class NamespaceRunner(Runner):
    name = "namespace"
    isolation_level = "namespace-dev"
    production_grade = False

    def __init__(self, settings=None, state_dir: Optional[str] = None, allow_host_network_for_install: Optional[bool] = None,
                 uid_base: int = 40000, uid_slots: int = 64):
        self.settings = settings
        self.state_dir = state_dir or os.path.join(tempfile.gettempdir(), f"mce-ns-{os.getuid()}")
        self.allow_host_net_install = (os.environ.get("NAMESPACE_RUNNER_ALLOW_HOST_NETWORK_FOR_INSTALL", "") in ("1", "true")
                                       if allow_host_network_for_install is None else allow_host_network_for_install)
        self._uids: "queue.Queue[int]" = queue.Queue()
        for i in range(uid_slots):
            self._uids.put(uid_base + i)
        self._setup_path = ""
        self._deps_dirs: dict = {}
        self._lock = threading.Lock()
        self._tools = self._detect_tools()
        self._health = CachedHealth(self._probe, ttl=30.0)

    # ---------------------------------------------------------------- détection
    def _detect_tools(self) -> dict:
        binds, extra_path = set(), []
        info = {"typescript": {}}
        for exe in ("tsc", "node"):
            p = shutil.which(exe)
            if not p:
                continue
            for q in {p, os.path.realpath(p)}:
                parts = q.split("/")
                if len(parts) > 3 and parts[1] == "opt":
                    binds.add("/".join(parts[:3]))
            if not p.startswith("/usr/"):
                extra_path.append(os.path.dirname(p))
            if exe == "tsc":
                root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(p))))   # …/node_modules
                if os.path.basename(root) == "node_modules" and os.path.isdir(os.path.join(root, "@types", "node")):
                    info["typescript"] = {"tsc": "tsc", "type_roots": os.path.join(root, "@types")}
                elif os.path.basename(os.path.dirname(os.path.dirname(os.path.realpath(p)))) == "typescript":
                    pass
        return {"binds": sorted(binds), "extra_path": ":".join(dict.fromkeys(extra_path)), "info": info}

    def _languages(self) -> List[str]:
        langs = []
        if os.path.exists("/usr/bin/python3"):
            langs.append("python")
        if shutil.which("node"):
            langs += ["javascript", "node"]
            if shutil.which("tsc"):
                langs.append("typescript")
        return langs

    def _probe(self) -> RunnerHealth:
        iso, prod = self.isolation_level, False
        if not sys.platform.startswith("linux"):
            return RunnerHealth(MISCONFIGURED, "Linux requis", iso, prod)
        if os.geteuid() != 0:
            return RunnerHealth(MISCONFIGURED, "le backend 'namespace' exige les privilèges root (développement/test uniquement)", iso, prod)
        missing = [t for t in _TOOLS if not shutil.which(t)]
        if missing:
            return RunnerHealth(MISCONFIGURED, "outils manquants : " + ", ".join(missing), iso, prod)
        try:
            self._ensure_setup()
            spec = RunSpec(run_id="probe", session_id="probe", runtime="python", argv=["/usr/bin/python3", "-c", "print('mce-ok')"],
                           files_tar=b"", timeout_s=20, memory_mb=128, disk_mb=8)
            r = self._run_once(spec)
        except Exception as exc:
            return RunnerHealth(UNAVAILABLE, f"sonde impossible ({type(exc).__name__})", iso, prod)
        if r.runner_error or r.stdout.strip() != "mce-ok":
            return RunnerHealth(UNAVAILABLE, "les espaces de noms ne fonctionnent pas sur cette machine : " + (r.runner_error or r.stderr[-200:]), iso, prod)
        return RunnerHealth(AVAILABLE, "isolation par espaces de noms (développement uniquement, NON adaptée à du code hostile)", iso, prod,
                            self._languages(), runtime=self._tools["info"])

    def health(self) -> RunnerHealth:
        return self._health.get()

    # ---------------------------------------------------------------- exécution
    def _ensure_setup(self) -> str:
        if self._setup_path and os.path.exists(self._setup_path):
            return self._setup_path
        with self._lock:
            os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
            os.chmod(self.state_dir, 0o700)
            path = os.path.join(self.state_dir, "setup.sh")
            with open(path, "w") as f:
                f.write(SETUP_SH)
            os.chmod(path, 0o700)
            self._setup_path = path
        return path

    def _deps_dir(self, spec: RunSpec) -> str:
        key = spec.deps_key()
        d = os.path.join(self.state_dir, "deps", key)
        os.makedirs(d, mode=0o755, exist_ok=True)
        self._deps_dirs[spec.session_id] = d
        return d

    def run(self, spec: RunSpec) -> RunResult:
        h = self.health()
        if not h.available:
            return RunResult(runner_error=f"runner namespace indisponible : {h.detail}", isolation=self.isolation_level)
        return self._run_once(spec)

    def _run_once(self, spec: RunSpec) -> RunResult:
        setup = self._ensure_setup()
        try:
            uid = self._uids.get(timeout=30)
        except queue.Empty:
            return RunResult(runner_error="aucun identifiant d'exécution libre (trop d'exécutions simultanées)", isolation=self.isolation_level)
        root = tempfile.mkdtemp(prefix="root-", dir=self.state_dir)
        os.chmod(root, 0o755)
        deps_dir = ""
        host_net = False
        try:
            if spec.deps != "none":
                deps_dir = self._deps_dir(spec)
                if spec.deps == "rw":
                    subprocess.run(["chown", "-R", f"{uid}:{uid}", deps_dir], check=False, timeout=30)
            if spec.network == "proxy":
                if not self.allow_host_net_install:
                    return RunResult(runner_error="installation de dépendances non prise en charge par le runner 'namespace' "
                                                  "(NAMESPACE_RUNNER_ALLOW_HOST_NETWORK_FOR_INSTALL=1 réservé aux tests locaux)",
                                     isolation=self.isolation_level)
                host_net = True
            env = base_env(spec, self._tools["extra_path"])
            env_args = [f"{k}={v}" for k, v in env.items()]
            stdin_snip = ""
            extra = {}
            if spec.stdin:
                extra[".mce-stdin"] = spec.stdin.encode("utf-8", "replace")
                stdin_snip = "< /work/.mce-stdin"
            tar = spec.files_tar or _empty_tar()
            if extra:
                tar = _append_to_tar(tar, extra)
            wrapper = f'cd /work && exec "$@" {stdin_snip or "< /dev/null"}'
            data_b = spec.memory_mb * 1024 * 1024
            # Node/V8 réserve beaucoup d'espace d'adressage : RLIMIT_DATA ne compte que la mémoire inscriptible réellement utilisée
            cmd = ["unshare", "--mount", "--pid", "--uts", "--ipc", "--fork", "--kill-child"]
            if not host_net:
                cmd.append("--net")
            cmd += ["--", "/bin/sh", setup, root, str(uid), str(spec.disk_mb), str(spec.tmp_mb), str(data_b), str(spec.max_processes),
                    str(max(2, int(spec.timeout_s) + 2)), str(spec.max_file_bytes), "256", spec.deps, deps_dir, "--",
                    "/usr/bin/env", "-i", *env_args, "/bin/sh", "-c", wrapper, "sh", *spec.argv]
            host_env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "MCE_RO_BINDS": ":".join(self._tools["binds"])}
            res = run_streaming(cmd, tar, spec.timeout_s, spec.max_output_bytes, env=host_env)
            res.isolation = self.isolation_level + ("+host-network" if host_net else "")
            if res.exit_code in (None,) and not res.timed_out and not res.runner_error:
                res.runner_error = "le runner n'a pas rendu de code de sortie"
            # les messages de l'enveloppe (unshare/mount/chroot) ne sont pas des erreurs du programme testé
            if res.exit_code in (1, 125, 126, 127) and res.stderr.startswith(("unshare:", "mount:", "chroot:", "setpriv:", "prlimit:", "/bin/sh: ")) \
                    and "mce-setup" not in res.stderr and not res.stdout and ("mount" in res.stderr[:200] or "unshare" in res.stderr[:200]):
                res.runner_error = "échec de l'installation de l'environnement isolé : " + res.stderr[:300]
            return res
        finally:
            if spec.deps == "rw" and deps_dir:                       # rend les dépendances lisibles par les prochaines exécutions
                subprocess.run(["chown", "-R", "root:root", deps_dir], check=False, timeout=30)
                subprocess.run(["chmod", "-R", "a+rX", deps_dir], check=False, timeout=30)
            self._uids.put(uid)
            shutil.rmtree(root, ignore_errors=True)

    def cleanup_session(self, session_id: str) -> None:
        d = self._deps_dirs.pop(session_id, None)
        if d:
            shutil.rmtree(d, ignore_errors=True)

    def cleanup_all(self) -> None:
        shutil.rmtree(os.path.join(self.state_dir, "deps"), ignore_errors=True)
        self._deps_dirs.clear()
