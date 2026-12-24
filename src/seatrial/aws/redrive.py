"""Handles dead letters, so that nobody has to. An alarm on the dead-letter queue calls this function.

Most reports end up there because something else was down for a moment, so each gets one more chance.
A report that fails again is broken: it moves to `parked/` on S3, and the team gets one message.
"""

from __future__ import annotations

import json
import os
from typing import Any

from seatrial.aws import client, log


def handler(_event: Any = None, _context: Any = None) -> dict[str, int]:
    sqs, dead = client("sqs"), os.environ["DEAD_QUEUE_URL"]
    parked: list[str] = []
    replayed = 0
    while True:
        batch = sqs.receive_message(
            QueueUrl=dead, MaxNumberOfMessages=10, MessageAttributeNames=["All"], VisibilityTimeout=60
        ).get("Messages", [])
        if not batch:
            break
        for message in batch:
            # Act first and delete second: a crash in between repeats a step, and every step may be repeated.
            if "replayed" in message.get("MessageAttributes", {}):
                key = f"parked/{message['MessageId']}.json"
                body = json.dumps(message, indent=1).encode()
                client("s3").put_object(Bucket=os.environ["BUCKET"], Key=key, Body=body)
                parked.append(key)
            else:
                sqs.send_message(
                    QueueUrl=os.environ["QUEUE_URL"],
                    MessageBody=message["Body"],
                    MessageAttributes={"replayed": {"DataType": "String", "StringValue": "yes"}},
                )
                replayed += 1
            sqs.delete_message(QueueUrl=dead, ReceiptHandle=message["ReceiptHandle"])
    if parked:
        client("sns").publish(
            TopicArn=os.environ["TOPIC_ARN"],
            Subject=f"Seatrial: {len(parked)} test reports could not be read",
            Message="They failed twice and are now in s3://{}:\n{}".format(os.environ["BUCKET"], "\n".join(parked)),
        )
    log("dead_letters", replayed=replayed, parked=len(parked))
    return {"replayed": replayed, "parked": len(parked)}
