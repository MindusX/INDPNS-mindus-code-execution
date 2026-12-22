"""Lecture des résultats de tests (pytest, unittest, Jest, Vitest, node:test/TAP, commande personnalisée).
Le rapport ne ment jamais : si la sortie est illisible, `parsed` vaut False et le statut ne peut pas être « tests_passed »."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class TestReport:
    framework: str
    parsed: bool = False
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    errors: int = 0
    duration_s: Optional[float] = None
    cases: List[dict] = field(default_factory=list)
    failures: List[dict] = field(default_factory=list)
    note: str = ""

    @property
    def executed(self) -> int:
        return self.passed + self.failed + self.errors

    @property
    def total(self) -> int:
        return self.executed + self.skipped

    def to_dict(self) -> dict:
        return {"framework": self.framework, "executed": self.executed, "passed": self.passed, "failed": self.failed,
                "skipped": self.skipped, "errors": self.errors, "total": self.total, "duration_s": self.duration_s,
                "report_parsed": self.parsed, "note": self.note}


def _short(s: str, n: int = 600) -> str:
    s = s.strip()
    return s if len(s) <= n else s[:n] + " […]"


# ------------------------------------------------------------------------------ pytest
_PYTEST_SUMMARY = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?|rerun)")
_PYTEST_LINE = re.compile(r"^(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)\b\s*(?:\[\d+\]\s*)?(\S.*)$")


def parse_pytest(out: str, err: str) -> TestReport:
    r = TestReport("pytest")
    text = out + "\n" + err
    summary = None
    for line in text.splitlines():
        s = line.strip("= ").strip()
        if re.search(r"\b(passed|failed|skipped|errors?|no tests ran|deselected)\b.*\bin [\d.]+s", s) or s.startswith("no tests ran"):
            summary = s
    if summary:
        r.parsed = True
        for n, kind in _PYTEST_SUMMARY.findall(summary):
            n = int(n)
            if kind == "passed" or kind == "xpassed":
                r.passed += n
            elif kind == "failed":
                r.failed += n
            elif kind == "skipped" or kind == "xfailed":
                r.skipped += n
            elif kind.startswith("error"):
                r.errors += n
        m = re.search(r"in ([\d.]+)s", summary)
        r.duration_s = float(m.group(1)) if m else None
    elif re.search(r"collected 0 items|no tests ran", text):
        r.parsed = True
    for line in text.splitlines():
        m = _PYTEST_LINE.match(line.strip())
        if m and ("::" in m.group(2) or ".py" in m.group(2)):
            status = {"PASSED": "passed", "FAILED": "failed", "SKIPPED": "skipped", "ERROR": "error", "XFAIL": "skipped", "XPASS": "passed"}[m.group(1)]
            name, _, msg = m.group(2).partition(" - ")
            r.cases.append({"name": name.strip(), "outcome": status})
            if status in ("failed", "error"):
                r.failures.append({"name": name.strip(), "message": _short(msg or ""), "file": name.split("::")[0], "line": 0})
    # détails : sections « ___ nom ___ »
    parts = re.split(r"^_{3,} (.+?) _{3,}$", text, flags=re.M)
    for i in range(1, len(parts) - 1, 2):
        name, body = parts[i], parts[i + 1]
        elines = [l[1:].strip() for l in body.splitlines() if l.startswith("E ")]
        loc = re.findall(r"^([^\s:]+\.py):(\d+): ", body, flags=re.M)
        for f in r.failures:
            if f["name"].endswith(name.strip()) or name.strip() in f["name"]:
                if elines:
                    f["message"] = _short(" | ".join(elines[:4]))
                if loc:
                    f["file"], f["line"] = loc[-1][0], int(loc[-1][1])
                break
        else:
            r.failures.append({"name": name.strip(), "message": _short(" | ".join(elines[:4])), "file": loc[-1][0] if loc else "",
                               "line": int(loc[-1][1]) if loc else 0})
    for m in re.finditer(r"^ERROR collecting (\S+)", text, flags=re.M):
        seg = text[m.end():m.end() + 800]
        msg = next((l.strip() for l in seg.splitlines() if re.match(r"^E\s+\w*(Error|Exception)", l.strip())), "")
        if not any(f["name"] == m.group(1) for f in r.failures):
            r.failures.append({"name": m.group(1), "message": _short(msg[1:].strip() if msg.startswith("E") else msg or "erreur de collecte"),
                               "file": m.group(1), "line": 0})
    seen, uniq = set(), []
    for f in r.failures:
        k = (f["name"], f["file"])
        if k not in seen:
            seen.add(k); uniq.append(f)
    r.failures = uniq
    return r


# ------------------------------------------------------------------------------ unittest
def parse_unittest(out: str, err: str) -> TestReport:
    r = TestReport("unittest")
    text = err + "\n" + out
    m = re.search(r"^Ran (\d+) tests? in ([\d.]+)s", text, flags=re.M)
    if not m:
        return r
    r.parsed = True
    total = int(m.group(1))
    r.duration_s = float(m.group(2))
    sm = re.search(r"^(OK|FAILED)(?: \(([^)]*)\))?\s*$", text, flags=re.M)
    counts = dict((k, int(v)) for k, v in re.findall(r"(failures|errors|skipped|expected failures|unexpected successes)=(\d+)", sm.group(2) or "")) if sm else {}
    r.failed, r.errors, r.skipped = counts.get("failures", 0), counts.get("errors", 0), counts.get("skipped", 0) + counts.get("expected failures", 0)
    r.passed = max(0, total - r.failed - r.errors - r.skipped)
    for mm in re.finditer(r"^(\w+) \(([\w.]+)\)(?:\n.*)? \.\.\. (ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)\s*$", text, flags=re.M):
        r.cases.append({"name": f"{mm.group(2)}", "outcome": {"ok": "passed", "FAIL": "failed", "ERROR": "error"}.get(mm.group(3), "skipped")})
    for blk in re.split(r"^={70}$", text, flags=re.M)[1:]:
        h = re.match(r"\s*(FAIL|ERROR): (\S+) \(([^)]*)\)", blk)
        if not h:
            continue
        body = blk.split("-" * 70, 1)[-1]
        body = re.split(r"\n-{70}\nRan \d+ tests?", body)[0]
        frames = re.findall(r'File "([^"]+)", line (\d+)', body)
        usr = [f for f in frames if "/lib/python" not in f[0] and "unittest" not in f[0]]
        loc = usr[-1] if usr else (frames[-1] if frames else ("", "0"))
        lastline = next((l for l in reversed(body.strip().splitlines()) if l.strip()), "")
        r.failures.append({"name": f"{h.group(3)}", "message": _short(lastline), "file": loc[0].replace("/work/", ""), "line": int(loc[1]),
                           "kind": h.group(1).lower()})
    return r


# ------------------------------------------------------------------------------ Jest / Vitest (JSON)
def _extract_json(text: str) -> Optional[dict]:
    t = text.strip()
    for start in [i for i in (t.find('{"num'), t.find("{")) if i >= 0]:
        try:
            return json.loads(t[start:t.rindex("}") + 1])
        except ValueError:
            continue
    return None


def parse_jest_like(framework: str, out: str, err: str) -> TestReport:
    r = TestReport(framework)
    data = _extract_json(out) or _extract_json(err)
    if not isinstance(data, dict) or "numTotalTests" not in data:
        return r
    r.parsed = True
    r.passed, r.failed, r.skipped = int(data.get("numPassedTests", 0)), int(data.get("numFailedTests", 0)), int(data.get("numPendingTests", 0)) + int(data.get("numTodoTests", 0))
    r.errors = int(data.get("numRuntimeErrorTestSuites", 0))
    for suite in data.get("testResults", []) or []:
        fname = (suite.get("name") or "").replace("/work/", "")
        if suite.get("status") == "failed" and not suite.get("assertionResults"):
            r.failures.append({"name": fname, "message": _short(suite.get("message") or "échec de la suite"), "file": fname, "line": 0, "kind": "suite"})
        for a in suite.get("assertionResults", []) or []:
            st = {"passed": "passed", "failed": "failed", "pending": "skipped", "skipped": "skipped", "todo": "skipped"}.get(a.get("status"), "skipped")
            name = a.get("fullName") or a.get("title") or ""
            r.cases.append({"name": f"{fname}::{name}", "outcome": st})
            if st == "failed":
                msg = " ".join(a.get("failureMessages") or [])
                loc = re.search(r"\(?(?:/work/)?([^\s():]+\.[jt]sx?):(\d+):\d+\)?", msg)
                r.failures.append({"name": name, "message": _short(re.sub(r"\x1b\[[0-9;]*m", "", msg).split("\n    at ")[0]),
                                   "file": loc.group(1) if loc else fname, "line": int(loc.group(2)) if loc else 0})
    return r


# ------------------------------------------------------------------------------ TAP (node --test)
def parse_tap(out: str, err: str) -> TestReport:
    r = TestReport("node-test")
    text = out
    counts = {k: int(v) for k, v in re.findall(r"^# (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$", text, flags=re.M)}
    if "tests" not in counts:
        return r
    r.parsed = True
    r.passed, r.failed, r.skipped = counts.get("pass", 0), counts.get("fail", 0) + counts.get("cancelled", 0), counts.get("skipped", 0) + counts.get("todo", 0)
    d = re.search(r"^# duration_ms ([\d.]+)", text, flags=re.M)
    r.duration_s = round(float(d.group(1)) / 1000, 3) if d else None
    lines = text.splitlines()
    for i, l in enumerate(lines):
        m = re.match(r"^(\s*)(not ok|ok) \d+ - (.*?)(?: # (SKIP|TODO).*)?$", l)
        if not m:
            continue
        name = m.group(3)
        if name.endswith(".js") and m.group(1) == "":
            pass
        st = "skipped" if m.group(4) else "passed" if m.group(2) == "ok" else "failed"
        r.cases.append({"name": name, "outcome": st})
        if st == "failed":
            msg, file, line = "", "", 0
            block = lines[i + 1:i + 40]
            for k, nl in enumerate(block):
                if re.match(r"^\s*(not ok|ok) \d+ - ", nl):
                    block = block[:k]
                    break
            for k, nl in enumerate(block):
                mm = re.match(r"^(\s*)error: (.*)$", nl)
                if mm and not msg:
                    val, indent = mm.group(2).strip(), len(mm.group(1))
                    if val in ("|-", "|", ">-", ">"):
                        parts = []
                        for tl in block[k + 1:]:
                            if tl.strip() and len(tl) - len(tl.lstrip()) <= indent:
                                break
                            if tl.strip():
                                parts.append(tl.strip())
                        msg = " | ".join(parts[:4])
                    else:
                        msg = val.strip("'\"")
            loc = re.search(r"(?:/work/)?([^\s():'\"]+\.[jt]sx?):(\d+):\d+", "\n".join(block))
            if loc:
                file, line = loc.group(1), int(loc.group(2))
            r.failures.append({"name": name, "message": _short(msg or "test en échec"), "file": file, "line": line})
    return r


def parse_custom(exit_code: Optional[int], out: str, err: str) -> TestReport:
    r = TestReport("custom", parsed=True)
    if exit_code == 0:
        r.passed = 1
        r.cases.append({"name": "custom", "outcome": "passed"})
    else:
        r.failed = 1
        r.cases.append({"name": "custom", "outcome": "failed"})
        r.failures.append({"name": "custom", "message": _short((err or out).strip().splitlines()[-1] if (err or out).strip() else f"code de sortie {exit_code}"),
                           "file": "", "line": 0})
    return r


def parse(framework: str, exit_code: Optional[int], out: str, err: str) -> TestReport:
    if framework == "pytest":
        return parse_pytest(out, err)
    if framework == "unittest":
        return parse_unittest(out, err)
    if framework in ("jest", "vitest"):
        return parse_jest_like(framework, out, err)
    if framework == "node-test":
        return parse_tap(out, err)
    return parse_custom(exit_code, out, err)
