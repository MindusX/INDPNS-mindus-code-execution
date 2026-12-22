"""Statuts, validation et rapports. Règle d'or : un projet n'est « validé » que si les contrôles OBLIGATOIRES configurés ont
réellement réussi. Le fait de compiler ne suffit jamais."""
from __future__ import annotations

import time
from typing import Dict, List, Optional

ANALYSIS_PASSED, EXECUTION_PASSED, TESTS_PASSED = "analysis_passed", "execution_passed", "tests_passed"
PARTIAL, FAILED, BLOCKED, INFRA = "partial_success", "failed", "blocked_by_security", "infrastructure_unavailable"
STATUSES = (ANALYSIS_PASSED, EXECUTION_PASSED, TESTS_PASSED, PARTIAL, FAILED, BLOCKED, INFRA)
PASS_BY_CHECK = {"analysis": ANALYSIS_PASSED, "execution": EXECUTION_PASSED, "tests": TESTS_PASSED}
PRIORITY = ["tests", "execution", "analysis"]


def check_record(name: str, status: str, summary: Optional[dict] = None, finding_keys: Optional[List[str]] = None,
                 applicable: bool = True, seconds: float = 0.0, extra: Optional[dict] = None) -> dict:
    rec = {"check": name, "status": status, "passed": status == PASS_BY_CHECK[name] and applicable, "applicable": applicable,
           "summary": summary or {}, "finding_keys": finding_keys or [], "seconds": round(seconds, 3)}
    if extra:
        rec.update(extra)
    return rec


def _state(rec: Optional[dict]) -> str:
    if rec is None:
        return "not_run"
    if not rec.get("applicable", True) or rec.get("not_applicable"):
        return "not_applicable"
    if rec["status"] == BLOCKED:
        return "blocked"
    if rec["status"] == INFRA:
        return "unavailable"
    if rec["passed"]:
        return "passed"
    if rec["status"] == PARTIAL:
        return "inconclusive"
    return "failed"


def merged_checks(session) -> Dict[str, dict]:
    """Dernier résultat de chaque contrôle POUR LA TENTATIVE COURANTE uniquement (un test passé sur l'ancien code ne compte pas)."""
    return dict(session.attempt["checks"])


def compute_validation(checks: Dict[str, dict], required: List[str]) -> dict:
    states = {c: _state(checks.get(c)) for c in required}
    reasons = []
    for c, st in states.items():
        if st == "not_run":
            reasons.append(f"« {c} » n'a pas été exécuté pour cette version du code.")
        elif st == "failed":
            reasons.append(f"« {c} » a échoué.")
        elif st == "inconclusive":
            reasons.append(f"« {c} » est non concluant ({checks[c].get('summary', {}).get('reason') or 'résultat partiel'}).")
        elif st == "blocked":
            reasons.append(f"« {c} » a été bloqué par la politique de sécurité.")
        elif st == "unavailable":
            reasons.append(f"« {c} » n'a pas pu s'exécuter : infrastructure indisponible.")
    satisfied = all(s in ("passed", "not_applicable") for s in states.values()) and bool(required)
    really_passed = [c for c in PRIORITY if _state(checks.get(c)) == "passed"]
    if any(s == "blocked" for s in states.values()) or any(_state(r) == "blocked" for r in checks.values()):
        status = BLOCKED
    elif satisfied and really_passed:
        status = PASS_BY_CHECK[really_passed[0]]
    elif satisfied:
        status = PARTIAL                      # rien n'est réellement prouvé (tout « non applicable ») : jamais « validé » à tort
        satisfied = False
        reasons.append("Aucun contrôle applicable n'a pu prouver le fonctionnement.")
    elif any(s == "failed" for s in states.values()):
        status = PARTIAL if really_passed else FAILED
    elif any(s == "unavailable" for s in states.values()):
        status = PARTIAL if really_passed else INFRA
    elif really_passed:
        status = PARTIAL
    else:
        status = FAILED
    return {"validated": bool(satisfied), "status": status, "required_checks": list(required), "details": states,
            "not_applicable": [c for c, s in states.items() if s == "not_applicable"], "reasons": reasons}


