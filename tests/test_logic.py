import random

import pytest

from seatrial import culprit, report
from seatrial.flaky import Record, attempts_needed, has_recovered, is_flaky
from seatrial.shards import split


def test_split_runs_every_test_once_and_does_not_depend_on_order():
    rng = random.Random(1)
    tests = [f"t{i}" for i in range(500)]
    seconds = {t: rng.expovariate(1) for t in tests[:450]}  # 50 tests are new
    parts = split(tests, seconds, 7)
    assert sorted(test for part in parts for test in part) == sorted(tests)
    rng.shuffle(tests)
    assert split(tests, seconds, 7) == parts


def test_split_balances_time_instead_of_counting_tests():
    seconds = {"slow": 60.0, **{f"fast{i}": 1.0 for i in range(60)}}
    loads = [sum(seconds[t] for t in part) for part in split(seconds, seconds, 2)]
    assert loads == [60.0, 60.0]


def test_split_with_more_machines_than_tests():
    assert sorted(map(len, split(["a", "b"], {}, 4))) == [0, 0, 1, 1]


@pytest.mark.parametrize(
    ("flakes", "runs", "expected"),
    [(0, 200, False), (1, 10, False), (2, 200, False), (2, 40, True), (5, 200, True), (3, 3, True)],
)
def test_is_flaky(flakes, runs, expected):
    assert is_flaky(Record([True] * flakes + [False] * (runs - flakes))) is expected


def test_flaky_tests_get_enough_attempts():
    rng = random.Random(2)
    for rate in (0.05, 0.2, 0.4):
        record = Record([rng.random() < rate for _ in range(200)])
        assert rate ** attempts_needed(record) <= 0.0015
    assert attempts_needed(Record([True, False] * 100)) <= 12


def test_recovery_takes_longer_for_a_rare_flake():
    assert has_recovered(Record([True] + [False] * 14), rate=0.2)
    assert not has_recovered(Record([True] + [False] * 14), rate=0.05)
    assert not has_recovered(Record([False] * 100 + [True]), rate=0.2)


def test_culprit_without_noise():
    for guilty in range(33):
        found, sure, runs = culprit.find(33, lambda commit, g=guilty: commit >= g)
        assert found == guilty and sure >= 0.99 and runs <= 10


def test_culprit_of_a_flaky_test():
    rng = random.Random(3)
    right = 0
    for _ in range(300):
        guilty = rng.randrange(64)
        found, _, _ = culprit.find(64, lambda c, g=guilty: rng.random() < (0.98 if c >= g else 0.2), flake_rate=0.2)
        right += found == guilty
    assert right >= 291  # it stops when it is 99% sure


def test_culprit_that_made_a_test_flaky():
    rng = random.Random(4)
    right = 0
    for _ in range(100):
        guilty = rng.randrange(64)
        found, _, _ = culprit.find(
            64, lambda c, g=guilty: c >= g and rng.random() < 0.3, flake_rate=0.0, catch_rate=0.3, max_runs=1000
        )
        right += found == guilty
    assert right >= 95


def test_culprit_says_when_it_is_only_flakiness():
    rng = random.Random(5)
    answers = [culprit.find(64, lambda _: rng.random() < 0.2, flake_rate=0.2)[0] for _ in range(100)]
    assert answers.count(culprit.NOT_A_REGRESSION) >= 90


def test_culprit_works_around_commits_that_do_not_build():
    found, _, _ = culprit.find(40, lambda commit: None if 15 <= commit < 20 else commit >= 25)
    assert found == 25


def test_same_cause_same_fingerprint():
    a = report.failure("KeyError", "'order 17' not found at 0x7f3a, see /tmp/a/b.log", "app.py:load")
    b = report.failure("KeyError", "'order 99' not found at 0x1b2c, see /tmp/x/y.log\nmore", "app.py:load")
    c = report.failure("KeyError", "'order 17' not found at 0x7f3a, see /tmp/a/b.log", "app.py:save")
    assert a["print"] == b["print"] != c["print"]


def test_report_survives_packing_and_bad_ones_are_rejected():
    body = {
        "v": 1,
        "suite": "s",
        "sha": "a",
        "run": "1",
        "shard": 1,
        "shards": 2,
        "tests": [{"id": "t", "outcome": "passed"}],
    }
    assert report.unpack(report.pack(body)) == body
    for wrong in ({"shard": 3}, {"suite": None}, {"v": 9}, {"tests": [{"id": "t", "outcome": "ok"}]}):
        with pytest.raises(ValueError, match="report has"):
            report.unpack(report.pack({**body, **wrong}))


def test_junit_from_another_language():
    xml = b"""<testsuites><testsuite>
      <testcase classname="com.Orders" name="ships" time="0.5"/>
      <testcase classname="com.Orders" name="bills"><failure type="AssertionError" message="1 != 2"/></testcase>
      <testcase classname="com.Orders" name="slow"><skipped/></testcase>
      <testcase classname="com.Orders" name="retried"><error message="timeout"/></testcase>
      <testcase classname="com.Orders" name="retried" time="2"/>
    </testsuite></testsuites>"""
    tests = {t["id"]: t for t in report.from_junit(xml)}
    assert {name.split("::")[1]: t["outcome"] for name, t in tests.items()} == {
        "ships": "passed", "bills": "failed", "slow": "skipped", "retried": "flaky",
    }  # fmt: skip
    assert tests["com.Orders::bills"]["failure"]["kind"] == "AssertionError"
