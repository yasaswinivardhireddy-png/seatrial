"""Which tests are flaky, and how many attempts each one needs.

Teams often switch flaky tests off, and then those tests stop finding bugs. Here every test can
still fail a build. A flaky one only gets more attempts: enough that its usual bad luck almost never
fails a build, while a real bug fails all of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, log, sqrt

MIN_FLAKES = 2  # one flake can be bad luck on one machine
MIN_RATE = 0.005  # a test that flakes less than once in 200 runs is fine with the usual retries
FALSE_ALARMS = 0.001  # how often a flaky test may still fail a build for no reason
MAX_ATTEMPTS = 12


@dataclass
class Record:
    """What one test did in the last runs, oldest first. True means it failed, then passed."""

    flaked: list[bool]

    @property
    def runs(self) -> int:
        return len(self.flaked)

    @property
    def flakes(self) -> int:
        return sum(self.flaked)

    @property
    def clean(self) -> int:
        """Runs since the last flake."""
        return next((i for i, bad in enumerate(reversed(self.flaked)) if bad), self.runs)


def rate_range(hits: int, runs: int, z: float = 1.645) -> tuple[float, float]:
    """Where the true rate probably is (90% Wilson score interval)."""
    if not runs:
        return 0.0, 1.0
    p = hits / runs
    centre = p + z * z / (2 * runs)
    margin = z * sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs))
    scale = 1 + z * z / runs
    return max(0.0, (centre - margin) / scale), min(1.0, (centre + margin) / scale)


def is_flaky(record: Record) -> bool:
    return record.flakes >= MIN_FLAKES and rate_range(record.flakes, record.runs)[0] > MIN_RATE


def attempts_needed(record: Record) -> int:
    """Enough attempts that a test this flaky fails all of them in at most 1 of 1,000 builds."""
    rate = min(rate_range(record.flakes, record.runs)[1], 0.9)
    return min(MAX_ATTEMPTS, max(1, ceil(log(FALSE_ALARMS) / log(rate))))


def has_recovered(record: Record, rate: float) -> bool:
    """True after so many clean runs that a test still this flaky would manage them only 5% of the time."""
    return record.clean >= ceil(log(0.05) / log(1 - min(max(rate, MIN_RATE), 0.95)))
