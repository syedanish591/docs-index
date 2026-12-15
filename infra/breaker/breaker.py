"""Cost circuit breaker: when the traffic alarm fires, stop the demo by setting its reserved
concurrency to 0 (Lambda then rejects every call without billing it). Re-enable by hand:

    aws lambda put-function-concurrency --function-name docs-index-demo \
        --reserved-concurrent-executions 2 --region ap-south-1

Triggered by SNS. It does nothing else and can touch only the one function (its role is bounded).
"""

import os

import boto3  # in the Lambda runtime


def handler(event, context):
    name = os.environ["TARGET_FUNCTION"]
    boto3.client("lambda").put_function_concurrency(
        FunctionName=name, ReservedConcurrentExecutions=0
    )
    print(f"circuit breaker tripped: reserved concurrency of {name} set to 0")
    return {"stopped": name}
