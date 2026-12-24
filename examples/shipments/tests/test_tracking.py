import os
import random

import pytest

from shipments.tracking import ORDER, customs_hours, latest

SCANS = [{"id": i, "time": 3600 * i, "status": status} for i, status in enumerate(ORDER)]


@pytest.mark.parametrize("known", range(1, 6))
def test_latest(known):
    assert latest(SCANS[:known]) == ORDER[known - 1]


def test_late_and_repeated_scans():
    scans = [SCANS[2], SCANS[0], SCANS[1], SCANS[2]]
    assert latest(scans) == "in_customs"


def test_customs_hours():
    assert customs_hours(SCANS) == 1


def test_flaky_on_purpose():
    """Stands in for a race condition: it fails at random, as often as FLAKE_RATE says."""
    assert customs_hours(SCANS) == 1
    assert random.random() >= float(os.environ.get("FLAKE_RATE", "0")), "timed out while waiting for the carrier"
