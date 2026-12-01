"""Platform admin audit, Phase 3a: Operations status, scheduled jobs, delivery counts and real gateway tests.

C-17 (job runs and an approved data_cleanup re-run), C-18 (cloud metrics through the MetricsReader port), C-19 (delivery
counts by channel, provider and tenant), C-20 (a gateway test that sends). Also: every scheduled job is scheduled on both
clouds (webhook_retry and scheduled_reports had no schedule anywhere).
"""

import json
import re
import urllib.error
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.tenant_context import TenantContext, UserRole

ROOT = Path(__file__).resolve().parents[2]
SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def _ctx(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


# ---------------------------------------------------------------------------
# The job catalog and both clouds' schedules
# ---------------------------------------------------------------------------


def _block(text: str, opener: str) -> str:
    start = text.index(opener)
    depth = 0
    for index in range(text.index("{", start), len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return text[start : index + 1]
    raise AssertionError(f"unclosed block {opener}")


class TestJobCatalog:
    def test_the_runner_accepts_exactly_the_catalog(self):
        from services.scheduled.run import JOBS
        from shared.job_catalog import JOB_NAMES

        assert JOBS == JOB_NAMES
        for job in JOB_NAMES:
            assert (ROOT / "services" / "scheduled" / f"{job}.py").exists(), job

    def test_every_job_has_an_aws_lambda_and_rule(self):
        from shared.job_catalog import JOB_NAMES

        lambdas = _block((ROOT / "infrastructure/aws/modules/lambda/main.tf").read_text(), "scheduled_configs = {")
        configs = dict(
            re.findall(
                r'^\s*(\w+)\s*=\s*\{[^}\n]*handler\s*=\s*"scheduled\.\w+\.lambda_handler",\s*rule_key\s*=\s*"([\w-]+)"',
                lambdas,
                re.M,
            )
        )
        assert sorted(configs) == sorted(JOB_NAMES)
        rules = _block((ROOT / "infrastructure/aws/modules/eventbridge/main.tf").read_text(), "scheduled_rules = {")
        rule_names = set(re.findall(r'^\s*([\w-]+)\s*=\s*"(?:cron|rate)\(', rules, re.M))
        assert set(configs.values()) == rule_names

    def test_every_job_has_an_azure_schedule(self):
        from shared.job_catalog import JOB_NAMES

        jobs = _block((ROOT / "infrastructure/azure/modules/container_app/main.tf").read_text(), "scheduled_jobs = {")
        assert sorted(re.findall(r'^\s*(\w+)\s*=\s*"[^"]+"', jobs, re.M)) == sorted(JOB_NAMES)

    def test_every_job_lambda_is_deployed(self):
        workflow = (ROOT / ".github/workflows/_deploy-env.yml").read_text()
        lambdas = _block((ROOT / "infrastructure/aws/modules/lambda/main.tf").read_text(), "scheduled_configs = {")
        for name in re.findall(r'name\s*=\s*"([\w-]+)"', lambdas):
            assert re.search(rf"^\s+{re.escape(name)}$", workflow, re.M), name

    def test_only_data_cleanup_is_rerunnable_and_infra_agrees(self):
        from shared.job_catalog import JOBS

        assert [j.name for j in JOBS if j.rerunnable] == ["data_cleanup"]
        for path in ("infrastructure/aws/modules/lambda/main.tf", "infrastructure/azure/modules/container_app/main.tf"):
            assert 'rerunnable_jobs = ["data_cleanup"]' in (ROOT / path).read_text(), path

    def test_lookup(self):
        from shared.job_catalog import get_job

        assert get_job("data_cleanup").expected_every_minutes == 1440
        assert get_job("nope") is None


# ---------------------------------------------------------------------------
# Queued manual runs (shared/job_runs.py, services/scheduled/run.py)
# ---------------------------------------------------------------------------


class TestQueuedRuns:
    def test_a_manual_run_claims_its_queued_row(self):
        from shared import job_runs

        handler = job_runs.tracked_job("data_cleanup")(lambda event, context: {"deleted": 2})
        with (
            patch.object(job_runs, "_claim", return_value="run-1") as claim,
            patch.object(job_runs, "_finish") as finish,
            patch("shared.db.execute_write_with_tenant") as write,
        ):
            handler({"trigger": "manual", "run_id": "run-1"}, None)
        claim.assert_called_once_with("data_cleanup", "run-1")
        write.assert_not_called()  # no new row
        assert finish.call_args.args[:2] == ("run-1", "succeeded")

    def test_an_unknown_run_id_opens_a_manual_row(self):
        from shared import job_runs

        handler = job_runs.tracked_job("data_cleanup")(lambda event, context: None)
        with (
            patch.object(job_runs, "_claim", return_value=None),
            patch.object(job_runs, "_finish"),
            patch("shared.db.execute_write_with_tenant", return_value={"id": "new"}) as write,
        ):
            handler({"trigger": "manual", "run_id": "gone"}, None)
        assert write.call_args.args[2]["trigger"] == "manual"

    def test_a_scheduled_run_never_claims(self):
        from shared import job_runs

        handler = job_runs.tracked_job("data_cleanup")(lambda event, context: None)
        with (
            patch.object(job_runs, "_claim") as claim,
            patch.object(job_runs, "_finish"),
            patch("shared.db.execute_write_with_tenant", return_value={"id": "x"}) as write,
        ):
            handler({"source": "cron", "run_id": "ignored"}, None)
        claim.assert_not_called()
        assert write.call_args.args[2]["trigger"] == "schedule"

    def test_queue_and_fail(self):
        from shared import job_runs

        with patch("shared.db.execute_write_with_tenant", return_value={"id": "q", "status": "queued"}) as write:
            assert job_runs.queue_manual_run("data_cleanup", requested_by=PLATFORM_USER)["status"] == "queued"
            job_runs.fail_queued_run("q", "Could not start the job (ClientError)")
        insert, update = write.call_args_list
        assert "'queued', 'manual'" in insert.args[1]
        assert "status = 'queued'" in update.args[1] and update.args[2]["reason"].startswith("Could not start")

    def test_the_azure_runner_passes_the_run_id(self, monkeypatch):
        from services.scheduled import run

        handler = MagicMock()
        monkeypatch.setenv("JOB_RUN_ID", "run-9")
        with patch("importlib.import_module", return_value=MagicMock(lambda_handler=handler)):
            assert run.run_job("data_cleanup") == 0
        assert handler.call_args.args[0] == {"source": "cron", "job": "data_cleanup", "trigger": "manual", "run_id": "run-9"}


# ---------------------------------------------------------------------------
# Metrics readers and job triggers
# ---------------------------------------------------------------------------

QUEUES = json.dumps({"sms": {"queue": "logistics-sms-prod", "dlq": "logistics-sms-dlq-prod"}})


class TestCloudWatchReader:
    def test_reads_the_configured_resources_in_one_call(self, monkeypatch):
        from shared.providers.aws.cloudwatch import CloudWatchMetricsReader
        from shared.providers.base import MetricSignal, dead_letter_signal, queue_depth_signal

        monkeypatch.setenv("METRICS_API_ID", "api123")
        monkeypatch.setenv("METRICS_DB_CLUSTER_ID", "logistics-prod-aurora")
        monkeypatch.delenv("METRICS_CACHE_CLUSTER_ID", raising=False)
        monkeypatch.setenv("METRICS_QUEUES", QUEUES)
        reader = CloudWatchMetricsReader()
        client = MagicMock()
        client.get_metric_data.return_value = {"MetricDataResults": [{"Id": "m0", "Values": [120.0]}, {"Id": "m1", "Values": []}]}
        reader._client = client
        signals = [
            MetricSignal.API_REQUESTS.value,
            MetricSignal.API_5XX.value,
            MetricSignal.CACHE_MEMORY_PERCENT.value,
            queue_depth_signal("sms"),
            dead_letter_signal("sms"),
        ]
        values = reader.read(signals, minutes=15)

        queries = client.get_metric_data.call_args.kwargs["MetricDataQueries"]
        assert [q["MetricStat"]["Metric"]["MetricName"] for q in queries] == [
            "Count",
            "5xx",
            "ApproximateNumberOfMessagesVisible",
            "ApproximateNumberOfMessagesVisible",
        ]
        assert queries[0]["MetricStat"]["Metric"]["Dimensions"] == [
            {"Name": "ApiId", "Value": "api123"},
            {"Name": "Stage", "Value": "$default"},
        ]
        assert queries[3]["MetricStat"]["Metric"]["Dimensions"] == [{"Name": "QueueName", "Value": "logistics-sms-dlq-prod"}]
        assert all(q["MetricStat"]["Period"] == 900 for q in queries)
        assert values[MetricSignal.API_REQUESTS] == 120.0
        assert values[MetricSignal.API_5XX] is None  # no datapoints
        assert values[MetricSignal.CACHE_MEMORY_PERCENT] is None  # no cache configured: not asked for
        assert reader.queues() == ["sms"]

    def test_nothing_configured_means_no_reader(self, monkeypatch):
        from shared import providers

        for key in ("METRICS_API_ID", "METRICS_DB_CLUSTER_ID", "METRICS_CACHE_CLUSTER_ID", "METRICS_QUEUES"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr(providers, "CLOUD_PROVIDER", "aws")
        assert providers.get_metrics_reader() is None
        monkeypatch.setenv("METRICS_API_ID", "api123")
        assert providers.get_metrics_reader() is not None


class TestAzureMonitorReader:
    def test_maps_signals_and_reads_one_datapoint(self, monkeypatch):
        from shared.providers.azure.monitor import AzureMonitorMetricsReader
        from shared.providers.base import MetricSignal, dead_letter_signal

        monkeypatch.setenv("METRICS_AZURE_API_RESOURCE_ID", "/subs/x/containerApps/api")
        monkeypatch.setenv("METRICS_AZURE_SERVICEBUS_RESOURCE_ID", "/subs/x/namespaces/sb")
        monkeypatch.setenv("METRICS_QUEUES", json.dumps({"sms": {"queue": "sms"}}))
        reader = AzureMonitorMetricsReader()
        assert reader._query_for(MetricSignal.API_5XX) == (
            "/subs/x/containerApps/api",
            "Requests",
            "Total",
            "statusCodeCategory eq '5xx'",
        )
        assert reader._query_for(dead_letter_signal("sms")) == (
            "/subs/x/namespaces/sb",
            "DeadletteredMessages",
            "Maximum",
            "EntityName eq 'sms'",
        )
        assert reader._query_for(MetricSignal.API_LATENCY_P95_MS) is None  # Container Apps publish no percentile
        assert reader._query_for(MetricSignal.DB_CPU_PERCENT) is None  # no database configured

        body = {"value": [{"timeseries": [{"data": [{"total": 7.0}]}]}]}
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(body).encode()
        with patch.object(reader, "_token", return_value="t"), patch("urllib.request.urlopen", return_value=response) as urlopen:
            values = reader.read([MetricSignal.API_5XX.value, MetricSignal.DB_CPU_PERCENT.value], minutes=15)
        url = urlopen.call_args.args[0].full_url
        assert "metricnames=Requests" in url and "interval=FULL" in url and "statusCodeCategory" in url
        assert values == {MetricSignal.API_5XX.value: 7.0, MetricSignal.DB_CPU_PERCENT.value: None}

    def test_a_failed_read_is_none_not_an_error(self, monkeypatch):
        from shared.providers.azure.monitor import AzureMonitorMetricsReader

        monkeypatch.setenv("METRICS_AZURE_API_RESOURCE_ID", "/subs/x/containerApps/api")
        reader = AzureMonitorMetricsReader()
        with (
            patch.object(reader, "_token", return_value="t"),
            patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")),
        ):
            assert reader.read(["api_requests"], minutes=15) == {"api_requests": None}


class TestJobTriggers:
    def test_lambda_trigger_invokes_asynchronously(self, monkeypatch):
        from shared.providers.aws.lambda_jobs import LambdaJobTrigger

        monkeypatch.setenv("SCHEDULED_JOB_FUNCTIONS", json.dumps({"data_cleanup": "logistics-data-cleanup-prod"}))
        trigger = LambdaJobTrigger()
        trigger._client = MagicMock()
        trigger.start("data_cleanup", "run-1")
        kwargs = trigger._client.invoke.call_args.kwargs
        assert kwargs["FunctionName"] == "logistics-data-cleanup-prod"
        assert kwargs["InvocationType"] == "Event"
        assert json.loads(kwargs["Payload"]) == {"trigger": "manual", "run_id": "run-1", "job": "data_cleanup"}
        with pytest.raises(LookupError):
            trigger.start("storage_fee", "run-2")

    def test_container_job_trigger_adds_the_run_id(self, monkeypatch):
        from shared.providers.azure.container_jobs import ContainerAppJobTrigger

        monkeypatch.setenv("SCHEDULED_JOB_RESOURCE_IDS", json.dumps({"data_cleanup": "/subs/x/jobs/job-data-cleanup"}))
        trigger = ContainerAppJobTrigger()
        template = {"containers": [{"name": "job", "image": "img", "env": [{"name": "ENVIRONMENT", "value": "prod"}]}]}
        calls = []

        def call(method, path, body=None):
            calls.append((method, path, body))
            return {"properties": {"template": template}} if method == "GET" else {}

        with patch.object(trigger, "_call", side_effect=call):
            trigger.start("data_cleanup", "run-1")
        assert calls[0][:2] == ("GET", "/subs/x/jobs/job-data-cleanup")
        method, path, body = calls[1]
        assert (method, path) == ("POST", "/subs/x/jobs/job-data-cleanup/start")
        assert body["containers"][0]["env"] == [
            {"name": "ENVIRONMENT", "value": "prod"},
            {"name": "JOB_RUN_ID", "value": "run-1"},
        ]

    def test_inline_trigger_for_local_dev(self, monkeypatch):
        from shared import providers
        from shared.providers.inline_jobs import InlineJobTrigger

        monkeypatch.setenv("JOB_TRIGGER", "inline")
        assert isinstance(providers.get_job_trigger(), InlineJobTrigger)
        monkeypatch.delenv("JOB_TRIGGER")
        monkeypatch.delenv("SCHEDULED_JOB_FUNCTIONS", raising=False)
        monkeypatch.setattr(providers, "CLOUD_PROVIDER", "aws")
        assert providers.get_job_trigger() is None
        with pytest.raises(LookupError):
            InlineJobTrigger().start("nope", "r")


# ---------------------------------------------------------------------------
# Delivery counts (services/scheduled/delivery_metrics.py)
# ---------------------------------------------------------------------------


class TestRedaction:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Meta 131026: Message undeliverable", "Meta 131026: Message undeliverable"),
            ("Recipient +234 816 976 0253 is not on WhatsApp", "Recipient [number] is not on WhatsApp"),
            ("Address ada.obi@acme.test rejected", "Address [email] rejected"),
            ("a\n  b", "a b"),
        ],
    )
    def test_contacts_are_removed(self, raw, expected):
        from shared.redaction import redact_contacts

        assert redact_contacts(raw) == expected

    def test_length_is_capped(self):
        from shared.redaction import redact_contacts

        assert len(redact_contacts("x" * 500)) == 160


class TestDeliveryCounts:
    def test_reasons_are_redacted_and_merged(self):
        from services.scheduled import delivery_metrics

        rows = [
            {
                "channel": "whatsapp",
                "provider": "",
                "status": "failed",
                "reason": "Meta 131026: +2348169760253 undeliverable",
                "count": 2,
            },
            {
                "channel": "whatsapp",
                "provider": "",
                "status": "failed",
                "reason": "Meta 131026: +2348000000001 undeliverable",
                "count": 3,
            },
            {"channel": "sms", "provider": "africastalking", "status": "sent", "reason": "ignored for sent rows", "count": 9},
        ]
        with patch.object(delivery_metrics, "execute_with_tenant", return_value=rows) as read:
            counts = delivery_metrics.compute_day(TENANT_ID, date(2026, 11, 28))
        assert read.call_args.args[0] == TENANT_ID  # read in the tenant's own scope
        assert counts == [
            {"channel": "sms", "provider": "africastalking", "status": "sent", "reason": "", "count": 9},
            {
                "channel": "whatsapp",
                "provider": "",
                "status": "failed",
                "reason": "Meta 131026: [number] undeliverable",
                "count": 5,
            },
        ]

    def test_store_replaces_the_tenant_day(self):
        from services.scheduled import delivery_metrics

        with patch.object(delivery_metrics, "execute_write_with_tenant_many") as write:
            delivery_metrics.store_day(TENANT_ID, date(2026, 11, 28), [{"channel": "sms", "count": 1}], NOW)
            delivery_metrics.store_day(TENANT_ID, date(2026, 11, 29), [], NOW)
        upsert, prune, prune_only = write.call_args_list
        assert upsert.args[0] == "PLATFORM" and "jsonb_to_recordset" in upsert.args[1]
        assert json.loads(upsert.args[2]["rows"]) == [{"channel": "sms", "count": 1}]
        assert "computed_at < %(stamp)s" in prune.args[1] and prune.args[2]["stamp"] == NOW
        assert "DELETE" in prune_only.args[1]  # a day with no messages left clears its old rows

    def test_one_tenant_failing_does_not_stop_the_rest(self):
        from services.scheduled import delivery_metrics

        with (
            patch.object(delivery_metrics, "tracked_tenants", return_value=["a", "b"]),
            patch.object(delivery_metrics, "compute_day", side_effect=[RuntimeError("x"), [], [], []]),
            patch.object(delivery_metrics, "store_day"),
        ):
            assert delivery_metrics.refresh_recent(NOW) == {"delivery_days": 3, "delivery_errors": 1}


# ---------------------------------------------------------------------------
# Operations: status
# ---------------------------------------------------------------------------


class FakeReader:
    def __init__(self, values, queues=("sms",)):
        self.values = values
        self._queues = list(queues)

    def queues(self):
        return self._queues

    def read(self, signals, *, minutes):
        assert minutes == 15
        return {s: self.values.get(s) for s in signals}


def _jobs(*states):
    return {"jobs": [{"label": f"Job {n}", "state": s} for n, s in enumerate(states)]}


class TestStatus:
    def _status(self, reader, jobs=None, ping=1.2):
        from services.tenant_management import operations

        with (
            patch.object(operations, "get_metrics_reader", return_value=reader),
            patch.object(operations, "list_jobs", return_value=jobs or _jobs("ok")),
            patch.object(operations, "execute_with_tenant", return_value=[{"ok": 1}]),
            patch.object(operations._cache_probe, "ping", return_value=ping),
            patch.object(operations, "provider_status", return_value=[]),
        ):
            return operations.system_status()

    @staticmethod
    def _find(status, key):
        return next(c for g in status["groups"] for c in g["checks"] if c["key"] == key)

    def test_thresholds(self):
        from services.tenant_management.operations import API_ERROR_RATE

        assert [API_ERROR_RATE.grade(v) for v in (None, 0.5, 1.0, 5.0)] == ["unknown", "ok", "warning", "critical"]

    def test_cloud_numbers_are_graded_and_the_worst_wins(self):
        status = self._status(
            FakeReader(
                {
                    "api_requests": 1000.0,
                    "api_5xx": 20.0,
                    "api_latency_p95_ms": 300.0,
                    "db_connections": 10.0,
                    "queue_depth:sms": 0.0,
                    "dead_letter_depth:sms": 12.0,
                }
            )
        )
        assert status["cloud"]["configured"] is True and status["cloud"]["available"] is True
        error_rate = self._find(status, "api_error_rate")
        assert (error_rate["value"], error_rate["status"]) == (2.0, "warning")
        assert self._find(status, "dead_letter_sms")["status"] == "critical"
        assert self._find(status, "cache_memory")["status"] == "unknown"
        assert status["overall"] == "critical"

    def test_no_reader_still_reports_shipx_checks(self):
        status = self._status(None, jobs=_jobs("ok", "late"))
        assert status["cloud"]["configured"] is False
        assert [g["key"] for g in status["groups"]] == ["shipx"]
        jobs = self._find(status, "jobs")
        assert jobs["status"] == "warning" and jobs["detail"] == "Job 1 (late)"
        assert status["overall"] == "warning"

    def test_a_failed_cloud_read_is_unavailable(self):
        reader = FakeReader({})
        reader.read = MagicMock(side_effect=RuntimeError("throttled"))
        status = self._status(reader)
        assert status["cloud"]["configured"] is True and status["cloud"]["available"] is False

    def test_cache_down_and_failed_job(self):
        status = self._status(None, jobs=_jobs("failed"), ping=None)
        assert self._find(status, "cache_ping")["status"] == "warning"
        assert self._find(status, "jobs")["status"] == "critical"
        assert status["overall"] == "critical"


# ---------------------------------------------------------------------------
# Operations: jobs
# ---------------------------------------------------------------------------


def _run(status="succeeded", started=NOW - timedelta(minutes=30), **extra):
    return {
        "id": "r1",
        "status": status,
        "trigger": "schedule",
        "started_at": started,
        "finished_at": started + timedelta(seconds=12) if status != "running" else None,
        "items_processed": 4,
        "failures": 1 if status == "failed" else 0,
        "error_summary": "RuntimeError" if status == "failed" else None,
        **extra,
    }


class TestJobs:
    def _list(self, last, open_runs=(), trigger=True, pending=None):
        from services.tenant_management import operations

        def read(_tenant, sql, params=None):
            if "DISTINCT ON (job) job, id" in sql:
                return last
            if "AVG(EXTRACT" in sql:
                return [{"job": "data_cleanup", "runs": 3, "failed": 1, "avg_seconds": 41.25}]
            if "MAX(started_at)" in sql:
                return [{"job": "data_cleanup", "at": NOW - timedelta(days=1)}]
            return list(open_runs)

        with (
            patch.object(operations, "execute_with_tenant", side_effect=read),
            patch.object(operations, "get_job_trigger", return_value=MagicMock() if trigger else None),
            patch.object(operations.prepo, "find_open_approval", return_value=pending),
            patch.object(operations, "datetime", wraps=datetime) as clock,
        ):
            clock.now.return_value = NOW
            return {j["name"]: j for j in operations.list_jobs()["jobs"]}

    def test_states(self):
        jobs = self._list(
            [
                {**_run(), "job": "data_cleanup"},
                {**_run("failed"), "job": "sla_check"},
                {**_run(started=NOW - timedelta(hours=3)), "job": "usage_aggregation"},  # hourly, 3h ago
                {**_run("running"), "job": "webhook_retry"},
            ]
        )
        assert jobs["data_cleanup"]["state"] == "ok"
        assert jobs["sla_check"]["state"] == "failed"
        assert jobs["usage_aggregation"]["state"] == "late"
        assert jobs["webhook_retry"]["state"] == "running"
        assert jobs["storage_fee"]["state"] == "never_run"
        cleanup = jobs["data_cleanup"]
        assert cleanup["last_run"]["duration_seconds"] == 12.0
        assert (cleanup["runs_7d"], cleanup["failed_7d"], cleanup["avg_duration_seconds"]) == (3, 1, 41.2)
        assert cleanup["rerunnable"] is True and jobs["sla_check"]["rerunnable"] is False

    def test_no_trigger_means_no_rerun_and_open_work_is_shown(self):
        jobs = self._list(
            [],
            open_runs=[{"job": "data_cleanup", "id": "q1", "status": "queued", "started_at": NOW, "requested_by_name": "Ada"}],
            trigger=False,
            pending={"id": "ap1"},
        )
        assert jobs["data_cleanup"]["rerunnable"] is False
        assert jobs["data_cleanup"]["open_run"]["requested_by_name"] == "Ada"
        assert jobs["data_cleanup"]["pending_approval_id"] == "ap1"

    def test_runs_page_and_unknown_job(self):
        from services.tenant_management import operations

        rows = [
            _run(started=NOW - timedelta(hours=n)) | {"result": None, "request_id": "r", "requested_by_name": None}
            for n in range(3)
        ]
        with patch.object(operations, "execute_with_tenant", return_value=rows) as read:
            page = operations.list_job_runs("data_cleanup", limit=2)
        assert read.call_args.args[2]["limit"] == 3
        assert len(page["runs"]) == 2 and page["next_before"] == rows[1]["started_at"]
        with pytest.raises(ResourceNotFoundError):
            operations.list_job_runs("nope")


class TestRerun:
    def test_only_rerunnable_jobs(self):
        from services.tenant_management import operations

        with pytest.raises(BusinessRuleViolationError) as err:
            operations.request_job_rerun(_ctx(), "storage_fee", reason="x", confirm=None)
        assert err.value.rule_id == "JOB_NOT_RERUNNABLE"
        with pytest.raises(ResourceNotFoundError):
            operations.request_job_rerun(_ctx(), "nope", reason="x", confirm=None)

    def test_refused_without_a_trigger_or_while_running(self):
        from services.tenant_management import operations

        with patch.object(operations, "get_job_trigger", return_value=None), pytest.raises(BusinessRuleViolationError) as err:
            operations.request_job_rerun(_ctx(), "data_cleanup", reason="x", confirm=None)
        assert err.value.rule_id == "JOB_TRIGGER_UNAVAILABLE"
        with (
            patch.object(operations, "get_job_trigger", return_value=MagicMock()),
            patch.object(operations, "execute_with_tenant", return_value=[{"id": "busy"}]),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            operations.request_job_rerun(_ctx(), "data_cleanup", reason="x", confirm=None)
        assert err.value.rule_id == "JOB_ALREADY_RUNNING"

    def test_goes_through_two_person_approval(self):
        from services.tenant_management import approvals, operations

        with (
            patch.object(operations, "get_job_trigger", return_value=MagicMock()),
            patch.object(operations, "execute_with_tenant", return_value=[]),
            patch.object(operations.approvals, "request_protected_action", return_value={"outcome": "pending_approval"}) as req,
        ):
            assert operations.request_job_rerun(_ctx(), "data_cleanup", reason="Failed at 02:00", confirm=None)["outcome"] == (
                "pending_approval"
            )
        protected = req.call_args.args[1]
        assert protected.action == approvals.ApprovalAction.DATA_CLEANUP_RERUN
        assert protected.confirm_text == "data_cleanup"
        assert protected.payload == {"job": "data_cleanup", "reason": "Failed at 02:00", "requested_by": PLATFORM_USER}
        assert approvals.ApprovalAction.DATA_CLEANUP_RERUN in approvals._EXECUTORS

    def test_the_executor_queues_then_starts(self):
        from services.tenant_management import approvals, operations

        trigger = MagicMock()
        with (
            patch.object(operations, "get_job_trigger", return_value=trigger),
            patch.object(operations, "execute_with_tenant", return_value=[]),
            patch.object(operations, "queue_manual_run", return_value={"id": "q1"}) as queue,
            patch.object(operations, "insert_platform_audit") as audit,
        ):
            result = approvals._EXECUTORS[approvals.ApprovalAction.DATA_CLEANUP_RERUN](
                {"job": "data_cleanup", "reason": "x", "requested_by": PLATFORM_USER}, None, SUBJECT, "1.1.1.1"
            )
        assert result == {"job": "data_cleanup", "run_id": "q1", "status": "queued"}
        queue.assert_called_once_with("data_cleanup", requested_by=PLATFORM_USER)
        trigger.start.assert_called_once_with("data_cleanup", "q1")
        assert audit.call_args.kwargs["action"] == "JOB_RUN_STARTED"

    def test_a_trigger_failure_closes_the_queued_run(self):
        from services.tenant_management import operations

        trigger = MagicMock()
        trigger.start.side_effect = RuntimeError("AccessDenied")
        with (
            patch.object(operations, "get_job_trigger", return_value=trigger),
            patch.object(operations, "execute_with_tenant", return_value=[]),
            patch.object(operations, "queue_manual_run", return_value={"id": "q1"}),
            patch.object(operations, "fail_queued_run") as fail,
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            operations.start_job_run("data_cleanup", requested_by=None, actor_id=SUBJECT)
        assert err.value.rule_id == "JOB_START_FAILED"
        fail.assert_called_once_with("q1", "Could not start the job (RuntimeError)")


# ---------------------------------------------------------------------------
# Operations: delivery
# ---------------------------------------------------------------------------


class TestDelivery:
    def _summary(self, days=7, costs=None):
        from services.tenant_management import operations

        data = {
            "channels": [
                {"channel": "sms", "status": "sent", "count": 80},
                {"channel": "sms", "status": "delivered", "count": 10},
                {"channel": "sms", "status": "failed", "count": 10},
                {"channel": "email", "status": "suppressed", "count": 4},
            ],
            "providers": [
                {"channel": "sms", "provider": "africastalking", "status": "sent", "count": 90},
                {"channel": "sms", "provider": "", "status": "failed", "count": 10},
            ],
            "tenants": [
                {
                    "tenant_id": TENANT_ID,
                    "company_name": "Acme",
                    "slug": "acme",
                    "sent": 90,
                    "failed": 10,
                    "suppressed": None,
                    "total": 100,
                }
            ],
            "reasons": [{"channel": "sms", "reason": "SMS not sent", "count": 10}],
            "daily": [{"metric_date": NOW.date(), "channel": "sms", "sent": 5, "failed": 1}],
            "freshness": [{"at": NOW}],
        }

        def read(_tenant, sql, params):
            key = next(k for k, v in operations._DELIVERY_SQL.items() if v == sql)
            return data[key]

        with (
            patch.object(operations, "execute_with_tenant", side_effect=read),
            patch.object(
                operations.repo, "get_platform_settings", return_value={"notification_unit_costs": costs} if costs else {}
            ),
            patch.object(operations, "datetime", wraps=datetime) as clock,
        ):
            clock.now.return_value = NOW
            return operations.delivery_summary(days)

    def test_counts_rates_and_series(self):
        summary = self._summary()
        sms = next(c for c in summary["channels"] if c["channel"] == "sms")
        assert (sms["sent"], sms["failed"], sms["failure_rate"]) == (90, 10, 10.0)
        assert sms["estimated_cost_usd"] is None
        assert summary["providers"][0]["provider"] is None  # failed before reaching a provider
        assert summary["tenants"][0]["failure_rate"] == 10.0 and summary["tenants"][0]["suppressed"] == 0
        assert len(summary["daily"]) == 7 and summary["daily"][-1] == {"date": "2026-11-29", "sent": 5, "failed": 1}
        assert summary["since"] == "2026-11-23"

    def test_cost_estimate_from_the_setting(self):
        summary = self._summary(costs={"sms": 0.025, "whatsapp": None, "email": None})
        sms = next(c for c in summary["channels"] if c["channel"] == "sms")
        assert sms["estimated_cost_usd"] == 2.25

    def test_only_known_windows(self):
        with pytest.raises(ValidationError):
            self._summary(days=3)


class TestUnitCostSetting:
    def test_valid_and_invalid(self):
        from services.tenant_management.platform import _validate_unit_costs

        assert _validate_unit_costs({"sms": 0.02, "email": 0}) == {"sms": 0.02, "whatsapp": None, "email": 0.0}
        for bad in ({"fax": 1}, {"sms": -1}, {"sms": True}, {"sms": "0.1"}, [1]):
            with pytest.raises(ValidationError):
                _validate_unit_costs(bad)


# ---------------------------------------------------------------------------
# Gateway tests (services/tenant_management/gateway_test.py)
# ---------------------------------------------------------------------------


@pytest.fixture
def gateway(monkeypatch):
    from services.tenant_management import gateway_test

    monkeypatch.setenv("AFRICASTALKING_API_KEY", "k")
    monkeypatch.setenv("META_WHATSAPP_PHONE_ID", "p")
    monkeypatch.setenv("META_WHATSAPP_ACCESS_TOKEN", "t")
    monkeypatch.setenv("SES_FROM_ADDRESS", "ops@shipx.test")
    monkeypatch.setenv("CLOUD_PROVIDER", "aws")
    mocks = {"allowed": MagicMock(return_value=True), "audit": MagicMock(), "hit": MagicMock()}
    with (
        patch.object(gateway_test, "is_recipient_allowed", mocks["allowed"]),
        patch.object(gateway_test, "insert_platform_audit", mocks["audit"]),
        patch.object(gateway_test.rate_limit, "hit", mocks["hit"]),
    ):
        yield gateway_test, mocks


class TestGatewayTest:
    def test_sms_sends_through_the_real_function(self, gateway):
        module, mocks = gateway
        with patch("services.notification.service.send_sms", return_value=True) as send:
            result = module.send_test(_ctx(), "sms", "0816 976 0253", ip_address="1.1.1.1")
        assert send.call_args.args[0] == "+2348169760253"
        assert result["success"] is True and result["provider"] == "Africa's Talking"
        assert result["destination"] == "+23481****253"
        details = mocks["audit"].call_args.kwargs["details"]
        assert details["destination"] == "+23481****253" and "8169760253" not in json.dumps(details)
        mocks["hit"].assert_called_once()

    def test_whatsapp_returns_the_message_id_and_uses_the_default_template(self, gateway):
        module, _ = gateway
        with patch("services.notification.service.send_whatsapp", return_value="wamid.1") as send:
            result = module.send_test(_ctx(), "whatsapp", "+2348169760253")
        assert send.call_args.args[1:] == ("hello_world", [], "PLATFORM", "en_US")
        assert result["message_id"] == "wamid.1"

    def test_a_wrong_key_fails_with_the_providers_reason_redacted(self, gateway):
        from services.notification.service import WhatsAppSendError

        module, _ = gateway
        with patch(
            "services.notification.service.send_whatsapp",
            side_effect=WhatsAppSendError("Meta 190: Invalid OAuth access token for +2348169760253"),
        ):
            result = module.send_test(_ctx(), "whatsapp", "+2348169760253")
        assert result["success"] is False
        assert result["error"] == "Meta 190: Invalid OAuth access token for [number]"

    def test_an_http_401_names_the_key(self, gateway):
        module, _ = gateway
        error = urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)
        with patch("services.notification.service.send_sms", side_effect=error):
            result = module.send_test(_ctx(), "sms", "+2348169760253")
        assert result["error"] == "Africa's Talking refused the request: HTTP 401 (check the API key and username)"

    def test_an_ses_rejection_names_its_code(self, gateway):
        module, _ = gateway
        error = RuntimeError("x")
        error.response = {"Error": {"Code": "MessageRejected"}}
        with patch("services.notification.service.send_email", side_effect=error):
            result = module.send_test(_ctx(), "email", "ops@shipx.test")
        assert result["error"] == "Amazon SES refused the message: MessageRejected"
        assert result["destination"] == "op***@shipx.test"

    def test_the_allowlist_still_applies(self, gateway):
        module, mocks = gateway
        mocks["allowed"].return_value = False
        with patch("services.notification.service.send_sms") as send:
            result = module.send_test(_ctx(), "sms", "+2348000000001")
        send.assert_not_called()
        assert result["success"] is False and "allowlist" in result["error"]

    def test_an_unconfigured_provider_sends_nothing(self, gateway, monkeypatch):
        module, _ = gateway
        monkeypatch.delenv("AFRICASTALKING_API_KEY")
        with patch("services.notification.service.send_sms") as send:
            result = module.send_test(_ctx(), "sms", "+2348169760253")
        send.assert_not_called()
        assert result["error"] == "Africa's Talking is not configured in this deployment. Nothing was sent."

    @pytest.mark.parametrize(("kind", "destination"), [("sms", "hello"), ("sms", "123"), ("email", "not-an-email")])
    def test_bad_destinations(self, gateway, kind, destination):
        module, mocks = gateway
        with pytest.raises(ValidationError):
            module.send_test(_ctx(), kind, destination)
        mocks["hit"].assert_not_called()  # a typo does not use up the hour's tests

    def test_unknown_gateway(self, gateway):
        module, _ = gateway
        with pytest.raises(ResourceNotFoundError):
            module.send_test(_ctx(), "fax", "+2348169760253")

    def test_provider_status_flags_the_sandbox_in_production(self, gateway, monkeypatch):
        module, _ = gateway
        monkeypatch.setenv("ENVIRONMENT", "prod")
        monkeypatch.delenv("AFRICASTALKING_USERNAME", raising=False)
        status = {p["channel"]: p for p in module.provider_status()}
        assert status["sms"]["warning"] and status["sms"]["configured"] is True
        assert status["email"]["provider"] == "Amazon SES"
        assert set(status["sms"]) == {"channel", "provider", "configured", "warning"}  # never a credential value


# ---------------------------------------------------------------------------
# Routes and permissions
# ---------------------------------------------------------------------------


def _event(method: str, path: str, body: dict | None = None, query: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": query or {},
        "pathParameters": {},
    }


def _call(event: dict, role: str = "owner") -> dict:
    from services.tenant_management import handler

    with patch("services.tenant_management.handler.get_tenant_context", return_value=_ctx(role=role)):
        return handler.lambda_handler(event, None)


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "/v1/platform/ops/status", "read"),
            ("GET", "/v1/platform/ops/jobs", "read"),
            ("GET", "/v1/platform/ops/jobs/data_cleanup/runs", "read"),
            ("GET", "/v1/platform/ops/notifications", "read"),
            ("GET", "/v1/platform/ops/providers", "read"),
            ("POST", "/v1/platform/ops/jobs/data_cleanup/run", "settings"),
            ("POST", "/v1/platform/settings/sms-gateway/test", "settings"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_finance_can_read_operations(self):
        with patch("services.tenant_management.handler.operations.list_jobs", return_value={"jobs": []}):
            assert _call(_event("GET", "/v1/platform/ops/jobs"), role="finance")["statusCode"] == 200

    def test_delivery_window_is_validated(self):
        with patch("services.tenant_management.handler.operations.delivery_summary", return_value={}) as summary:
            assert _call(_event("GET", "/v1/platform/ops/notifications", query={"days": "30"}))["statusCode"] == 200
            assert _call(_event("GET", "/v1/platform/ops/notifications", query={"days": "x"}))["statusCode"] == 422
        summary.assert_called_once_with(30)

    def test_runs_query(self):
        with patch("services.tenant_management.handler.operations.list_job_runs", return_value={}) as runs:
            resp = _call(_event("GET", "/v1/platform/ops/jobs/data_cleanup/runs", query={"limit": "10"}))
        assert resp["statusCode"] == 200
        assert runs.call_args.kwargs == {"limit": 10, "before": None}

    def test_rerun_needs_a_reason_then_step_up(self):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.operations.request_job_rerun", return_value={"outcome": "pending_approval"}
            ) as rerun,
        ):
            assert _call(_event("POST", "/v1/platform/ops/jobs/data_cleanup/run", {}))["statusCode"] == 422
            step_up.assert_not_called()
            resp = _call(_event("POST", "/v1/platform/ops/jobs/data_cleanup/run", {"reason": "Failed at 02:00"}))
        assert resp["statusCode"] == 202
        step_up.assert_called_once()
        assert rerun.call_args.args[1] == "data_cleanup" and rerun.call_args.kwargs["reason"] == "Failed at 02:00"

    def test_support_cannot_rerun(self):
        with patch("services.tenant_management.handler.operations.request_job_rerun") as rerun:
            resp = _call(_event("POST", "/v1/platform/ops/jobs/data_cleanup/run", {"reason": "x"}), role="support")
        assert resp["statusCode"] == 403
        rerun.assert_not_called()

    def test_gateway_test_needs_a_destination(self):
        with patch("services.tenant_management.handler.gateway_test.send_test", return_value={"success": True}) as send:
            assert _call(_event("POST", "/v1/platform/settings/sms-gateway/test", {}))["statusCode"] == 422
            resp = _call(_event("POST", "/v1/platform/settings/sms-gateway/test", {"destination": "+2348169760253"}))
        assert resp["statusCode"] == 200
        assert send.call_args.args[1:] == ("sms", "+2348169760253")

    def test_unknown_ops_route(self):
        assert _call(_event("GET", "/v1/platform/ops/nope"))["statusCode"] == 404
