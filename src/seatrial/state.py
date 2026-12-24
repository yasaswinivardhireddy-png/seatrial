"""What CI machines exchange with AWS: they read one state file and write one report each.

The state file says which tests are flaky, how long each test takes and what it runs. If AWS
cannot be reached, CI still works: every test runs, and only the report is missing.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from seatrial import report
from seatrial.changes import Impact


def load(suite: str, file: str | None = None) -> dict[str, Any]:
    bucket = os.environ.get("SEATRIAL_BUCKET")
    try:
        if file:
            return json.loads(gzip.decompress(Path(file).read_bytes()))
        # All machines of a build must read the same version. Empty means that there was none when the build began.
        version = os.environ.get("SEATRIAL_STATE_VERSION")
        if bucket and version != "":
            extra = {"VersionId": version} if version else {}
            found = client("s3").get_object(Bucket=bucket, Key=state_key(suite), **extra)
            return json.loads(gzip.decompress(found["Body"].read()))
    except Exception as error:  # noqa: BLE001 - CI must not depend on this
        print(f"seatrial: no saved state, so all tests run ({type(error).__name__}: {error})")
    return {}


def send(body: dict[str, Any], file: str | None = None) -> str:
    data = report.pack(body)
    if file:
        Path(file).write_bytes(data)
    bucket = os.environ.get("SEATRIAL_BUCKET")
    if not bucket:
        return f"report written to {file}" if file else "report not sent: SEATRIAL_BUCKET is not set"
    try:
        client("s3").put_object(Bucket=bucket, Key=report_key(body), Body=data)
    except Exception as error:  # noqa: BLE001 - the release gate holds a build with a missing report
        return f"WARNING: report not sent ({type(error).__name__}: {error})"
    return f"report sent to s3://{bucket}/{report_key(body)}"


def client(service: str) -> Any:
    import boto3
    from botocore.config import Config

    retries = {"max_attempts": 4, "mode": "standard"}
    return boto3.client(service, config=Config(connect_timeout=5, read_timeout=30, retries=retries))


def state_key(suite: str) -> str:
    return f"state/{suite}.json.gz"


def report_key(body: Mapping[str, Any]) -> str:
    return f"reports/{body['suite']}/{body['sha']}/{body['run']}/{body['shard']}.json.gz"


def build_info(root: Path) -> dict[str, Any]:
    env = os.environ
    sha = env.get("SEATRIAL_SHA") or env.get("GITHUB_SHA") or _git(root, "rev-parse", "HEAD") or "unknown"
    branch = env.get("SEATRIAL_BRANCH") or env.get("GITHUB_HEAD_REF") or env.get("GITHUB_REF_NAME")
    run = env.get("SEATRIAL_RUN") or "-".join(filter(None, (env.get("GITHUB_RUN_ID"), env.get("GITHUB_RUN_ATTEMPT"))))
    return {
        "sha": sha,
        "branch": branch or _git(root, "rev-parse", "--abbrev-ref", "HEAD") or "unknown",
        "run": run or f"local-{int(time.time())}",
        "committed": int(_git(root, "show", "-s", "--format=%ct", sha) or 0),
    }


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def pack_trace(ran: Mapping[str, set[str]], files: Iterable[str]) -> dict[str, Any]:
    functions = sorted(set().union(*ran.values()))
    index = {function: i for i, function in enumerate(functions)}
    tests = {test: sorted(index[f] for f in functions) for test, functions in ran.items()}
    return {"files": sorted(files), "functions": functions, "tests": tests}


def from_reports(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """The part of the state that comes from one complete, traced build."""
    ran, files = {}, set()
    for part in (r["trace"] for r in reports if "trace" in r):
        files |= set(part["files"])
        for test, indexes in part["tests"].items():
            ran[test] = {part["functions"][i] for i in indexes}
    seconds = {test["id"]: test["seconds"] for r in reports for test in r["tests"]}
    return {"seconds": seconds, "trace": {"sha": reports[0]["sha"], **pack_trace(ran, files)}}


def affected_tests(trace: Mapping[str, Any], change: Impact) -> set[str]:
    hit = {i for i, function in enumerate(trace["functions"]) if change.hits(function)}
    return {test for test, ran in trace["tests"].items() if not hit.isdisjoint(ran)}
