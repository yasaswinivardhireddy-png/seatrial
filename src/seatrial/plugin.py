"""The pytest plugin: runs this machine's share of the affected tests and reports what happened."""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

import pytest
from _pytest.runner import runtestprotocol

from seatrial import changes, report, state
from seatrial.shards import split
from seatrial.tracing import Tracer


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("seatrial")
    group.addoption("--seatrial", action="store_true", help="turn Seatrial on")
    group.addoption("--st-suite", default=os.environ.get("SEATRIAL_SUITE", "tests"), help="name of this test suite")
    group.addoption("--st-shard", default="1/1", metavar="I/N", help="run part I of N")
    group.addoption("--st-changed", action="store_true", help="run only the tests that the change can affect")
    group.addoption("--st-trace", action="store_true", help="record which functions each test runs")
    group.addoption(
        "--st-retries", type=int, default=2, help="retries for a failed test; known flaky ones may get more"
    )
    group.addoption("--st-state", help="state file to use instead of the one on S3")
    group.addoption("--st-report", help="also write the report to this file")


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("seatrial"):
        config.pluginmanager.register(Seatrial(config), "seatrial-session")


class Seatrial:
    def __init__(self, config: pytest.Config) -> None:
        self.root = config.rootpath
        self.option = config.option
        shard, _, shards = config.option.st_shard.partition("/")
        self.shard, self.shards = int(shard), int(shards)
        if not 1 <= self.shard <= self.shards:
            raise pytest.UsageError("--st-shard must look like 2/8")
        self.state = state.load(config.option.st_suite, config.option.st_state)
        self.flaky: dict[str, Any] = self.state.get("flaky", {})
        self.tests: dict[str, dict[str, Any]] = {}
        self.plan = ""
        self.scope = "all tests"
        self.dropped = 0
        self.started = time.time()
        self.tracer = Tracer(self.root) if config.option.st_trace else None
        self.trace: dict[str, set[str]] = {}
        self.fixtures: dict[Any, set[str]] = {}
        self.running: list[set[str]] = []
        self.problem: dict[str, str] | None = None

    # Choosing tests

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: list[pytest.Item]) -> None:
        collected = [item.nodeid for item in items]
        always = {item.nodeid for item in items if not isinstance(item, pytest.Function)}
        chosen = set(collected)
        if self.option.st_changed:
            chosen = self.affected(chosen, always)
        parts = split(chosen, self.state.get("seconds", {}), self.shards)
        mine = set(parts[self.shard - 1])
        # Machines that disagree about this could leave a test out, so the release gate compares it.
        self.plan = hashlib.sha1("\n".join([str(self.shards), *map(",".join, parts)]).encode()).hexdigest()[:12]
        dropped = [item for item in items if item.nodeid not in mine]
        if dropped:
            items[:] = [item for item in items if item.nodeid in mine]
            config.hook.pytest_deselected(items=dropped)
        self.dropped = len(collected) - len(chosen)

    def affected(self, tests: set[str], always: set[str]) -> set[str]:
        trace = self.state.get("trace")
        if not trace:
            self.scope = "all tests: no trace yet"
            return tests
        try:
            old, new = changes.changed_files(self.root, trace["sha"])
        except (OSError, subprocess.CalledProcessError):
            self.scope = f"all tests: commit {trace['sha'][:10]} is not in this checkout"
            return tests
        change = changes.impact(old, new, changes.python_files(self.root), set(trace["files"]))
        if change.everything:
            self.scope = f"all tests: {change.everything}"
            return tests
        chosen = state.affected_tests(trace, change) & tests
        chosen |= always | {t for t in tests if t not in trace["tests"]}
        self.scope = f"{len(chosen)} of {len(tests)} tests, for {len(old | new)} changed files"
        return chosen

    # Running tests

    def pytest_collection_finish(self) -> None:
        if self.tracer:
            self.tracer.start()  # what ran until now, on import, is not part of any test

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None) -> bool:
        item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
        self.begin()
        attempts = max(1 + self.option.st_retries, self.flaky.get(item.nodeid, {}).get("attempts", 1))
        problems = []
        for attempt in range(attempts):
            if attempt:
                item._initrequest()  # type: ignore[attr-defined]
            self.problem = None
            reports = runtestprotocol(item, log=False, nextitem=nextitem)
            if not any(r.failed for r in reports):
                break
            problems.append(self.problem or report.failure("Error", "unknown", item.nodeid))
        failed = any(r.failed for r in reports)
        skipped = any(r.skipped for r in reports)
        self.tests[item.nodeid] = {
            "id": item.nodeid,
            "outcome": "failed" if failed else "flaky" if problems else "skipped" if skipped else "passed",
            "seconds": round(sum(r.duration for r in reports), 4),
            **({"failure": problems[0], "attempts": attempt + 1} if problems else {}),
        }
        for r in reports:
            item.ihook.pytest_runtest_logreport(report=r)
        self.end(item)
        item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
        return True

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, Any, Any]:
        result = yield
        if result.failed and call.excinfo and not self.problem:
            where = item.nodeid
            for entry in reversed(call.excinfo.traceback):
                path = Path(entry.path)
                if path.is_relative_to(self.root) and "site-packages" not in path.parts:
                    where = f"{path.relative_to(self.root).as_posix()}:{entry.name}"
                    break
            self.problem = report.failure(call.excinfo.typename, str(call.excinfo.value), where)
        return result

    # Recording which functions a test runs

    def begin(self) -> None:
        if self.tracer:
            self.running = [set()]

    def flush(self) -> None:
        ran = self.tracer.take() if self.tracer else set()
        for functions in self.running:
            functions.update(ran)

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(self, fixturedef: Any) -> Generator[None, Any, Any]:
        """A shared fixture runs once, for the first test that needs it, but every user depends on it."""
        if not self.tracer or not self.running or fixturedef.scope == "function":
            return (yield)
        self.flush()
        self.running.append(set())
        try:
            return (yield)
        finally:
            self.flush()
            self.fixtures[fixturedef] = self.running.pop()

    def end(self, item: pytest.Item) -> None:
        if not self.tracer:
            return
        self.flush()
        ran = self.running.pop()
        if isinstance(item, pytest.Function):
            for shared in item._fixtureinfo.name2fixturedefs.values():
                for fixture in shared:
                    ran |= self.fixtures.get(fixture, set())
            path = item.path.relative_to(self.root).as_posix() if item.path.is_relative_to(self.root) else ""
            ran.add(f"{path}::{getattr(item.function, '__qualname__', item.name).split('.<locals>.')[0]}")
        self.trace[item.nodeid] = ran

    # Reporting

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED and (self.dropped or self.shards > 1):
            session.exitstatus = pytest.ExitCode.OK
        body: dict[str, Any] = {
            "v": report.VERSION,
            "suite": self.option.st_suite,
            **state.build_info(self.root),
            "shard": self.shard,
            "shards": self.shards,
            "plan": self.plan,
            "full": not self.dropped,
            "started": round(self.started, 3),
            "seconds": round(time.time() - self.started, 3),
            "tests": list(self.tests.values()),
        }
        if self.tracer:
            if self.tests:
                body["trace"] = state.pack_trace(self.trace, self.tracer.files())
            self.tracer.stop()
        self.sent = state.send(body, self.option.st_report)

    def pytest_terminal_summary(self, terminalreporter: Any) -> None:
        terminalreporter.section("seatrial")
        terminalreporter.line(f"ran part {self.shard} of {self.shards} of {self.scope}")
        for test in self.tests.values():
            if test["outcome"] == "flaky":
                terminalreporter.line(f"FLAKY {test['id']}: failed, then passed on attempt {test['attempts']}")

        terminalreporter.line(self.sent)


def pytest_report_header(config: pytest.Config) -> Iterator[str] | list[str]:
    return ["seatrial: on"] if config.getoption("seatrial") else []
