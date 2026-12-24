"""The `seatrial` command: gates releases, finds culprits and sends reports from other test runners."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from seatrial import culprit, report, state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seatrial", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    gate = commands.add_parser("gate", help="exit with 0 if this commit may be released, with 1 if not")
    gate.add_argument("--sha", help="commit to release (default: the current one)")
    gate.add_argument("--wait", type=float, default=300, help="seconds to wait for missing reports")

    find = commands.add_parser("culprit", help="find the commit that broke a test, or that made it flaky")
    find.add_argument("test", help="for example tests/test_app.py::test_total")
    find.add_argument("--good", required=True, help="a commit from before the problem")
    find.add_argument("--bad", default="HEAD", help="a commit with the problem (default: HEAD)")

    find.add_argument("--flake-rate", type=float, help="how often the test fails without the problem")
    find.add_argument("--catch-rate", type=float, default=0.98, help="how often it fails with the problem")
    find.add_argument("--confidence", type=float, default=0.99)

    junit = commands.add_parser("junit", help="send JUnit XML files, for tests that do not use pytest")
    junit.add_argument("files", nargs="+", type=Path)

    junit.add_argument("--shard", default="1/1", metavar="I/N")

    version = commands.add_parser("state-version", help="print the version of the state that all machines should use")

    for command in (gate, find, junit, version):
        command.add_argument(
            "--suite", default=os.environ.get("SEATRIAL_SUITE", "tests"), help="name of the test suite"
        )

    options = parser.parse_args(argv)
    return {"gate": _gate, "culprit": _culprit, "junit": _junit, "state-version": _state_version}[options.command](
        options
    )


def _gate(options: argparse.Namespace) -> int:
    sha = options.sha or state.build_info(Path.cwd())["sha"]
    deadline = time.monotonic() + options.wait
    while True:
        answer = _ask_gate({"suite": options.suite, "sha": sha})
        if not answer["waiting"] or time.monotonic() > deadline:
            break
        time.sleep(5)
    print(f"{'SHIP' if answer['ship'] else 'HOLD'} {options.suite} {sha[:12]}")
    for reason in answer["reasons"]:
        print(f"  {reason}")
    for cause in answer["causes"]:
        print(f"\n  {cause.get('kind', 'Failure')} in {cause.get('where', '?')}: {cause.get('message', '')}")
        for test in cause["tests"][:10]:
            print(f"    {test}")
        if len(cause["tests"]) > 10:
            print(f"    and {len(cause['tests']) - 10} more")
    return 0 if answer["ship"] else 1


def _ask_gate(question: dict[str, Any]) -> dict[str, Any]:
    reply = state.client("lambda").invoke(
        FunctionName=os.environ.get("SEATRIAL_GATE", "seatrial-gate"), Payload=json.dumps(question).encode()
    )
    answer = json.loads(reply["Payload"].read())
    if "FunctionError" in reply:
        raise SystemExit(f"seatrial: the gate failed, so nothing is released: {answer.get('errorMessage', answer)}")
    return answer


def _culprit(options: argparse.Namespace) -> int:
    rate = options.flake_rate
    if rate is None:
        rate = state.load(options.suite).get("flaky", {}).get(options.test, {}).get("rate", 0.02)
    root = Path(state._git(Path.cwd(), "rev-parse", "--show-toplevel") or ".")
    commit, sure, runs, size = culprit.find_commit(
        root, options.good, options.bad, options.test, rate, options.catch_rate, options.confidence
    )
    print(f"ran the test {runs} times to search {size} commits ({sure:.1%} sure)")
    if sure < options.confidence:
        print("no clear answer")
        return 2
    if commit is None:
        print("no commit in this range broke the test: it is only flaky")
        return 1
    show = ["git", "-C", str(root), "--no-pager", "show", "-s", "--format=%h %an, %ad%n%s", "--date=short", commit]
    print(subprocess.run(show, capture_output=True, text=True, check=True).stdout.strip())
    return 0


def _junit(options: argparse.Namespace) -> int:
    shard, _, shards = options.shard.partition("/")
    tests = [test for file in options.files for test in report.from_junit(file.read_bytes())]
    body = {
        "v": report.VERSION,
        "suite": options.suite,
        **state.build_info(Path.cwd()),
        "shard": int(shard),
        "shards": int(shards),
        "full": True,
        "started": time.time(),
        "seconds": round(sum(test["seconds"] for test in tests), 3),
        "tests": tests,
    }
    print(state.send(body))
    return 1 if any(test["outcome"] == "failed" for test in tests) else 0


def _state_version(options: argparse.Namespace) -> int:
    """Prints nothing if there is no state yet, and then every test runs."""
    try:
        found = state.client("s3").head_object(Bucket=os.environ["SEATRIAL_BUCKET"], Key=state.state_key(options.suite))
        print(found.get("VersionId", ""))
    except Exception as error:  # noqa: BLE001 - CI must not depend on this
        print(f"seatrial: {type(error).__name__}: {error}", file=sys.stderr)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
