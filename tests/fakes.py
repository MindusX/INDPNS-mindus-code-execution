"""Runners factices pour les cas qu'on ne peut pas provoquer à volonté (panne d'infrastructure, sortie illisible)."""
from mindus_code_execution.runners.base import AVAILABLE, UNAVAILABLE, Runner, RunnerHealth, RunResult


class FakeRunner(Runner):
    name = "fake"
    isolation_level = "fake"
    production_grade = False

    def __init__(self, state=AVAILABLE, handler=None, languages=("python", "javascript", "node", "typescript")):
        self.state, self.handler, self.languages = state, handler, list(languages)
        self.calls, self.cleaned = [], []

    def health(self):
        return RunnerHealth(self.state, "fake", "fake", False, self.languages if self.state == AVAILABLE else [])

    def run(self, spec):
        self.calls.append(spec)
        if self.state != AVAILABLE:
            return RunResult(runner_error="runner arrêté")
        return self.handler(spec) if self.handler else RunResult(exit_code=0, duration_s=0.01)

    def cleanup_session(self, session_id):
        self.cleaned.append(session_id)
