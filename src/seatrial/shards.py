"""Splits tests across machines so that they all finish at about the same time."""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping
from statistics import median


def split(tests: Iterable[str], seconds: Mapping[str, float], count: int) -> list[list[str]]:
    """Gives each test, longest first, to the machine with the least work so far.

    Every machine calls this with the same input and takes its own part, so the result must not
    depend on the order of `tests`.
    """
    tests = sorted(set(tests))
    typical = median([seconds[t] for t in tests if t in seconds] or [1.0])
    cost = {t: seconds.get(t, typical) for t in tests}
    parts: list[list[str]] = [[] for _ in range(count)]
    load = [(0.0, i) for i in range(count)]
    for test in sorted(tests, key=lambda t: (-cost[t], t)):
        total, i = heapq.heappop(load)
        parts[i].append(test)
        heapq.heappush(load, (total + cost[test], i))
    return parts
