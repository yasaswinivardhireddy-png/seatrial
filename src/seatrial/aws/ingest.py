"""Stores reports. S3 tells SQS about each new report, and SQS calls this function with a batch."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from urllib.parse import unquote_plus

from seatrial import report
from seatrial.aws import client, log, put_metrics, store


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    failed = []
    for message in event["Records"]:
        try:
            for bucket, key in _new_objects(json.loads(message["body"])):
                _store(bucket, key)
        except Exception as error:  # noqa: BLE001 - one bad report must not hold up the others
            log("report_failed", message=message["messageId"], error=f"{type(error).__name__}: {error}")
            failed.append({"itemIdentifier": message["messageId"]})
    # SQS delivers only these again. After three attempts it moves them to the dead-letter queue.
    return {"batchItemFailures": failed}


def _new_objects(body: dict[str, Any]) -> Iterator[tuple[str, str]]:
    for record in body.get("Records", []):  # S3 also sends a test event, without records
        yield record["s3"]["bucket"]["name"], unquote_plus(record["s3"]["object"]["key"])


def _store(bucket: str, key: str) -> None:
    body = report.unpack(client("s3").get_object(Bucket=bucket, Key=key)["Body"].read())
    completed = store.put_report(body, key)
    log("report_stored", key=key, tests=len(body["tests"]), completed=completed)
    if completed:
        _measure(body["suite"], store.reports(body["suite"], body["sha"], body["run"]))


def _measure(suite: str, machines: list[dict[str, Any]]) -> None:
    def count(outcome: str) -> int:
        return sum(machine["counts"].get(outcome, 0) for machine in machines)

    put_metrics(
        suite,
        [
            ("BuildSeconds", max(machine.get("seconds", 0) for machine in machines), "Seconds"),
            ("BuildFailed", 1 if count("failed") else 0, "Count"),
            ("TestsRun", sum(sum(machine["counts"].values()) for machine in machines), "Count"),
            ("TestsFailed", count("failed"), "Count"),
            ("TestsFlaky", count("flaky"), "Count"),
        ],
    )
