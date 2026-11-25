"""Scheduled Lambda that stops the RDS instance once it has had no connections for IDLE_MINUTES."""
import os
from datetime import datetime, timedelta, timezone
from functools import cache

import boto3


@cache
def _client(service):
    return boto3.client(service)


def handler(event, context=None):
    instance_id = os.environ["RDS_INSTANCE_ID"]
    idle_minutes = int(os.environ.get("IDLE_MINUTES", "60"))
    decision = {"instance": instance_id, "idle_minutes": idle_minutes, "stopped": False}

    rds = _client("rds")
    status = rds.describe_db_instances(DBInstanceIdentifier=instance_id)["DBInstances"][0]["DBInstanceStatus"]
    if status != "available":
        return {**decision, "reason": f"instance is {status}"}

    end = datetime.now(timezone.utc)
    # 12 datapoints for the default hour; one call returns up to 100,800, so no paging.
    result = _client("cloudwatch").get_metric_data(
        MetricDataQueries=[{"Id": "connections", "MetricStat": {
            "Metric": {"Namespace": "AWS/RDS", "MetricName": "DatabaseConnections",
                       "Dimensions": [{"Name": "DBInstanceIdentifier", "Value": instance_id}]},
            "Period": 300, "Stat": "Maximum"}}],
        StartTime=end - timedelta(minutes=idle_minutes),
        EndTime=end,
    )
    values = result["MetricDataResults"][0]["Values"]
    if not values:
        return {**decision, "reason": "no DatabaseConnections datapoints"}
    if any(values):
        return {**decision, "reason": f"connections seen in the last {idle_minutes} minutes"}

    rds.stop_db_instance(DBInstanceIdentifier=instance_id)
    return {**decision, "stopped": True, "reason": f"no connections for {idle_minutes} minutes"}
