"""Runner distant : la passerelle (ex. Space Hugging Face) appelle un service runner indépendant, hébergé sur une
infrastructure qui, elle, peut offrir Docker/gVisor/microVM. La passerelle n'exécute jamais rien elle-même."""
from __future__ import annotations

import base64
import logging
from typing import Optional

import requests

from .base import AVAILABLE, MISCONFIGURED, STARTING, UNAVAILABLE, CachedHealth, RunResult, Runner, RunnerHealth, RunSpec

logger = logging.getLogger("mce.runner.remote")


class RemoteRunner(Runner):
    name = "remote"

    def __init__(self, settings):
        self.settings = settings
        self.isolation_level = "remote"
        self.production_grade = False
        self._health = CachedHealth(self._probe, ttl=5.0)
        self._session = requests.Session()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.settings.runner_api_token}", "Accept": "application/json"}

    def _url(self, path: str) -> str:
        return self.settings.runner_endpoint + path

    def _probe(self) -> RunnerHealth:
        try:
            r = self._session.get(self._url("/runner/v1/health"), headers=self._headers(), timeout=(4, 8), allow_redirects=False)
        except requests.Timeout:
            return RunnerHealth(UNAVAILABLE, "le runner distant ne répond pas dans le délai prévu")
        except requests.RequestException:
            return RunnerHealth(UNAVAILABLE, "le runner distant est injoignable")
        if r.status_code in (401, 403):
            return RunnerHealth(MISCONFIGURED, "le runner distant refuse RUNNER_API_TOKEN")
        if r.status_code == 404:
            return RunnerHealth(MISCONFIGURED, "RUNNER_ENDPOINT ne pointe pas vers un service runner Mindus (route /runner/v1/health absente)")
        if r.status_code >= 300:
            return RunnerHealth(UNAVAILABLE, f"le runner distant répond HTTP {r.status_code}")
        try:
            d = r.json()
        except ValueError:
            return RunnerHealth(MISCONFIGURED, "réponse du runner distant illisible")
        state = d.get("state") if d.get("state") in (AVAILABLE, UNAVAILABLE, MISCONFIGURED, STARTING) else UNAVAILABLE
        h = RunnerHealth(state, str(d.get("detail", ""))[:300], str(d.get("isolation", "")), bool(d.get("production_grade")),
                         list(d.get("languages") or []), dict(d.get("runtime") or {}))
        self.isolation_level = "remote:" + (h.isolation or "unknown")
        self.production_grade = h.production_grade
        if h.state == AVAILABLE and self.settings.production and not h.production_grade:
            return RunnerHealth(MISCONFIGURED, f"le runner distant n'est pas de niveau production (isolation « {h.isolation} »)",
                                h.isolation, False, h.languages, h.runtime)
        return h

    def health(self) -> RunnerHealth:
        return self._health.get()

    def run(self, spec: RunSpec) -> RunResult:
        h = self.health()
        if not h.available:
            return RunResult(runner_error=f"runner distant indisponible : {h.detail}", isolation=self.isolation_level)
        body = {"spec": {k: getattr(spec, k) for k in ("run_id", "session_id", "runtime", "argv", "env", "stdin", "kind", "timeout_s",
                                                        "memory_mb", "cpus", "max_processes", "max_output_bytes", "max_file_bytes",
                                                        "disk_mb", "tmp_mb", "network", "deps", "proxy_url", "install_network")},
                "files_tar_b64": base64.b64encode(spec.files_tar).decode()}
        timeout = (5, spec.timeout_s + self.settings.runner_timeout_margin)
        for attempt in range(2):
            try:
                r = self._session.post(self._url("/runner/v1/run"), json=body, headers=self._headers(), timeout=timeout, allow_redirects=False)
                break
            except requests.ConnectTimeout:
                if attempt == 0:
                    continue
                return RunResult(runner_error="runner distant injoignable", isolation=self.isolation_level)
            except requests.ConnectionError:
                if attempt == 0:
                    continue                      # rien n'a été envoyé : une reprise est sûre
                return RunResult(runner_error="runner distant injoignable", isolation=self.isolation_level)
            except requests.ReadTimeout:         # le travail a peut-être commencé : jamais de reprise (évite les doublons)
                return RunResult(runner_error="le runner distant n'a pas répondu à temps", timed_out=False, isolation=self.isolation_level)
            except requests.RequestException:
                return RunResult(runner_error="erreur de communication avec le runner distant", isolation=self.isolation_level)
        if r.status_code in (401, 403):
            return RunResult(runner_error="le runner distant refuse RUNNER_API_TOKEN", isolation=self.isolation_level)
        if r.status_code == 429 or r.status_code == 503:
            return RunResult(runner_error="le runner distant est saturé, réessayez dans un instant", isolation=self.isolation_level)
        try:
            d = r.json()
        except ValueError:
            return RunResult(runner_error=f"réponse illisible du runner distant (HTTP {r.status_code})", isolation=self.isolation_level)
        if r.status_code != 200 or not d.get("ok"):
            msg = (d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else d.get("error")
            return RunResult(runner_error=f"le runner distant a refusé la demande : {str(msg)[:200]}", isolation=self.isolation_level)
        res = RunResult.from_dict(d.get("result") or {})
        res.isolation = self.isolation_level
        return res

    def cleanup_session(self, session_id: str) -> None:
        try:
            self._session.post(self._url("/runner/v1/cleanup"), json={"session_id": session_id}, headers=self._headers(), timeout=(3, 10),
                               allow_redirects=False)
        except requests.RequestException:
            logger.warning("nettoyage distant de la session impossible")
