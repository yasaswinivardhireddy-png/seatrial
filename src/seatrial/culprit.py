"""Finds the commit that broke a test, even when the test is flaky.

`git bisect` halves the range after every run, so one flaky result sends it the wrong way for good.
This search keeps a probability for every commit instead. Each result shifts the probabilities by as
much as the test can be trusted, and the next commit to run is the one expected to teach the most.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from math import log2
from pathlib import Path

NOT_A_REGRESSION = -1


@dataclass
class Search:
    """Commits are numbered from oldest (0) to newest; the culprit is the first bad one."""

    size: int
    flake_rate: float = 0.02  # how often the test fails on a good commit
    catch_rate: float = 0.98  # how often it fails on a bad commit
    chance: list[float] = field(init=False)  # one per commit, then "none of them"

    def __post_init__(self) -> None:
        self.chance = [0.95 / self.size] * self.size + [0.05]
        self.untestable: set[int] = set()

    def record(self, commit: int, failed: bool) -> None:
        bad = self.catch_rate if failed else 1 - self.catch_rate
        good = self.flake_rate if failed else 1 - self.flake_rate
        weighed = [p * (bad if culprit <= commit else good) for culprit, p in enumerate(self.chance)]
        total = sum(weighed)
        self.chance = [p / total for p in weighed]

    def next(self) -> int | None:
        """The testable commit whose result is expected to reduce the uncertainty the most."""
        best, choice, broken = 0.0, None, 0.0
        for commit in range(self.size):
            broken += self.chance[commit]  # the chance that this commit already has the bug
            if commit in self.untestable:
                continue
            fails = broken * self.catch_rate + (1 - broken) * self.flake_rate
            gain = _entropy(fails) - broken * _entropy(self.catch_rate) - (1 - broken) * _entropy(self.flake_rate)
            if gain > best + 1e-12:
                best, choice = gain, commit
        return choice

    def answer(self) -> tuple[int, float]:
        top = max(range(self.size + 1), key=lambda i: self.chance[i])
        return (NOT_A_REGRESSION if top == self.size else top), self.chance[top]


def _entropy(p: float) -> float:
    return 0.0 if p <= 0 or p >= 1 else -p * log2(p) - (1 - p) * log2(1 - p)


def find(
    size: int,
    fails: Callable[[int], bool | None],
    flake_rate: float = 0.02,
    catch_rate: float = 0.98,
    confidence: float = 0.99,
    max_runs: int = 200,
) -> tuple[int, float, int]:
    """Returns the culprit's number, how sure that is, and the number of test runs it took.

    `fails(commit)` runs the test once. It returns None if the commit cannot be tested.
    """
    search = Search(size, min(max(flake_rate, 0.005), 0.9), min(max(catch_rate, 0.1), 0.995))
    runs = 0
    while runs < max_runs and search.answer()[1] < confidence:
        commit = search.next()
        if commit is None:
            break
        result = fails(commit)
        runs += 1
        if result is None:
            search.untestable.add(commit)
        else:
            search.record(commit, result)
    culprit, sure = search.answer()
    return culprit, sure, runs


def commits_between(root: Path, good: str, bad: str) -> list[str]:
    """Commits after `good` up to and including `bad`, oldest first."""
    listed = subprocess.run(
        ["git", "-C", str(root), "rev-list", "--reverse", "--first-parent", f"{good}..{bad}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split()


def test_runner(root: Path, commits: list[str], test: str, where: Path) -> Callable[[int], bool | None]:
    """Runs one test in a separate worktree, so your checkout stays as it is."""
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "worktree", "add", "--quiet", "--detach", str(where), commits[-1]], check=True)

    def fails(commit: int) -> bool | None:
        subprocess.run(["git", "-C", str(where), "checkout", "--quiet", "--force", commits[commit]], check=True)
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", test],
            cwd=where,
            capture_output=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        return {0: False, 1: True}.get(done.returncode)

    return fails


def find_commit(
    root: Path, good: str, bad: str, test: str, flake_rate: float, catch_rate: float, confidence: float
) -> tuple[str | None, float, int, int]:
    """Returns the commit (None if the test is only flaky), the confidence, the runs and the range size."""
    commits = commits_between(root, good, bad)
    if not commits:
        raise ValueError(f"there are no commits between {good} and {bad}")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        where = Path(scratch) / "tree"
        try:
            fails = test_runner(root, commits, test, where)
            culprit, sure, runs = find(len(commits), fails, flake_rate, catch_rate, confidence)
        finally:
            subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(where)], capture_output=True)
    return (None if culprit == NOT_A_REGRESSION else commits[culprit]), sure, runs, len(commits)
