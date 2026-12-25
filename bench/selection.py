"""Measures change-based test selection on a real project.

    bugs     puts random bugs into the project, one at a time, and checks that the tests that catch
             them are among the selected ones
    history  replays real commits and compares the selected tests with the full suite

Run it from a clone of the project, with the project and Seatrial installed. `--part 3/20` does one
part of the work, `summary` combines the parts.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import json
import os
import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path
from queue import Queue
from statistics import mean, median

from seatrial import report, state

SWAPS = {
    ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
    ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.And: ast.Or, ast.Or: ast.And,
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Add, ast.Div: ast.Mult,
}  # fmt: skip


def mutable(node: ast.AST) -> bool:
    if isinstance(node, ast.Compare):
        return type(node.ops[0]) in SWAPS
    if isinstance(node, (ast.BoolOp, ast.BinOp)):
        return type(node.op) in SWAPS
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (bool, int))
    return isinstance(node, (ast.If, ast.While)) or (isinstance(node, ast.Return) and node.value is not None)


def mutate(node: ast.AST) -> str:
    if isinstance(node, ast.Compare):
        before = type(node.ops[0])
        node.ops[0] = SWAPS[before]()
        return f"{before.__name__} became {SWAPS[before].__name__}"
    if isinstance(node, (ast.BoolOp, ast.BinOp)):
        before = type(node.op)
        node.op = SWAPS[before]()
        return f"{before.__name__} became {SWAPS[before].__name__}"
    if isinstance(node, ast.Constant):
        old = node.value
        node.value = not old if isinstance(old, bool) else old + 1
        return f"{old} became {node.value}"
    if isinstance(node, ast.Return):
        node.value = ast.Constant(None)
        return "returned None"
    node.test = ast.UnaryOp(ast.Not(), node.test)
    return f"negated the condition of {type(node).__name__.lower()}"


def make_bug(root: Path, files: list[str], rng: random.Random) -> tuple[str, str, str]:
    """Changes one random spot, on import or in a function, in one random source file."""
    while True:
        path = rng.choice(files)
        tree = ast.parse((root / path).read_text(encoding="utf-8"))
        spots = [node for node in ast.walk(tree) if mutable(node)]
        if spots:
            spot = rng.choice(spots)
            what = f"{path}:{spot.lineno} {mutate(spot)}"
            return path, ast.unparse(ast.fix_missing_locations(tree)), what


class Lab:
    """A few worktrees, so that several test runs can go on at once."""

    def __init__(self, repo: Path, scratch: Path, jobs: int, tests: list[str]) -> None:
        self.repo, self.scratch, self.jobs, self.tests = repo, scratch, jobs, tests
        self.trees: Queue[Path] = Queue()
        scratch.mkdir(parents=True, exist_ok=True)
        for i in range(jobs):
            tree = scratch / f"tree{i}"
            if not tree.exists():
                git(repo, "worktree", "add", "--quiet", "--detach", str(tree))
            self.trees.put(tree)

    def each(self, work, items: list) -> list:
        def task(item):
            tree = self.trees.get()
            try:
                return work(tree, item)
            finally:
                self.trees.put(tree)

        with ThreadPoolExecutor(self.jobs) as pool:
            return list(pool.map(task, items))

    def pytest(self, tree: Path, *options: str, limit: float | None = None) -> tuple[int | None, float]:
        """Returns the exit code, or None after `limit` seconds, and the time it took."""
        command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *self.tests, *options]
        started = time.time()
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            code = subprocess.run(command, cwd=tree, capture_output=True, timeout=limit, env=env).returncode
        except subprocess.TimeoutExpired:
            code = None
        return code, time.time() - started

    def traced(self, tree: Path, commit: str) -> Path:
        """Runs the full suite on a commit and saves what the tests did."""
        saved = self.scratch / f"{commit[:12]}.json.gz"
        if not saved.exists():
            git(tree, "checkout", "--quiet", "--force", commit)
            code, _ = self.pytest(tree, "--seatrial", "--st-trace", "--st-retries=0", f"--st-report={saved}.part")
            if code != 0:
                raise SystemExit(f"the suite does not pass on {commit[:12]} (exit code {code})")
            body = report.unpack(Path(f"{saved}.part").read_bytes())
            saved.write_bytes(gzip.compress(json.dumps(state.from_reports([body])).encode()))
            os.replace(f"{saved}.part", self.scratch / f"{commit[:12]}.report.gz")
        return saved


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


def part_of(items: list, part: str) -> list:
    index, count = map(int, part.split("/"))
    return items[len(items) * (index - 1) // count : len(items) * index // count]


def bugs(lab: Lab, options: argparse.Namespace) -> list[dict]:
    commit = git(lab.repo, "rev-parse", "HEAD").strip()
    saved = lab.each(lab.traced, [commit])[0]
    trace = json.loads(gzip.decompress(saved.read_bytes()))["trace"]
    files = sorted(f for f in trace["files"] if "/tests/" not in f and not f.endswith("conftest.py"))
    rng = random.Random(options.seed)
    made = [make_bug(lab.repo, files, rng) for _ in range(options.count)]

    def check(tree: Path, bug: tuple[str, str, str]) -> dict:
        path, text, what = bug
        git(tree, "checkout", "--quiet", "--force", commit)
        (tree / path).write_text(text, encoding="utf-8")
        out = tree.parent / f"{tree.name}.selected.gz"
        out.unlink(missing_ok=True)
        flags = ("--seatrial", "--st-changed", "--st-retries=0", f"--st-state={saved}", f"--st-report={out}")
        code, seconds = lab.pytest(tree, "-x", *flags, limit=options.limit)
        caught = by_all = code != 0
        if not caught:
            # The tests that run the changed code have just passed in time, so there is no endless loop to wait for.
            chosen = {test["id"] for test in report.unpack(out.read_bytes())["tests"]}
            everything = tree.parent / f"{tree.name}.all.gz"
            by_all = lab.pytest(tree, "--seatrial", "--st-retries=0", f"--st-report={everything}")[0] != 0
            failed = {t["id"] for t in report.unpack(everything.read_bytes())["tests"] if t["outcome"] == "failed"}
            caught = bool(failed & chosen)  # a randomized test can miss a bug once and catch it the next time
        git(tree, "checkout", "--quiet", "--force", commit)
        result = {"bug": what, "selected_catch_it": caught, "all_catch_it": by_all, "seconds": round(seconds, 1)}
        print(json.dumps(result), flush=True)
        return result

    return lab.each(check, part_of(made, options.part))


def history(lab: Lab, options: argparse.Namespace) -> list[dict]:
    listed = git(lab.repo, "rev-list", "--first-parent", f"--max-count={options.count + 1}", "HEAD").split()[::-1]
    pairs = part_of(list(pairwise(listed)), options.part)
    lab.each(lab.traced, sorted({commit for pair in pairs for commit in pair}))

    def outcomes(commit: str) -> dict[str, dict]:
        body = report.unpack((lab.scratch / f"{commit[:12]}.report.gz").read_bytes())
        return {test["id"]: test for test in body["tests"]}

    def check(tree: Path, pair: tuple[str, str]) -> dict:
        parent, commit = pair
        before, after = outcomes(parent), outcomes(commit)
        git(tree, "checkout", "--quiet", "--force", commit)
        out = tree.parent / f"{tree.name}.selected.gz"
        flags = ("--seatrial", "--st-changed", f"--st-state={lab.traced(tree, parent)}", f"--st-report={out}")
        _, seconds = lab.pytest(tree, *flags)
        chosen = {test["id"] for test in report.unpack(out.read_bytes())["tests"]}
        different = {t for t in after if t not in before or before[t]["outcome"] != after[t]["outcome"]}
        full = report.unpack((lab.scratch / f"{commit[:12]}.report.gz").read_bytes())["seconds"]
        result = {
            "commit": commit[:12],
            "subject": git(lab.repo, "show", "-s", "--format=%s", commit).strip()[:80],
            "tests": len(after),
            "selected": len(chosen),
            "work": sum(after[t]["seconds"] for t in chosen if t in after) / sum(t["seconds"] for t in after.values()),
            "seconds": round(seconds, 1),
            "all_seconds": full,
            "different": len(different),
            "missed": sorted(different - chosen),
        }
        print(json.dumps(result), flush=True)
        return result

    return lab.each(check, pairs)


def split(files: list[str]) -> str:
    """Compares ways to split the suite, from the reports `split-<method>-<machine>.gz`."""
    names = {"none": "1 machine", "count": "8 machines, same number of tests", "time": "8 machines, same time"}
    lines = ["| | Slowest machine | Fastest machine | Tests |", "|---|---:|---:|---:|"]
    for method, name in names.items():
        parts = [report.unpack(Path(f).read_bytes()) for f in files if Path(f).name.split("-")[1] == method]
        times = [part["seconds"] for part in parts]
        lines.append(f"| {name} | {max(times):.0f} s | {min(times):.0f} s | {sum(len(p['tests']) for p in parts)} |")
    return "\n".join(lines)


def summary(results: list[dict]) -> str:
    if "bug" in results[0]:
        real = [r for r in results if r["all_catch_it"]]
        caught = [r for r in real if r["selected_catch_it"]]
        lines = [
            f"{len(results)} random bugs, {len(real)} of them caught by the full suite.",
            f"The selected tests caught {len(caught)} of those {len(real)}"
            f" in a median of {median(r['seconds'] for r in caught):.0f} s.",
            *(f"MISSED {r['bug']}" for r in real if not r["selected_catch_it"]),
        ]
    else:
        shares = [r["selected"] / r["tests"] for r in results]
        none = sum(not r["selected"] for r in results)
        lines = [
            f"{len(results)} real commits, {results[-1]['tests']} tests in the newest.",
            f"Selected tests: median {median(shares):.1%}, mean {mean(shares):.1%}; {none} commits needed no test.",
            f"Test time: median {median(r['work'] for r in results):.1%}, mean {mean(r['work'] for r in results):.1%}.",
            f"{sum(r['different'] for r in results)} tests were new or changed their outcome;"
            f" {sum(len(r['missed']) for r in results)} of them were not selected.",
            *(f"MISSED {r['commit']}: {', '.join(r['missed'][:5])}" for r in results if r["missed"]),
        ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("trace", "bugs", "history", "split", "summary"))
    parser.add_argument("files", nargs="*", help="for summary and split: the results of all parts")
    parser.add_argument("--tests", default=".", help="what to pass to pytest")
    parser.add_argument("--count", type=int, default=100, help="number of bugs or commits")
    parser.add_argument("--part", default="1/1")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--limit", type=float, default=1800, help="seconds after which a bug counts as an endless loop")
    parser.add_argument("--scratch", type=Path, default=Path("../selection-bench"))
    parser.add_argument("--out", type=Path, default=Path("results.json"))
    options = parser.parse_args()
    if options.what == "split":
        print(split(options.files))
        return
    if options.what == "summary":
        print(summary([result for file in options.files for result in json.loads(Path(file).read_text())]))
        return
    lab = Lab(Path.cwd(), options.scratch.resolve(), options.jobs, options.tests.split())
    if options.what == "trace":
        lab.each(lab.traced, [git(lab.repo, "rev-parse", "HEAD").strip()])
        return
    results = {"bugs": bugs, "history": history}[options.what](lab, options)
    options.out.write_text(json.dumps(results, indent=1))
    print(summary(results))


if __name__ == "__main__":
    main()
