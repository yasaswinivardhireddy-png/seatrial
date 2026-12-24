"""Decides which tests are flaky and publishes the state file that CI reads. Runs on a schedule."""

from __future__ import annotations

import gzip
import json
import os
import time
from typing import Any

from botocore.exceptions import ClientError

from seatrial import report, state
from seatrial.aws import client, log, put_metrics, store
from seatrial.flaky import Record, attempts_needed, has_recovered, is_flaky

WINDOW = 1600  # reports to look back: 200 builds on 8 machines


def handler(_event: Any = None, _context: Any = None) -> dict[str, Any]:
    result = {suite: judge(suite) for suite in store.suites()}
    put_metrics("all", [("JudgeRan", 1, "Count")])
    return result


def judge(suite: str) -> dict[str, Any]:
    builds = group_builds(store.recent(suite, WINDOW))
    flaky = find_flaky(suite, builds)
    before = read_state(suite)
    after = {"suite": suite, "flaky": flaky, "seconds": before.get("seconds", {}), "trace": before.get("trace")}

    main = os.environ.get("MAIN_BRANCH", "main")
    traced = [b for b in builds if b["complete"] and b["full"] and b["traced"] and b["branch"] == main]
    if traced and traced[-1]["sha"] != (after["trace"] or {}).get("sha"):
        after |= state.from_reports([read_report(machine["report"]) for machine in traced[-1]["machines"]])

    if after != before:  # the machines of one build should all see the same file, so do not rewrite it for nothing
        body = gzip.compress(json.dumps(after, separators=(",", ":"), sort_keys=True).encode(), mtime=0)
        client("s3").put_object(Bucket=os.environ["BUCKET"], Key=state.state_key(suite), Body=body)
    put_metrics(suite, [("KnownFlakyTests", len(flaky), "Count")])
    log("judged", suite=suite, builds=len(builds), flaky=len(flaky), changed=after != before)
    return {"builds": len(builds), "flaky": flaky}


def group_builds(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Puts the reports of each build together, in the order in which the builds started."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for machine in reports:
        groups.setdefault((machine["sha"], machine["run"]), []).append(machine)
    return [
        {
            "sha": sha,
            "branch": machines[0].get("branch"),
            "machines": machines,
            "complete": len(machines) == machines[0]["shards"],
            "full": all(machine.get("full") for machine in machines),
            "traced": all(machine.get("traced") for machine in machines if machine["counts"]),
            "flaky": {test["id"]: test.get("failure", {}) for machine in machines for test in machine["flaky"]},
        }
        for (sha, _), machines in groups.items()
    ]


def find_flaky(suite: str, builds: list[dict[str, Any]]) -> dict[str, Any]:
    """Returns the flaky tests with the attempts each needs, and remembers every decision."""
    verdicts = store.verdicts(suite)
    flaky: dict[str, Any] = {}
    failure: dict[str, Any]
    for test in sorted({test for build in builds for test in build["flaky"]} | set(verdicts)):
        # A build that ran only some of the tests says nothing about a test that is not in its report.
        record = Record([test in build["flaky"] for build in builds if build["full"] or test in build["flaky"]])
        known = verdicts.get(test, {})
        recovered = "rate" in known and has_recovered(record, known["rate"])
        if known.get("state") == "flaky" and recovered:
            store.put_verdict(suite, test, state="recovered", since=int(time.time()), rate=known["rate"])
            log("recovered", suite=suite, test=test, clean_runs=record.clean)
        elif not recovered and (known.get("state") == "flaky" or is_flaky(record)):
            verdict = {"rate": round(record.flakes / record.runs, 4), "attempts": attempts_needed(record)}
            if known.get("state") != "flaky":
                failure = next((build["flaky"][test] for build in reversed(builds) if test in build["flaky"]), {})
                store.put_verdict(suite, test, state="flaky", since=int(time.time()), failure=failure, **verdict)
                log("flaky", suite=suite, test=test, **verdict)
            flaky[test] = verdict
    return flaky


def read_state(suite: str) -> dict[str, Any]:
    try:
        found = client("s3").get_object(Bucket=os.environ["BUCKET"], Key=state.state_key(suite))
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return {}
        raise
    return json.loads(gzip.decompress(found["Body"].read()))


def read_report(key: str) -> dict[str, Any]:
    return report.unpack(client("s3").get_object(Bucket=os.environ["BUCKET"], Key=key)["Body"].read())
