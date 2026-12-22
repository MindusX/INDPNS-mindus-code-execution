"""Statistiques d'exécution (en mémoire, sans donnée personnelle ni secret)."""
from __future__ import annotations

import threading
import time
from collections import Counter


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.started = time.time()
        self.counts = Counter()
        self.runs = 0
        self.run_seconds = 0.0
        self.last_runner_error = ""
        self.last_runner_error_at = 0.0

    def inc(self, name: str, n: int = 1) -> None:
        with self._lock:
            self.counts[name] += n

    def run_done(self, seconds: float, ok: bool) -> None:
        with self._lock:
            self.runs += 1
            self.run_seconds += seconds
            self.counts["runs_ok" if ok else "runs_failed"] += 1

    def runner_error(self, msg: str) -> None:
        with self._lock:
            self.counts["runner_errors"] += 1
            self.last_runner_error, self.last_runner_error_at = msg[:200], time.time()

    def snapshot(self) -> dict:
        with self._lock:
            avg = round(self.run_seconds / self.runs, 3) if self.runs else None
            return {"uptime_seconds": int(time.time() - self.started), "runs": self.runs, "avg_run_seconds": avg,
                    "counters": dict(self.counts), "last_runner_error": self.last_runner_error or None}
