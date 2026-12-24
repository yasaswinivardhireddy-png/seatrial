"""Runs pytest with the plugin in small projects under git, the way a CI machine does."""

import gzip
import json

import pytest

from seatrial import culprit, report, state

APP = """
PRICE = 5

def price(n):
    return n * PRICE

def weight(n):
    return n * 2

def connect():
    return "db"
"""
TESTS = """
import pytest
import app

@pytest.fixture(scope="module")
def database():
    return app.connect()

@pytest.mark.parametrize("n", [1, 2])
def test_price(n):
    assert app.price(n) == n * 5

def test_weight():
    assert app.weight(2) == 4

def test_first(database):
    assert database

def test_second(database):
    assert database
"""


@pytest.fixture
def project(pytester, git):
    pytester.makepyfile(app=APP, test_app=TESTS)
    (pytester.path / ".gitignore").write_text("__pycache__/\n*.gz\nstdout\nstderr\nrunpytest-*/\n")
    git(pytester.path, "init", "-q", "-b", "main")
    git(pytester.path, "add", ".")
    git(pytester.path, "commit", "-qm", "first")
    return pytester


def run(project, *options, name="report.gz"):
    result = project.runpytest_subprocess("--seatrial", f"--st-report={name}", "-p", "no:cacheprovider", *options)
    file = project.path / name
    return result, report.unpack(file.read_bytes()) if file.exists() else {}


def save_state(project, body, **extra):
    data = json.dumps({**state.from_reports([body]), **extra}).encode()
    (project.path / "state.gz").write_bytes(gzip.compress(data))
    return "--st-state=state.gz"


def ran(body):
    return {test["id"].partition("::")[2] for test in body["tests"]}


def test_runs_only_what_the_change_can_affect(project):
    _, traced = run(project, "--st-trace")
    assert len(traced["tests"]) == 5 and traced["full"]
    saved = save_state(project, traced)

    result, body = run(project, "--st-changed", saved)
    assert ran(body) == set() and result.ret == 0, "nothing changed, so nothing has to run, and that is a success"

    source = (project.path / "app.py").read_text()
    (project.path / "app.py").write_text(source.replace("n * 2", "2 * n"))
    assert ran(run(project, "--st-changed", saved)[1]) == {"test_weight"}

    (project.path / "app.py").write_text(source.replace("PRICE = 5", "PRICE = 6"))
    result, body = run(project, "--st-changed", saved)
    assert ran(body) == {"test_price[1]", "test_price[2]"} and result.ret == 1 and not body["full"]

    (project.path / "app.py").write_text(source.replace('"db"', '"database"'))
    assert ran(run(project, "--st-changed", saved)[1]) == {"test_first", "test_second"}, "both use the shared fixture"

    (project.path / "app.py").write_text(source)
    (project.path / "test_new.py").write_text("def test_new(): pass")
    assert ran(run(project, "--st-changed", saved)[1]) == {"test_new"}

    (project.path / "settings.toml").write_text("x = 1")
    result, body = run(project, "--st-changed", saved)
    assert len(body["tests"]) == 6
    result.stdout.fnmatch_lines(["*all tests: settings.toml is not Python*"])


def test_machines_share_the_tests_and_agree_on_the_plan(project):
    parts = [run(project, f"--st-shard={i}/3", name=f"{i}.gz")[1] for i in (1, 2, 3)]
    assert sorted(t for part in parts for t in ran(part)) == [
        "test_first", "test_price[1]", "test_price[2]", "test_second", "test_weight",
    ]  # fmt: skip
    assert len({part["plan"] for part in parts}) == 1
    assert run(project, "--st-shard=1/2")[1]["plan"] != parts[0]["plan"]


FLAKY = """
from pathlib import Path

def test_it():
    count = Path(__file__).with_name("count.txt")
    n = int(count.read_text()) + 1 if count.exists() else 1
    count.write_text(str(n))
    assert n > FAILS, f"attempt {n}"
"""


def test_a_flaky_test_passes_and_is_reported(project):
    (project.path / "test_flaky.py").write_text(FLAKY.replace("FAILS", "2"))
    result, body = run(project, "test_flaky.py")
    (test,) = body["tests"]
    assert result.ret == 0 and test["outcome"] == "flaky" and test["attempts"] == 3
    assert test["failure"]["kind"] == "AssertionError" and test["failure"]["where"] == "test_flaky.py:test_it"
    result.stdout.fnmatch_lines(["FLAKY test_flaky.py::test_it: failed, then passed on attempt 3"])


def test_a_known_flaky_test_gets_more_attempts_but_can_still_fail(project):
    saved = save_state(project, run(project)[1] | {"trace": {"files": [], "functions": [], "tests": {}}},
                       flaky={"test_flaky.py::test_it": {"attempts": 6}})  # fmt: skip
    (project.path / "test_flaky.py").write_text(FLAKY.replace("FAILS", "5"))
    result, body = run(project, "test_flaky.py", saved)
    assert result.ret == 0 and body["tests"][0]["attempts"] == 6

    (project.path / "count.txt").unlink()
    (project.path / "test_flaky.py").write_text(FLAKY.replace("FAILS", "6"))
    result, body = run(project, "test_flaky.py", saved)
    assert result.ret == 1 and body["tests"][0]["outcome"] == "failed", "a real bug fails every attempt"


def test_ci_goes_on_without_aws(project, monkeypatch):
    monkeypatch.setenv("SEATRIAL_BUCKET", "bucket")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-2")
    result, body = run(project, "--st-changed")
    assert result.ret == 0 and len(body["tests"]) == 5
    result.stdout.fnmatch_lines(["seatrial: no saved state, so all tests run*", "WARNING: report not sent*"])


def test_finds_the_commit_that_broke_a_test(project, git):
    root = project.path
    good = git(root, "rev-parse", "HEAD")
    source = (root / "app.py").read_text()
    for i in range(12):
        source += f"\nX{i} = {i}\n"
        (root / "app.py").write_text(source.replace("n * 2", "n * 3") if i >= 7 else source)
        git(root, "commit", "-qam", f"change {i}")
    commit, sure, runs, size = culprit.find_commit(root, good, "HEAD", "test_app.py::test_weight", 0.02, 0.98, 0.99)
    assert git(root, "show", "-s", "--format=%s", commit) == "change 7"
    assert sure >= 0.99 and runs <= 8 and size == 12
    assert "seatrial" not in git(root, "worktree", "list") and git(root, "status", "--porcelain") == ""
