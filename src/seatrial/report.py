"""The report that each CI machine uploads, and failure fingerprints."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from typing import Any
from xml.etree import ElementTree

VERSION = 1
OUTCOMES = {"passed", "failed", "flaky", "skipped"}
VOLATILE = [
    (re.compile(r"0x[0-9a-fA-F]+"), "<address>"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<uuid>"),
    (re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.+-]+){2,}"), "<path>"),
    (re.compile(r"\d+(?:\.\d+)?"), "<n>"),
]


def failure(kind: str, message: str, where: str) -> dict[str, str]:
    """Describes a failure. Failures with the same `print` probably have the same cause."""
    first = next((line.strip() for line in message.splitlines() if line.strip()), "")
    stable = first
    for pattern, name in VOLATILE:
        stable = pattern.sub(name, stable)
    print_ = hashlib.sha1(f"{kind}|{stable}|{where}".encode()).hexdigest()[:10]
    return {"kind": kind, "message": first[:300], "where": where, "print": print_}


def pack(report: dict[str, Any]) -> bytes:
    return gzip.compress(json.dumps(report, separators=(",", ":")).encode(), mtime=0)


def unpack(data: bytes) -> dict[str, Any]:
    """Reads a report and rejects one that the pipeline could not store."""
    report = json.loads(gzip.decompress(data))
    for name, kind in (("suite", str), ("sha", str), ("run", str), ("shard", int), ("shards", int), ("tests", list)):
        if not isinstance(report.get(name), kind):
            raise ValueError(f"report has no valid {name!r}")
    if report.get("v") != VERSION or not 1 <= report["shard"] <= report["shards"]:
        raise ValueError("report has an unknown version or an impossible shard number")
    for test in report["tests"]:
        if test.get("outcome") not in OUTCOMES or not isinstance(test.get("id"), str):
            raise ValueError("report has a test without a valid id and outcome")
    return report


def from_junit(xml: bytes) -> list[dict[str, Any]]:
    """Tests from a JUnit XML file, which most test runners in other languages can write."""
    tests: dict[str, dict[str, Any]] = {}
    for case in ElementTree.fromstring(xml).iter("testcase"):
        name = "::".join(filter(None, (case.get("classname"), case.get("name"))))
        test: dict[str, Any] = {"id": name, "outcome": "passed", "seconds": float(case.get("time") or 0)}
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is not None:
            test["outcome"] = "failed"
            message = problem.get("message") or problem.text or ""
            test["failure"] = failure(problem.get("type") or "Failure", message, case.get("classname") or "")
        elif case.find("skipped") is not None:
            test["outcome"] = "skipped"
        before = tests.get(name)
        if before and {before["outcome"], test["outcome"]} == {"passed", "failed"}:
            # Listed twice with different results: the runner retried it.
            test = {**test, "outcome": "flaky", "failure": before.get("failure") or test.get("failure")}
        tests[name] = test
    return list(tests.values())
