"""The Lambda functions against moto, an emulation of AWS."""

import json
import time

import boto3
import pytest
from moto import mock_aws

from seatrial import aws, report, state
from seatrial.aws import gate, ingest, judge, redrive, store

SUITE = "shipments"


@pytest.fixture(autouse=True)
def cloud(monkeypatch):
    for name, value in {
        "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test", "AWS_DEFAULT_REGION": "ap-south-2",
        "TABLE": "seatrial", "BUCKET": "reports", "GATE_ALARMS": "",
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    with mock_aws():
        aws.client.cache_clear()
        aws.table.cache_clear()
        location = {"LocationConstraint": "ap-south-2"}
        boto3.client("s3").create_bucket(Bucket="reports", CreateBucketConfiguration=location)
        attributes = [{"AttributeName": name, "AttributeType": "S"} for name in ("pk", "sk", "gpk", "gsk")]
        boto3.client("dynamodb").create_table(
            TableName="seatrial",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=attributes,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "recent",
                    "KeySchema": [
                        {"AttributeName": "gpk", "KeyType": "HASH"},
                        {"AttributeName": "gsk", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        yield
    aws.client.cache_clear()
    aws.table.cache_clear()


def make(sha="a1", run="1", shard=1, shards=1, started=None, **outcomes):
    tests = [
        {
            "id": f"t.py::{name}",
            "outcome": outcome,
            "seconds": 0.5,
            **(
                {} if outcome == "passed" else {"failure": report.failure("AssertionError", f"{name} is 1", "app.py:f")}
            ),
        }
        for name, outcome in outcomes.items()
    ]
    return {
        "v": 1, "suite": SUITE, "sha": sha, "run": run, "branch": "main", "shard": shard, "shards": shards,
        "plan": "p", "full": True, "started": started or time.time(), "seconds": 2.5,
        "committed": int(time.time()) - 60, "tests": tests,
    }  # fmt: skip


def deliver(*bodies, damaged=False):
    """Uploads reports and calls the function the way S3 and SQS do."""
    messages = []
    for i, body in enumerate(bodies):
        key = state.report_key(body)
        data = b"damaged" if damaged else report.pack(body)
        boto3.client("s3").put_object(Bucket="reports", Key=key, Body=data)
        notification = {
            "Records": [{"s3": {"bucket": {"name": "reports"}, "object": {"key": key.replace("+", "%2B")}}}]
        }
        messages.append({"messageId": f"m{i}", "body": json.dumps(notification)})
    return ingest.handler({"Records": messages})


def metric(name, suite=SUITE):
    points = boto3.client("cloudwatch").get_metric_statistics(
        Namespace="Seatrial", MetricName=name, Dimensions=[{"Name": "Suite", "Value": suite}], Period=3600,
        StartTime=time.time() - 3600, EndTime=time.time() + 3600, Statistics=["Sum", "SampleCount"],
    )["Datapoints"]  # fmt: skip
    return sum(p["Sum"] for p in points), sum(p["SampleCount"] for p in points)


def test_reports_are_counted_once_even_if_they_arrive_twice_and_out_of_order():
    parts = [make(shard=i, shards=3, **{f"test_{i}": "passed", f"other_{i}": "flaky"}) for i in (1, 2, 3)]
    assert deliver(parts[2], parts[0], parts[2]) == {"batchItemFailures": []}
    assert metric("TestsRun") == (0, 0), "the build is not complete yet"
    deliver(parts[1], parts[1], parts[0])
    assert metric("TestsRun") == (6, 1)
    assert metric("TestsFlaky") == (3, 1)
    assert len(store.reports(SUITE, "a1")) == 3


def test_a_damaged_report_does_not_hold_up_the_others():
    good, bad = make(sha="good", test_a="passed"), make(sha="bad", test_a="passed")
    assert deliver(bad, damaged=True) == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
    assert deliver(good) == {"batchItemFailures": []}
    assert ingest.handler({"Records": [{"messageId": "t", "body": '{"Event": "s3:TestEvent"}'}]}) == {
        "batchItemFailures": []
    }


def test_gate_ships_a_good_build_and_measures_lead_time():
    deliver(make(shard=1, shards=2, test_a="passed"), make(shard=2, shards=2, test_b="flaky"))
    answer = gate.handler({"suite": SUITE, "sha": "a1"})
    assert answer["ship"] and answer["reasons"] == []
    assert 60 <= metric("LeadTimeSeconds")[0] < 120


def test_gate_waits_for_missing_reports_and_groups_failures_by_cause():
    assert gate.handler({"suite": SUITE, "sha": "a1"})["waiting"]
    deliver(make(shard=1, shards=3, test_a="passed"))
    answer = gate.handler({"suite": SUITE, "sha": "a1"})
    assert not answer["ship"] and answer["waiting"] and answer["reasons"] == ["2 of 3 reports missing: 2, 3"]

    deliver(make(shard=2, shards=3, test_b="failed", test_c="passed"), make(shard=3, shards=3))
    answer = gate.handler({"suite": SUITE, "sha": "a1"})
    assert not answer["ship"] and not answer["waiting"]
    assert answer["reasons"] == ["1 test failed, probably for 1 reason"]
    assert answer["causes"][0]["tests"] == ["t.py::test_b"]


def test_gate_holds_when_machines_disagree_or_an_alarm_fires(monkeypatch):
    deliver(make(shard=1, shards=2, test_a="passed"), make(shard=2, shards=2, test_b="passed") | {"plan": "other"})
    assert "split the tests differently" in gate.handler({"suite": SUITE, "sha": "a1"})["reasons"][0]

    deliver(make(sha="b2", test_a="passed"))
    monkeypatch.setenv("GATE_ALARMS", "orders-errors,orders-latency")
    assert "alarm orders-errors does not exist" in gate.handler({"suite": SUITE, "sha": "b2"})["reasons"]
    cloudwatch = boto3.client("cloudwatch")
    for name in ("orders-errors", "orders-latency"):
        cloudwatch.put_metric_alarm(
            AlarmName=name, MetricName="Errors", Namespace="Orders", Period=60, EvaluationPeriods=1, Threshold=1,
            Statistic="Sum", ComparisonOperator="GreaterThanThreshold",
        )  # fmt: skip
    assert gate.handler({"suite": SUITE, "sha": "b2"})["ship"]
    cloudwatch.set_alarm_state(AlarmName="orders-errors", StateValue="ALARM", StateReason="test")
    assert gate.handler({"suite": SUITE, "sha": "b2"})["reasons"] == ["alarm orders-errors is firing"]


def test_gate_looks_at_the_newest_run_of_a_commit():
    deliver(make(run="1", started=1000, test_a="failed"), make(run="2", started=2000, test_a="passed"))
    assert gate.handler({"suite": SUITE, "sha": "a1"})["ship"]
    assert not gate.handler({"suite": SUITE, "sha": "a1", "run": "1"})["ship"]


def builds(count, start, flaky_every, **others):
    for i in range(start, start + count):
        outcome = "flaky" if flaky_every and i % flaky_every == 0 else "passed"
        deliver(make(sha=f"c{i}", run=str(i), started=1000 + i, test_flaky=outcome, **others))


def published():
    return judge.read_state(SUITE)


def test_judge_finds_flaky_tests_and_notices_when_they_are_fixed():
    builds(30, start=1, flaky_every=6, test_good="passed", test_broken="failed")
    judge.handler()
    flaky = published()["flaky"]
    assert list(flaky) == ["t.py::test_flaky"], "a test that keeps failing is broken, not flaky"
    assert flaky["t.py::test_flaky"]["attempts"] >= 4
    assert metric("KnownFlakyTests")[0] == 1 and metric("JudgeRan", "all")[0] == 1

    builds(10, start=31, flaky_every=0)
    judge.handler()
    assert list(published()["flaky"]) == ["t.py::test_flaky"], "10 clean runs can be luck"
    builds(10, start=41, flaky_every=0)
    judge.handler()
    assert published()["flaky"] == {}
    judge.handler()
    assert published()["flaky"] == {}, "its old flakes do not count against it again"

    builds(1, start=51, flaky_every=51)
    judge.handler()
    assert list(published()["flaky"]) == ["t.py::test_flaky"], "a relapse counts at once"


def test_judge_publishes_the_newest_traced_build_and_rewrites_the_state_only_when_it_changes():
    versioning = {"Status": "Enabled"}
    boto3.client("s3").put_bucket_versioning(Bucket="reports", VersioningConfiguration=versioning)
    trace = {"files": ["app.py"], "functions": ["app.py::f", "app.py::g"]}
    first = make(sha="old", started=1000, shard=1, shards=2, test_a="passed") | {
        "trace": trace | {"tests": {"t.py::test_a": [0]}}
    }
    second = make(sha="old", started=1000, shard=2, shards=2, test_b="passed") | {
        "trace": trace | {"tests": {"t.py::test_b": [1]}}
    }
    deliver(first)
    judge.handler()
    assert not published().get("trace"), "half of the build is missing"
    deliver(second)
    judge.handler()
    saved = published()
    assert saved["trace"]["sha"] == "old" and set(saved["trace"]["tests"]) == {"t.py::test_a", "t.py::test_b"}
    assert saved["seconds"] == {"t.py::test_a": 0.5, "t.py::test_b": 0.5}

    def versions():
        found = boto3.client("s3").list_object_versions(Bucket="reports", Prefix="state/")
        return len(found["Versions"])

    before = versions()
    judge.handler()
    deliver(make(sha="new", started=2000, test_a="passed"))
    judge.handler()
    assert versions() == before


def test_dead_letters_get_one_more_chance_and_are_then_parked(monkeypatch):
    sqs = boto3.client("sqs")
    main, dead = (sqs.create_queue(QueueName=name)["QueueUrl"] for name in ("reports", "dead"))
    monkeypatch.setenv("QUEUE_URL", main)
    monkeypatch.setenv("DEAD_QUEUE_URL", dead)
    monkeypatch.setenv("TOPIC_ARN", boto3.client("sns").create_topic(Name="alerts")["TopicArn"])
    for i in range(23):
        sqs.send_message(QueueUrl=dead, MessageBody=f"report {i}")
    assert redrive.handler() == {"replayed": 23, "parked": 0}

    moved = 0
    while batch := sqs.receive_message(QueueUrl=main, MaxNumberOfMessages=10, MessageAttributeNames=["All"]).get(
        "Messages"
    ):
        for message in batch:  # they fail again
            sqs.send_message(QueueUrl=dead, MessageBody=message["Body"], MessageAttributes=message["MessageAttributes"])
            sqs.delete_message(QueueUrl=main, ReceiptHandle=message["ReceiptHandle"])
            moved += 1
    assert moved == 23
    assert redrive.handler() == {"replayed": 0, "parked": 23}
    assert boto3.client("s3").list_objects_v2(Bucket="reports", Prefix="parked/")["KeyCount"] == 23
