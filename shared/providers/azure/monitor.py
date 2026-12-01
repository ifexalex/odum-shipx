"""Azure Monitor metrics reader: the Azure adapter of the ``MetricsReader`` port (platform audit Phase 3a, C-18).

Reads this deployment's own Container App, PostgreSQL server, Redis cache and Service Bus metrics through the Azure
Monitor REST API (``Microsoft.Insights/metrics``), signed in as the app's managed identity, which Terraform gives the
``Monitoring Reader`` role on the resource group. Uses ``azure-identity`` (already an Azure dependency) and the
standard library, so no metrics SDK is added. Configuration, all optional:

    METRICS_AZURE_API_RESOURCE_ID        the API Container App
    METRICS_AZURE_DB_RESOURCE_ID         the PostgreSQL flexible server
    METRICS_AZURE_CACHE_RESOURCE_ID      the Azure Cache for Redis
    METRICS_AZURE_SERVICEBUS_RESOURCE_ID the Service Bus namespace
    METRICS_QUEUES                       JSON: {"sms": {"queue": "<entity name>"}, ...}

Container Apps publish no latency percentile, so ``api_latency_p95_ms`` reads None here. A Service Bus queue's dead
letters are a sub-queue of the same entity (``DeadletteredMessages``). The metric names follow Azure's published
lists; they have not been read against a live ShipX deployment yet.
"""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.providers.base import MetricSignal, parse_metric_queues

logger = logging.getLogger(__name__)

_API_VERSION = "2023-10-01"
_SCOPE = "https://management.azure.com/.default"

# signal → (resource, metric name, aggregation, filter)
_METRICS: dict[str, tuple[str, str, str, str | None]] = {
    MetricSignal.API_REQUESTS: ("api", "Requests", "Total", None),
    MetricSignal.API_5XX: ("api", "Requests", "Total", "statusCodeCategory eq '5xx'"),
    MetricSignal.DB_CONNECTIONS: ("db", "active_connections", "Maximum", None),
    MetricSignal.DB_CPU_PERCENT: ("db", "cpu_percent", "Average", None),
    MetricSignal.CACHE_MEMORY_PERCENT: ("cache", "usedmemorypercentage", "Maximum", None),
    MetricSignal.CACHE_EVICTIONS: ("cache", "evictedkeys", "Total", None),
}

_ENV = {
    "api": "METRICS_AZURE_API_RESOURCE_ID",
    "db": "METRICS_AZURE_DB_RESOURCE_ID",
    "cache": "METRICS_AZURE_CACHE_RESOURCE_ID",
    "servicebus": "METRICS_AZURE_SERVICEBUS_RESOURCE_ID",
}


class AzureMonitorMetricsReader:
    """MetricsReader backed by the Azure Monitor metrics REST API."""

    def __init__(self) -> None:
        self._resources = {key: os.environ.get(env, "").strip() for key, env in _ENV.items()}
        self._queues = parse_metric_queues(os.environ.get("METRICS_QUEUES", ""))
        self._credential: Any = None

    @staticmethod
    def configured() -> bool:
        """True when Terraform set at least one resource for this adapter to read."""
        return any(os.environ.get(env, "").strip() for env in _ENV.values())

    def queues(self) -> list[str]:
        """The queue keys from ``METRICS_QUEUES``."""
        return sorted(self._queues)

    def _token(self) -> str:
        if self._credential is None:
            from azure.identity import DefaultAzureCredential

            self._credential = DefaultAzureCredential()
        return str(self._credential.get_token(_SCOPE).token)

    def _query_for(self, signal: str) -> tuple[str, str, str, str | None] | None:
        if signal in _METRICS:
            resource, metric, aggregation, metric_filter = _METRICS[signal]
            resource_id = self._resources.get(resource)
            return (resource_id, metric, aggregation, metric_filter) if resource_id else None
        kind, _, queue = signal.partition(":")
        entity = (self._queues.get(queue) or {}).get("queue")
        namespace = self._resources.get("servicebus")
        if not entity or not namespace or kind not in ("queue_depth", "dead_letter_depth"):
            return None
        metric = "ActiveMessages" if kind == "queue_depth" else "DeadletteredMessages"
        return namespace, metric, "Maximum", f"EntityName eq '{_quote(entity)}'"

    def _fetch(self, resource_id: str, metric: str, aggregation: str, metric_filter: str | None, minutes: int) -> float | None:
        end = datetime.now(UTC)
        start = end - timedelta(minutes=minutes)
        params = {
            "api-version": _API_VERSION,
            "metricnames": metric,
            "aggregation": aggregation,
            "timespan": f"{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}",
            "interval": "FULL",  # one datapoint for the whole window
        }
        if metric_filter:
            params["$filter"] = metric_filter
        url = f"https://management.azure.com{resource_id}/providers/Microsoft.Insights/metrics?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token()}"})  # noqa: S310 - fixed https host
        with urllib.request.urlopen(request, timeout=8) as response:  # noqa: S310 - fixed https host
            body = json.loads(response.read())
        for series in (body.get("value") or [{}])[0].get("timeseries") or []:
            for point in series.get("data") or []:
                value = point.get(aggregation.lower())
                if value is not None:
                    return float(value)
        return None

    def read(self, signals: list[str], *, minutes: int) -> dict[str, float | None]:
        """Read every signal over the last ``minutes`` (one request per signal; a failed one reads None)."""
        values: dict[str, float | None] = dict.fromkeys(signals)
        for signal in signals:
            query = self._query_for(signal)
            if query is None:
                continue
            try:
                values[signal] = self._fetch(*query, minutes)
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
                logger.warning("Azure Monitor read failed for %s: %s", signal, type(exc).__name__)
        return values


def _quote(value: str) -> str:
    return value.replace("'", "''")
