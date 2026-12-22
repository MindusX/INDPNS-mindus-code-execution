"""Exécution d'un sous-processus avec lecture bornée des sorties, délai maximal et arrêt du groupe de processus."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from typing import Callable, Optional, Sequence

from .base import RunResult


def run_streaming(argv: Sequence[str], stdin_bytes: bytes, timeout_s: float, max_output_bytes: int, env: Optional[dict] = None,
                  on_timeout: Optional[Callable[[], None]] = None, hard_output_factor: int = 16) -> RunResult:
    """Lance argv ; stdout/stderr sont gardés jusqu'à max_output_bytes chacun, le reste est compté puis jeté.
    Si le total dépasse hard_output_factor × max_output_bytes, le processus est tué (protection contre l'inondation)."""
    res = RunResult()
    t0 = time.time()
    try:
        proc = subprocess.Popen(list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, start_new_session=True, close_fds=True)
    except (OSError, ValueError) as exc:
        res.runner_error = f"lancement impossible : {type(exc).__name__}: {exc}"
        return res
    bufs = {"out": bytearray(), "err": bytearray()}
    totals = {"out": 0, "err": 0}
    lock = threading.Lock()
    killed = threading.Event()
    hard = max_output_bytes * hard_output_factor

    def kill_group():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.kill()
        except Exception:
            pass

    def reader(stream, key):
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                with lock:
                    totals[key] += len(chunk)
                    room = max_output_bytes - len(bufs[key])
                    if room > 0:
                        bufs[key].extend(chunk[:room])
                    over = totals["out"] + totals["err"] > hard
                if over and not killed.is_set():
                    res.output_limit_hit = True
                    killed.set()
                    kill_group()
        except Exception:
            pass

    def writer():
        try:
            if stdin_bytes:
                proc.stdin.write(stdin_bytes)
            proc.stdin.close()
        except Exception:
            pass

    threads = [threading.Thread(target=reader, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=reader, args=(proc.stderr, "err"), daemon=True),
               threading.Thread(target=writer, daemon=True)]
    for t in threads:
        t.start()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        res.timed_out = True
        killed.set()
        if on_timeout:
            try:
                on_timeout()
            except Exception:
                pass
        kill_group()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    for t in threads[:2]:
        t.join(timeout=5)
    if killed.is_set():
        kill_group()
    for stream in (proc.stdout, proc.stderr, proc.stdin):     # aucun descripteur ne doit fuir d'une exécution à l'autre
        try:
            stream.close()
        except Exception:
            pass
    res.duration_s = round(time.time() - t0, 3)
    rc = proc.returncode
    if rc is not None and rc < 0:
        res.signal = -rc
        res.exit_code = 128 + (-rc)
    else:
        res.exit_code = rc
    res.stdout = bufs["out"].decode("utf-8", "replace").replace("\x00", "")
    res.stderr = bufs["err"].decode("utf-8", "replace").replace("\x00", "")
    res.stdout_truncated = totals["out"] > len(bufs["out"])
    res.stderr_truncated = totals["err"] > len(bufs["err"])
    return res
