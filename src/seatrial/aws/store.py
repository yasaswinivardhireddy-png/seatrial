"""DynamoDB access. One table:

| pk                    | sk                  | what                                         |
|-----------------------|---------------------|----------------------------------------------|
| `BUILD#suite#sha`     | `run#0003`          | the report of one machine, without passes     |
| `BUILD#suite#sha`     | `run#complete`      | written once, by whoever stored the last one |
| `SUITE#suite`         | `TEST#hash`         | a test that is or was flaky                  |
| `SUITES`              | `suite`             | the list of suites                           |

The `recent` index lists a suite's reports by time. Storing a report again writes the same item, so
SQS may deliver a message twice, and a crashed function can start over.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from seatrial.aws import table

KEEP_DAYS = 90
LISTED = 200  # an item holds 400 KB; the full report stays on S3
COMPLETE = "complete"


def put_report(report: dict[str, Any], s3_key: str) -> bool:
    """Stores a report. Returns True for the call that completes the run, and only for that one."""
    suite, sha, run = report["suite"], report["sha"], report["run"]
    kept = ("branch", "committed", "full", "plan", "run", "seconds", "sha", "shard", "shards", "started", "suite")
    tests = report["tests"]
    item = {
        "pk": f"BUILD#{suite}#{sha}",
        "sk": f"{run}#{report['shard']:04}",
        "gpk": f"SUITE#{suite}",
        "gsk": f"{report.get('started', 0):017.3f}#{run}#{report['shard']:04}",
        **{name: report[name] for name in kept if name in report},
        "counts": dict(Counter(test["outcome"] for test in tests)),
        "failed": [_brief(t) for t in tests if t["outcome"] == "failed"][:LISTED],
        "flaky": [_brief(t) for t in tests if t["outcome"] == "flaky"][:LISTED],
        "traced": "trace" in report,
        "report": s3_key,
        "expires": int(time.time()) + KEEP_DAYS * 86400,
    }
    table().put_item(Item=_to_item(item))
    table().put_item(Item={"pk": "SUITES", "sk": suite})
    # Everyone writes first and reads second, so whoever writes last sees all of the reports.
    if len(reports(suite, sha, run)) < report["shards"]:
        return False
    marker = {"pk": item["pk"], "sk": f"{run}#{COMPLETE}", "expires": item["expires"]}
    try:
        table().put_item(Item=marker, ConditionExpression=Attr("pk").not_exists())
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False
    return True


def reports(suite: str, sha: str, run: str | None = None) -> list[dict[str, Any]]:
    condition = Key("pk").eq(f"BUILD#{suite}#{sha}")
    if run:
        condition &= Key("sk").begins_with(f"{run}#")
    found = _query(KeyConditionExpression=condition, ConsistentRead=True)
    return [item for item in found if not item["sk"].endswith(COMPLETE)]


def recent(suite: str, limit: int) -> list[dict[str, Any]]:
    """The newest reports of a suite, oldest first."""
    pages = _query(KeyConditionExpression=Key("gpk").eq(f"SUITE#{suite}"), IndexName="recent", ScanIndexForward=False)
    return [item for item, _ in zip(pages, range(limit), strict=False)][::-1]


def suites() -> list[str]:
    return [item["sk"] for item in _query(KeyConditionExpression=Key("pk").eq("SUITES"))]


def verdicts(suite: str) -> dict[str, dict[str, Any]]:
    """What was decided about flaky tests, by test."""
    condition = Key("pk").eq(f"SUITE#{suite}") & Key("sk").begins_with("TEST#")
    return {item["test"]: item for item in _query(KeyConditionExpression=condition)}


def put_verdict(suite: str, test: str, **details: Any) -> None:
    key = hashlib.sha1(test.encode()).hexdigest()  # a test's name can be longer than a sort key may be
    table().put_item(Item=_to_item({"pk": f"SUITE#{suite}", "sk": f"TEST#{key}", "test": test, **details}))


def _brief(test: dict[str, Any]) -> dict[str, Any]:
    return {name: test[name] for name in ("id", "failure") if name in test}


def _query(**arguments: Any) -> Iterator[dict[str, Any]]:
    while True:
        page = table().query(**arguments)
        yield from (_from_item(item) for item in page["Items"])
        if "LastEvaluatedKey" not in page:
            return
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _to_item(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value), parse_float=Decimal)


def _from_item(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _from_item(inner) for name, inner in value.items()}
    if isinstance(value, list):
        return [_from_item(inner) for inner in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value