def _finding_keys(rec: Optional[dict]) -> set:
    return set(rec.get("finding_keys", [])) if rec else set()


def compare_attempts(prev: Optional[dict], cur: dict) -> Optional[dict]:
    """Compare deux tentatives : erreurs corrigées, nouvelles erreurs, évolution des tests."""
    if not prev:
        return None
    pk, ck = set(), set()
    for name in ("analysis", "execution", "tests"):
        pk |= _finding_keys(prev["checks"].get(name))
        ck |= _finding_keys(cur["checks"].get(name))
    pt = (prev["checks"].get("tests") or {}).get("summary", {})
    ct = (cur["checks"].get("tests") or {}).get("summary", {})
    delta = {k: (ct.get(k, 0) or 0) - (pt.get(k, 0) or 0) for k in ("passed", "failed", "errors")} if pt and ct else None
    trend = "improved" if len(ck) < len(pk) else "regressed" if len(ck) > len(pk) else "unchanged"
    if delta and trend == "unchanged":
        trend = "improved" if delta["passed"] > 0 or delta["failed"] < 0 else "regressed" if delta["failed"] > 0 else "unchanged"
    return {"from_attempt": prev["attempt"], "to_attempt": cur["attempt"], "issues_before": len(pk), "issues_after": len(ck),
            "resolved": sorted(pk - ck)[:30], "introduced": sorted(ck - pk)[:30], "tests_delta": delta, "trend": trend}


def attempt_summary(a: dict, required: List[str]) -> dict:
    return {"attempt": a["attempt"], "snapshot": a["snapshot"], "started": a["started"],
            "checks": {n: {"status": r["status"], "passed": r["passed"], "summary": r.get("summary", {})} for n, r in a["checks"].items()},
            "validation": compute_validation(a["checks"], required)}


def security_block(session, runner_health, events_counts: dict) -> dict:
    ran = any(t["op"] in ("execute", "tests", "install", "analyze:runner") for t in session.timeline)
    if session.blocked:
        status = "blocked"
    elif not ran:
        status = "no_execution"
    elif session.production_grade:
        status = "isolated"
    else:
        status = "development_isolation_only"
    return {"status": status, "isolation": session.isolation or (runner_health.isolation if runner_health else ""),
            "production_grade": bool(session.production_grade) if session.production_grade is not None else None,
            "network": "disabled", "notes": session.suspicious[:20], "events": events_counts}


def build_report(session, settings, runner_health, events_counts: dict) -> dict:
    required = session.required_checks or list(settings.required_checks)
    checks = merged_checks(session)
    prev = session.attempts[-2] if len(session.attempts) > 1 else None
    tail = lambda s, n=4000: (s or "")[-n:]
    logs = {k: {"stdout": tail(v.get("stdout")), "stderr": tail(v.get("stderr")), "exit_code": v.get("exit_code")} for k, v in session.outputs.items()}
    return {
        "session_id": session.id, "language": session.language, "attempt": session.attempt["attempt"],
        "created": session.created, "expires_at": session.expires_at,
        "validation": compute_validation(checks, required),
        "checks": {n: {k: v for k, v in r.items() if k != "finding_keys"} for n, r in checks.items()},
        "attempts": [attempt_summary(a, required) for a in session.attempts],
        "comparison": compare_attempts(prev, session.attempt),
        "tests": (checks.get("tests") or {}).get("summary"),
        "logs": logs,
        "security": security_block(session, runner_health, events_counts),
        "dependencies": session.deps or None,
        "timing": {"runner_seconds_used": round(session.runner_seconds, 2), "budget_seconds": settings.project_time_budget_seconds,
                   "attempts_used": len(session.attempts), "attempts_max": settings.max_repair_attempts + 1},
        "timeline": session.timeline[-50:],
        "files": {"count": len(session.project.files), "snapshot": session.project.hash()},
    }
