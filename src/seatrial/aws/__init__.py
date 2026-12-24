"""The AWS side: four Lambda functions around one bucket, one queue and one table."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from functools import cache
from typing import Any

NAMESPACE = "Seatrial"


@cache
def client(service: str) -> Any:
    import boto3

    return boto3.client(service)


@cache
def table() -> Any:
    import boto3

    return boto3.resource("dynamodb").Table(os.environ["TABLE"])


def log(event: str, **details: Any) -> None:
    """One JSON line per event, so CloudWatch Logs Insights can query the fields."""
    print(json.dumps({"event": event, **details}, default=str))


def put_metrics(suite: str, values: Iterable[tuple[str, float, str]]) -> None:
    data = [
        {"MetricName": name, "Value": value, "Unit": unit, "Dimensions": [{"Name": "Suite", "Value": suite}]}
        for name, value, unit in values
    ]
    if data:
        client("cloudwatch").put_metric_data(Namespace=NAMESPACE, MetricData=data)
