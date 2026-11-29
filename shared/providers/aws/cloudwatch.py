"""CloudWatch metrics reader: the AWS adapter of the ``MetricsReader`` port (platform audit Phase 3a, C-18).

Reads this deployment's own API Gateway, Aurora, ElastiCache and SQS metrics with one ``GetMetricData`` call. Terraform
gives the tenant-management Lambda the resource names (all optional; a signal with no resource configured reads None):

    METRICS_API_ID            the HTTP API's id (stage ``$default``)
    METRICS_DB_CLUSTER_ID     the Aurora cluster identifier
    METRICS_CACHE_CLUSTER_ID  the ElastiCache cluster id
    METRICS_QUEUES            JSON: {"sms": {"queue": "<name>", "dlq": "<name>"}, ...}

The IAM policy allows ``cloudwatch:GetMetricData`` only. CloudWatch has no resource-level permissions for reading
metrics, so the policy cannot narrow it to these resources; the adapter only ever asks for them.
"""

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.providers.base import MetricSignal, parse_metric_queues

# signal → (namespace, metric, statistic, which resource it needs)
_RESOURCE_METRICS: dict[str, tuple[str, str, str, str]] = {
    MetricSignal.API_REQUESTS: ("AWS/ApiGateway", "Count", "Sum", "api"),
    MetricSignal.API_5XX: ("AWS/ApiGateway", "5xx", "Sum", "api"),
    MetricSignal.API_LATENCY_P95_MS: ("AWS/ApiGateway", "Latency", "p95", "api"),
    MetricSignal.DB_CONNECTIONS: ("AWS/RDS", "DatabaseConnections", "Maximum", "db"),
    MetricSignal.DB_CPU_PERCENT: ("AWS/RDS", "CPUUtilization", "Average", "db"),
    MetricSignal.CACHE_MEMORY_PERCENT: ("AWS/ElastiCache", "DatabaseMemoryUsagePercentage", "Maximum", "cache"),
    MetricSignal.CACHE_EVICTIONS: ("AWS/ElastiCache", "Evictions", "Sum", "cache"),
}


class CloudWatchMetricsReader:
    """MetricsReader backed by CloudWatch ``GetMetricData``."""

    def __init__(self, region: str | None = None) -> None:
        self._region = region or os.environ.get("AWS_REGION", "eu-west-1")
        self._api_id = os.environ.get("METRICS_API_ID", "").strip()
        self._db_cluster = os.environ.get("METRICS_DB_CLUSTER_ID", "").strip()
        self._cache_cluster = os.environ.get("METRICS_CACHE_CLUSTER_ID", "").strip()
        self._queues = parse_metric_queues(os.environ.get("METRICS_QUEUES", ""))
        self._client: Any = None

    @staticmethod
    def configured() -> bool:
        """True when Terraform set at least one resource for this adapter to read."""
        keys = ("METRICS_API_ID", "METRICS_DB_CLUSTER_ID", "METRICS_CACHE_CLUSTER_ID", "METRICS_QUEUES")
        return any(os.environ.get(k, "").strip() for k in keys)

    def _cloudwatch(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("cloudwatch", region_name=self._region)
        return self._client

    def queues(self) -> list[str]:
        """The queue keys from ``METRICS_QUEUES``."""
        return sorted(self._queues)

    def _dimensions(self, resource: str) -> list[dict[str, str]] | None:
        if resource == "api" and self._api_id:
            return [{"Name": "ApiId", "Value": self._api_id}, {"Name": "Stage", "Value": "$default"}]
        if resource == "db" and self._db_cluster:
            return [{"Name": "DBClusterIdentifier", "Value": self._db_cluster}]
        if resource == "cache" and self._cache_cluster:
            return [{"Name": "CacheClusterId", "Value": self._cache_cluster}]
        return None

    def _query_for(self, signal: str) -> tuple[str, str, str, list[dict[str, str]]] | None:
        """``(namespace, metric, statistic, dimensions)`` for a signal, or None when it cannot be read here."""
        if signal in _RESOURCE_METRICS:
            namespace, metric, stat, resource = _RESOURCE_METRICS[signal]
            dims = self._dimensions(resource)
            return (namespace, metric, stat, dims) if dims else None
        kind, _, queue = signal.partition(":")
        names = self._queues.get(queue) or {}
        name = names.get("queue") if kind == "queue_depth" else names.get("dlq") if kind == "dead_letter_depth" else None
        if not name:
            return None
        return "AWS/SQS", "ApproximateNumberOfMessagesVisible", "Maximum", [{"Name": "QueueName", "Value": name}]

    def read(self, signals: list[str], *, minutes: int) -> dict[str, float | None]:
        """Read every signal over the last ``minutes`` (one datapoint each, one API call)."""
        values: dict[str, float | None] = dict.fromkeys(signals)
        queries: list[dict[str, Any]] = []
        ids: dict[str, str] = {}
        period = max(60, minutes * 60)
        for index, signal in enumerate(signals):
            query = self._query_for(signal)
            if query is None:
                continue
            namespace, metric, stat, dims = query
            query_id = f"m{index}"
            ids[query_id] = signal
            queries.append(
                {
                    "Id": query_id,
                    "MetricStat": {
                        "Metric": {"Namespace": namespace, "MetricName": metric, "Dimensions": dims},
                        "Period": period,
                        "Stat": stat,
                    },
                    "ReturnData": True,
                }
            )
        if not queries:
            return values
        end = datetime.now(UTC)
        response = self._cloudwatch().get_metric_data(
            MetricDataQueries=queries, StartTime=end - timedelta(seconds=period), EndTime=end, ScanBy="TimestampDescending"
        )
        for result in response.get("MetricDataResults", []):
            name = ids.get(result.get("Id", ""))
            points = result.get("Values") or []
            if name is not None and points:
                values[name] = float(points[0])
        return values
