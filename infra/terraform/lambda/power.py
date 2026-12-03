"""Start the AI support line's server from a private link: https://<function-url>/?token=<start-token>.

GET with the right token: start the server if it is stopped and say what state it is in. Anything else: 403.
The server stops itself when no call is active (a CloudWatch alarm), so the link is all a demo needs.
"""

import hmac
import json
import os

import boto3

ec2 = boto3.client("ec2")
ssm = boto3.client("ssm")
cloudwatch = boto3.client("cloudwatch")
_token: str | None = None


def _expected() -> str:
    global _token
    if _token is None:
        _token = ssm.get_parameter(Name=os.environ["TOKEN_PARAMETER"], WithDecryption=True)["Parameter"]["Value"]
    return _token


def _reply(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body),
    }


def handler(event, context):
    given = (event.get("queryStringParameters") or {}).get("token", "")
    # compare bytes: compare_digest raises TypeError on non-ASCII str, which would be a 500 instead of a 403
    if not given or not hmac.compare_digest(given.encode(), _expected().encode()):
        return _reply(403, {"error": "forbidden"})
    instance_id = os.environ["INSTANCE_ID"]
    inst = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
    state = inst["State"]["Name"]
    if state == "stopped":
        ec2.start_instances(InstanceIds=[instance_id])
        # The idle alarm still holds the zero readings from before the stop. Report "in use" first, then reset the
        # alarm, so it cannot fire again before the server publishes its own (boot grace) readings.
        cloudwatch.put_metric_data(Namespace="AiSupportLine", MetricData=[{
            "MetricName": "ActiveCalls", "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
            "Value": 1, "Unit": "Count"}])
        alarm = os.environ.get("IDLE_ALARM")
        if alarm:
            cloudwatch.set_alarm_state(AlarmName=alarm, StateValue="OK", StateReason="started from the start link")
        return _reply(200, {"state": "starting", "note": "The support line will answer in about 2 minutes."})
    if state == "stopping":
        return _reply(409, {"state": state, "note": "The server is stopping; try again in a minute."})
    return _reply(200, {"state": state, "public_ip": inst.get("PublicIpAddress")})
