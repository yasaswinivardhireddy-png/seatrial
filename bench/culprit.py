"""Compares ways to find the commit that broke a flaky test. Prints a Markdown table.

Every trial hides a culprit in a range of commits. The test fails on good commits at the flake rate
and on bad commits 98% of the time.
"""

from __future__ import annotations

import argparse
import random
from functools import partial

from seatrial.culprit import find


def run_test(rng: random.Random, culprit: int, flake_rate: float, commit: int) -> bool:
    return rng.random() < (0.98 if commit >= culprit else flake_rate)


def bisect(size: int, fails, votes: int) -> tuple[int, int]:
    """`git bisect`, deciding each step by the majority of `votes` runs. Stops early once decided."""
    low, high, runs = 0, size - 1, 0
    while low < high:
        middle = (low + high) // 2
        bad = good = 0
        while max(bad, good) <= votes // 2:
            runs += 1
            if fails(middle):
                bad += 1
            else:
                good += 1
        low, high = (low, middle) if bad > good else (middle + 1, high)
    return low, runs


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--trials", type=int, default=2000)
    args.add_argument("--commits", type=int, default=128)
    options = args.parse_args()
    methods = {
        "git bisect": lambda size, fails, _: bisect(size, fails, 1),
        "git bisect, best of 3": lambda size, fails, _: bisect(size, fails, 3),
        "git bisect, best of 5": lambda size, fails, _: bisect(size, fails, 5),
        "Seatrial": lambda size, fails, rate: find(size, fails, rate, 0.98)[::2],
    }
    print(f"{options.trials} trials per cell, {options.commits} commits: right answers (mean test runs)\n")
    print("| Flake rate | " + " | ".join(methods) + " |\n|---:|" + "---:|" * len(methods))
    for rate in (0.0, 0.05, 0.1, 0.2, 0.3, 0.5):
        cells = []
        for method in methods.values():
            rng = random.Random(7)
            right = total = 0
            for _ in range(options.trials):
                culprit = rng.randrange(options.commits)
                fails = partial(run_test, rng, culprit, rate)
                found, runs = method(options.commits, fails, rate)
                right += found == culprit
                total += runs
            cells.append(f"{right / options.trials:.1%} ({total / options.trials:.1f})")
        print(f"| {rate:.0%} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
