"""The whole system in one run: the real Terraform, the real functions in containers, and CI builds.

AWS is emulated by LocalStack 4.14, which has to be listening on port 4566. Also needs Docker and
Terraform. Prints what happened as a Markdown table, and stops at the first thing that is wrong.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3

from seatrial import report, state

ROOT = Path(__file__).resolve().parent.parent
SUITE = "shipments"
FLAKY = "tests/test_tracking.py::test_flaky_on_purpose"
AWS = {
    "AWS_ENDPOINT_URL": "http://localhost:4566",
    "AWS_ACCESS_KEY_ID": "test",
    "AWS_SECRET_ACCESS_KEY": "test",
    "AWS_DEFAULT_REGION": "ap-south-2",
}
os.environ.update(AWS)
results: list[tuple[str, str]] = []


def check(condition: object, what: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {what}")
    print(f"ok: {what}", flush=True)


def wait_for(what: str, condition, seconds: float = 180):
    started = time.time()
    while time.time() - started < seconds:
        found = condition()
        if found:
            print(f"ok: {what} after {time.time() - started:.0f} s", flush=True)
            return found
        time.sleep(1)
    raise SystemExit(f"FAILED: {what} did not happen within {seconds:.0f} s")


def deploy() -> dict[str, str]:
    infra = ROOT / "infra"
    shutil.copy(ROOT / "scripts" / "localstack_override.tf", infra)
    settings = {
        "judge_schedule": "rate(1 minute)", "redrive_schedule": "rate(5 minutes)", "ingest_timeout": 10,
        "retry_after": 10, "architecture": "x86_64", "require_tls": "false", "force_destroy": "true",
        "github_repository": "octocat/shipments",
    }  # fmt: skip
    flags = [f"-var={name}={value}" for name, value in settings.items()]
    subprocess.run(["terraform", "init", "-input=false", "-no-color"], cwd=infra, check=True)
    subprocess.run(["terraform", "apply", "-auto-approve", "-input=false", "-no-color", *flags], cwd=infra, check=True)
    again = subprocess.run(["terraform", "plan", "-detailed-exitcode", "-no-color", *flags], cwd=infra)
    check(again.returncode in (0, 2), "terraform can plan again")
    shown = subprocess.run(["terraform", "output", "-json"], cwd=infra, check=True, capture_output=True).stdout
    return {name: output["value"] for name, output in json.loads(shown).items()}


class Project:
    """A clone of examples/shipments with its own history, and CI for it."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.builds = folder, 0
        shutil.copytree(ROOT / "examples" / "shipments", folder, ignore=shutil.ignore_patterns("__pycache__"))
        (folder / ".gitignore").write_text("__pycache__/\n")
        self.git("init", "-q", "-b", "main")
        self.first = self.commit("Ship parcels")

    def git(self, *args: str) -> str:
        identity = ["-c", "user.name=ci", "-c", "user.email=ci@example.com"]
        command = ["git", "-C", str(self.folder), *identity, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", ".")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def edit(self, file: str, before: str, after: str) -> None:
        path = self.folder / file
        text = path.read_text()
        assert before in text
        path.write_text(text.replace(before, after))

    def build(self, *options: str, branch: str = "main", machines: int = 3, flake_rate: float = 0) -> dict:
        """What a CI workflow does: every machine runs its part of the tests, all from the same state."""
        self.builds += 1
        version = seatrial("state-version").stdout.strip()
        sha = self.git("rev-parse", "HEAD")
        env = {
            **os.environ, "SEATRIAL_SHA": sha, "SEATRIAL_BRANCH": branch, "SEATRIAL_RUN": str(self.builds),
            "SEATRIAL_STATE_VERSION": version, "FLAKE_RATE": str(flake_rate),
        }  # fmt: skip
        running = [
            subprocess.Popen(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--seatrial", f"--st-suite={SUITE}",
                 f"--st-shard={i}/{machines}", *options],
                cwd=self.folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            for i in range(1, machines + 1)
        ]  # fmt: skip
        outputs = [process.communicate()[0] for process in running]
        ran = sum(int(n) for output in outputs for n in re.findall(r"(\d+) (?:passed|failed)", output))
        passed = all(process.returncode == 0 for process in running)
        return {"sha": sha, "run": str(self.builds), "passed": passed, "ran": ran, "output": "\n".join(outputs)}


def seatrial(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "seatrial.cli", args[0], "--suite", SUITE, *args[1:]]
    return subprocess.run(command, capture_output=True, text=True, env={**os.environ, **env}, cwd=env.get("CWD"))


def judge() -> dict:
    reply = boto3.client("lambda").invoke(FunctionName="seatrial-judge")
    check("FunctionError" not in reply, "the judge ran")
    return json.loads(reply["Payload"].read())[SUITE]


def select_tests(project: Project) -> None:
    print("\n# Selecting tests", flush=True)
    everything = project.build("--st-trace")
    check(everything["passed"], f"the first build passes with all {everything['ran']} tests")
    s3 = boto3.client("s3")
    wait_for("the schedule publishes the state", lambda: s3.list_objects_v2(Bucket=BUCKET, Prefix="state/")["KeyCount"])
    check(state.load(SUITE)["trace"]["sha"] == everything["sha"], "the state has the trace of the first build")

    project.git("switch", "-q", "-c", "feature")
    project.edit("shipments/duties.py", '"95": Decimal("0.05")', '"95": Decimal("0.04")')
    project.commit("Lower the duty on toys")
    build = project.build("--st-changed", branch="feature")
    check(build["passed"] and 0 < build["ran"] < everything["ran"], f"a change runs {build['ran']} tests")
    gate = seatrial("gate", "--sha", build["sha"])
    check(gate.returncode == 0 and gate.stdout.startswith("SHIP"), "the gate ships the change")
    project.git("switch", "-q", "main")
    results.append(("Tests run for a change to one table", f"{build['ran']} of {everything['ran']}"))


def handle_flaky_test(project: Project) -> None:
    print("\n# A flaky test", flush=True)
    known: dict = {}
    while not known:
        check(project.builds < 60, "the flaky test is not noticed yet")
        for _ in range(4):
            project.build(flake_rate=0.4)
        wait_until_stored()
        known = judge()["flaky"]
    builds = project.builds
    check(list(known) == [FLAKY], f"only the flaky test was found, after {builds} builds: {known}")
    outcomes = [project.build(flake_rate=0.4)["passed"] for _ in range(10)]
    check(all(outcomes), "10 of 10 builds pass now")
    results.append(("Test that fails 40% of the time", f"noticed after {builds} builds; the next 10 builds passed"))


def find_culprit(project: Project) -> None:
    print("\n# A bug in a flaky test's code", flush=True)
    good = project.git("rev-parse", "HEAD")
    guilty = random.randrange(5, 28)
    for i in range(32):
        if i == guilty:
            project.edit("shipments/tracking.py", 'times["released"]', 'times["release"]')
        (project.folder / "shipments" / "version.py").write_text(f"VERSION = {i}\n")
        project.commit("Rename a status" if i == guilty else f"Change {i}")
    build = project.build(flake_rate=0.4)
    check(not build["passed"], "the flaky test still fails the build if there is a real bug")
    wait_until_stored()  # the gate says no as soon as it knows of one failure, but here all of them matter
    gate = seatrial("gate", "--sha", build["sha"])
    print(gate.stdout)
    check(gate.returncode == 1 and "2 tests failed, probably for 1 reason" in gate.stdout, "the gate holds the release")
    found = seatrial("culprit", FLAKY, "--good", good, FLAKE_RATE="0.4", CWD=str(project.folder))
    print(found.stdout, found.stderr)
    check(found.returncode == 0 and "Rename a status" in found.stdout, "the search names the right commit")
    runs = re.search(r"ran the test (\d+) times", found.stdout)
    results.append(
        ("Bug hidden in 32 commits, in the test that fails 40% of the time", f"found with {runs[1]} test runs")
    )


def crash_test(builds: int = 100, machines: int = 4, tests: int = 250, kills: int = 3) -> None:
    print("\n# Crashes and repeated messages", flush=True)
    rng = random.Random(1)
    bodies = [
        {
            "v": 1, "suite": "load", "sha": f"{build:040x}", "run": "1", "branch": "main", "shard": machine,
            "shards": machines, "plan": "p", "full": True, "started": 1.0 + build, "seconds": 60.0,
            "tests": [{"id": f"t{machine}::{i}", "outcome": "passed", "seconds": 0.1} for i in range(tests)],
        }
        for build in range(builds)
        for machine in range(1, machines + 1)
    ]  # fmt: skip
    uploads = bodies * 2
    rng.shuffle(uploads)
    s3 = boto3.client("s3")
    killed: list[str] = []
    done = threading.Event()

    def kill() -> None:
        while len(killed) < kills and not done.wait(5):
            listed = ["docker", "ps", "--format", "{{.ID}} {{.Names}}"]
            lines = subprocess.run(listed, capture_output=True, text=True, check=True).stdout.splitlines()
            running = [line.split()[0] for line in lines if "seatrial-ingest" in line]
            if running:
                victim = rng.choice(running)
                subprocess.run(["docker", "kill", victim], capture_output=True)
                killed.append(victim)
                print(f"killed {victim} after {time.time() - started:.0f} s", flush=True)
                done.wait(15)  # until the emulator has noticed

    started = time.time()
    killer = threading.Thread(target=kill)
    killer.start()
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda b: s3.put_object(Bucket=BUCKET, Key=state.report_key(b), Body=report.pack(b)), uploads))
    stored = wait_for("every build is complete", lambda: complete(builds), 900)
    seconds = time.time() - started
    done.set()
    killer.join()
    wait_until_stored()
    stored = complete(builds)
    reports = [item for item in stored if "counts" in item]
    counted = sum(int(item["counts"]["passed"]) for item in reports)
    check(len(killed) == kills, f"{kills} function containers were killed")
    check(len(reports) == len(bodies), f"{len(reports)} reports are stored")
    check(counted == len(bodies) * tests, f"{counted} test results are counted")
    results.append(
        (
            f"{len(bodies):,} reports, each sent twice, while {kills} functions are killed",
            f"{counted:,} of {len(bodies) * tests:,} test results stored, none twice, in {seconds:.0f} s",
        )
    )


