from __future__ import annotations

from .base import MISCONFIGURED, UNAVAILABLE, Runner, RunnerHealth, RunResult, RunSpec


class UnavailableRunner(Runner):
    """Runner « vide » : dit clairement pourquoi aucune exécution n'est possible (jamais de faux statut)."""
    name = "none"

    def __init__(self, state: str, detail: str):
        self._h = RunnerHealth(state, detail)

    def health(self) -> RunnerHealth:
        return self._h

    def run(self, spec: RunSpec) -> RunResult:
        return RunResult(runner_error=self._h.detail)


def build_runner(settings) -> Runner:
    backend = settings.runner_backend
    blocking = settings.blocking_problems("runner")
    if blocking:
        return UnavailableRunner(MISCONFIGURED, blocking[0]["message"])
    if backend == "docker":
        from .docker import DockerRunner
        return DockerRunner(settings)
    if backend == "remote":
        from .remote import RemoteRunner
        return RemoteRunner(settings)
    if backend == "namespace":
        from .namespace import NamespaceRunner
        return NamespaceRunner(settings)
    return UnavailableRunner(UNAVAILABLE, "aucun runner configuré (RUNNER_BACKEND=none) : l'exécution de code est désactivée")
