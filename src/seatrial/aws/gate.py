"""Decides whether a commit may be released. The deployment pipeline calls this function."""

from __future__ import annotations

import os
import time
from typing import Any

from seatrial.aws import client, log, put_metrics, store


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    suite, sha = event["suite"], event["sha"]
    found = store.reports(suite, sha, event.get("run"))
    newest = max(found, key=lambda machine: machine.get("started", 0), default={}).get("run")
    machines = [machine for machine in found if machine["run"] == newest]
    decision = decide(machines, _alarm_problems())
    if decision["ship"] and machines[0].get("committed"):
        put_metrics(suite, [("LeadTimeSeconds", max(0, time.time() - machines[0]["committed"]), "Seconds")])
    log("gate", suite=suite, sha=sha, run=newest, **decision)
    return {"suite": suite, "sha": sha, "run": newest, **decision}


def decide(machines: list[dict[str, Any]], problems: list[str]) -> dict[str, Any]:
    if not machines:
        return {"ship": False, "waiting": True, "reasons": ["no reports yet"], "causes": []}
    expected = machines[0]["shards"]
    missing = sorted(set(range(1, expected + 1)) - {machine["shard"] for machine in machines})
    failed = [test for machine in machines for test in machine["failed"]]
    causes = group_by_cause(failed)
    reasons = []
    if missing:
        reasons.append(f"{len(missing)} of {expected} reports missing: {', '.join(map(str, missing))}")
    if len({machine.get("plan") for machine in machines}) > 1:
        reasons.append("the machines split the tests differently, so some may not have run")
    if failed:
        reasons.append(f"{_count(len(failed), 'test')} failed, probably for {_count(len(causes), 'reason')}")
    reasons += problems
    return {"ship": not reasons, "waiting": bool(missing) and not failed, "reasons": reasons, "causes": causes}


def group_by_cause(failed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Puts failures with the same fingerprint together, the most common first."""
    groups: dict[str, dict[str, Any]] = {}
    for test in failed:
        failure = test.get("failure", {})
        group = groups.setdefault(failure.get("print", test["id"]), {**failure, "tests": []})
        group["tests"].append(test["id"])
    return sorted(groups.values(), key=lambda group: -len(group["tests"]))


def _alarm_problems() -> list[str]:
    """Nothing is released while production has a problem. A misspelled alarm must not go unnoticed either."""
    names = {name for name in os.environ.get("GATE_ALARMS", "").split(",") if name}
    if not names:
        return []
    found = client("cloudwatch").describe_alarms(AlarmNames=sorted(names))["MetricAlarms"]
    states = {alarm["AlarmName"]: alarm["StateValue"] for alarm in found}
    firing = sorted(name for name, value in states.items() if value == "ALARM")
    unknown = sorted(names - states.keys())
    return [f"alarm {name} is firing" for name in firing] + [f"alarm {name} does not exist" for name in unknown]


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"