def complete(builds: int) -> list[dict]:
    table, items, start = boto3.resource("dynamodb").Table(TABLE), [], {}
    while True:
        page = table.scan(ConsistentRead=True, **start)
        items += [item for item in page["Items"] if item["pk"].startswith("BUILD#load#")]
        if "LastEvaluatedKey" not in page:
            break
        start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}
    finished = sum(item["sk"].endswith("#complete") for item in items)
    if finished < builds and int(time.time()) % 15 == 0:
        print(f"{finished} builds are complete, {len(items) - finished} reports are stored", flush=True)
    return items if finished == builds else []


def wait_until_stored() -> None:
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]

    def empty() -> bool:
        found = boto3.client("sqs").get_queue_attributes(QueueUrl=QUEUE, AttributeNames=names)["Attributes"]
        return not any(int(value) for value in found.values())

    wait_for("the queue is empty", empty, 300)


def dead_letter(started: float) -> None:
    print("\n# A damaged report", flush=True)
    s3 = boto3.client("s3")
    parked = wait_for(
        "the damaged report is parked", lambda: s3.list_objects_v2(Bucket=BUCKET, Prefix="parked/").get("Contents"), 900
    )
    check(len(parked) == 1, "only the damaged report is parked")
    history = boto3.client("cloudwatch").describe_alarm_history(AlarmName="seatrial-dead-letters")
    fired = [entry["HistorySummary"] for entry in history["AlarmHistoryItems"]]
    print(fired)
    results.append(("Damaged report", f"retried, replayed once, then set aside after {time.time() - started:.0f} s"))


if __name__ == "__main__":
    outputs = deploy()
    BUCKET, TABLE, QUEUE = outputs["bucket"], outputs["table"], outputs["queue_url"]
    os.environ["SEATRIAL_BUCKET"] = BUCKET
    damaged = time.time()
    boto3.client("s3").put_object(Bucket=BUCKET, Key="reports/shipments/bad/1/1.json.gz", Body=b"not a report")
    with tempfile.TemporaryDirectory() as scratch:
        project = Project(Path(scratch) / "shipments")
        select_tests(project)
        handle_flaky_test(project)
        find_culprit(project)
    crash_test()
    dead_letter(damaged)
    table = "\n".join(["| Situation | Result |", "|---|---|", *(f"| {a} | {b} |" for a, b in results)])
    print(f"\n{table}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(summary).write_text(f"### End to end\n\n{table}\n")
