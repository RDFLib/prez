"""OpenTelemetry support.

OpenTelemetry's global providers can be set only once per process, so tests that
configure them run in a subprocess. The rest exercise helpers that take an explicit
provider or none at all.
"""

import json
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from prez.config import Settings
from prez.services import telemetry
from prez.services.prez_logging import _ConsoleFormatter, _JsonFormatter

REPO_ROOT = Path(__file__).parent.parent

try:
    from opentelemetry.sdk.trace import TracerProvider
except ImportError:  # Prez installed without the "otel" extra
    TracerProvider = None

# Only these tests need the SDK; the rest check that Prez works without it.
requires_sdk = pytest.mark.skipif(
    TracerProvider is None, reason='requires the "otel" extra'
)

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
INCOMING_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


@pytest.fixture
def fresh_state(monkeypatch):
    monkeypatch.setattr(telemetry, "_state", telemetry._TelemetryState())
    for name in list(os.environ):
        if name.startswith("OTEL_"):
            monkeypatch.delenv(name)


def run_isolated(script: str, env: dict[str, str] | None = None) -> dict:
    """Run ``script`` in a fresh interpreter; it prints one ``RESULT {json}`` line."""
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    clean_env.update(env or {})
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 1, result.stdout
    return json.loads(lines[0].removeprefix("RESULT "))


# Installs an SDK tracer provider with an in-memory exporter, the way a vendor distro
# would, before Prez is imported.
DISTRO_PRELUDE = """
import json, logging
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

exporter = InMemorySpanExporter()
distro_provider = TracerProvider()
distro_provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(distro_provider)
"""


def test_telemetry_is_off_by_default(fresh_state):
    assert Settings(_env_file=None).otel_enabled is False
    assert telemetry.setup_telemetry(Settings(_env_file=None)) is False
    assert telemetry.get_log_handler() is None


def test_otel_sdk_disabled_overrides_otel_enabled(fresh_state, monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert (
        telemetry.setup_telemetry(Settings(_env_file=None, otel_enabled=True)) is False
    )


def test_setup_only_takes_effect_once(fresh_state):
    assert telemetry.setup_telemetry(Settings(_env_file=None)) is False
    # Later calls, such as from a second assemble_app(), cannot change the outcome.
    assert (
        telemetry.setup_telemetry(Settings(_env_file=None, otel_enabled=True)) is False
    )


def test_missing_sdk_degrades_to_no_telemetry(fresh_state, monkeypatch):
    def missing_sdk(_settings):
        raise ImportError("No module named 'opentelemetry.sdk'")

    monkeypatch.setattr(telemetry, "_build_resource", missing_sdk)
    assert (
        telemetry.setup_telemetry(Settings(_env_file=None, otel_enabled=True)) is False
    )
    assert telemetry.telemetry_enabled() is False


def test_disabled_instrumentation_is_a_no_op(fresh_state):
    client = object()
    assert telemetry.instrument_http_client(client) is client
    telemetry.instrument_app(object())  # would fail if it tried to instrument


@requires_sdk
def test_resource_defaults_to_prez_identity(fresh_state):
    resource = telemetry._build_resource(Settings(_env_file=None, prez_version="9.9.9"))
    assert resource.attributes["service.name"] == "prez"
    assert resource.attributes["service.version"] == "9.9.9"
    assert resource.attributes["service.instance.id"]


@requires_sdk
def test_resource_respects_standard_environment(fresh_state, monkeypatch):
    monkeypatch.setenv("OTEL_SERVICE_NAME", "catalogue-api")
    monkeypatch.setenv(
        "OTEL_RESOURCE_ATTRIBUTES", "deployment.environment.name=test,service.version=x"
    )
    resource = telemetry._build_resource(Settings(_env_file=None, prez_version="9.9.9"))
    assert resource.attributes["service.name"] == "catalogue-api"
    assert resource.attributes["service.version"] == "x"
    assert resource.attributes["deployment.environment.name"] == "test"


def test_unsupported_exporter_disables_that_signal(fresh_state, monkeypatch):
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "zipkin")
    assert telemetry._exporter_choice("traces") == "none"
    assert telemetry._exporter_choice("metrics") == "otlp"


def _record() -> logging.LogRecord:
    return logging.LogRecord(
        "prez.test.telemetry", logging.INFO, __file__, 1, "hello", (), None
    )


@requires_sdk
def test_stdout_formatters_add_trace_ids_only_inside_a_span():
    assert "trace_id" not in json.loads(_JsonFormatter("1").format(_record()))
    assert "trace_id" not in _ConsoleFormatter().format(_record())

    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("work") as span:
        context = span.get_span_context()
        record = _record()
        payload = json.loads(_JsonFormatter("1").format(record))
        console = _ConsoleFormatter().format(record)

    assert payload["trace_id"] == f"{context.trace_id:032x}"
    assert payload["span_id"] == f"{context.span_id:016x}"
    assert "trace_id" not in payload["attributes"]
    assert f'trace_id="{context.trace_id:032x}"' in console
    # The record itself is untouched; other handlers carry native trace fields.
    assert "trace_id" not in record.__dict__


@requires_sdk
def test_prez_uses_existing_provider_and_continues_incoming_trace():
    result = run_isolated(
        DISTRO_PRELUDE
        + f"""
from fastapi.testclient import TestClient
from prez.app import assemble_app
from prez.config import Settings

settings = Settings(_env_file=None, sparql_repo_type="pyoxigraph_memory", otel_enabled=True)
with TestClient(assemble_app(local_settings=settings)) as client:
    response = client.get(
        "/catalogs",
        headers={{"traceparent": "{TRACEPARENT}", "X-Request-ID": "client-123"}},
    )

spans = exporter.get_finished_spans()
server = [s for s in spans if s.kind == trace.SpanKind.SERVER]
queries = [s for s in spans if s.name.startswith("sparql ")]
print("RESULT", json.dumps({{
    "status": response.status_code,
    "provider_kept": trace.get_tracer_provider() is distro_provider,
    "server_trace_ids": sorted({{format(s.context.trace_id, "032x") for s in server}}),
    "server_attributes": dict(server[0].attributes) if server else {{}},
    "request_id_header": response.headers.get("x-request-id"),
    "query_spans": [
        {{"trace_id": format(s.context.trace_id, "032x"), **dict(s.attributes)}}
        for s in queries
    ],
}}))
"""
    )
    assert result["status"] == 200
    assert result["provider_kept"]
    assert result["server_trace_ids"] == [INCOMING_TRACE_ID]
    assert result["server_attributes"]["prez.request.id"] == result["request_id_header"]
    assert result["server_attributes"]["prez.client_request.id"] == "client-123"

    request_queries = [
        q for q in result["query_spans"] if q["trace_id"] == INCOMING_TRACE_ID
    ]
    assert request_queries
    for query in request_queries:
        assert query["prez.repository.type"] == "pyoxigraph"
        assert len(query["prez.sparql.query_fingerprint"]) == 12
        assert not any(
            "SELECT" in str(v) or "CONSTRUCT" in str(v) for v in query.values()
        )


@requires_sdk
def test_sparql_client_propagates_trace_context_without_leaking_credentials():
    result = run_isolated(
        DISTRO_PRELUDE
        + """
import asyncio
import httpx
from prez.config import Settings
from prez.services import telemetry

telemetry.setup_telemetry(Settings(_env_file=None, otel_enabled=True))
seen = {}

def handler(request):
    seen["traceparent"] = request.headers.get("traceparent")
    seen["x-request-id"] = request.headers.get("x-request-id")
    return httpx.Response(200, json={"head": {"vars": []}, "results": {"bindings": []}})

async def main():
    client = telemetry.instrument_http_client(
        httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with trace.get_tracer("test").start_as_current_span("request"):
        await client.post("https://user:secret@sparql.example/query", data={"query": "ASK {}"})

asyncio.run(main())
client_spans = [s for s in exporter.get_finished_spans() if s.kind == trace.SpanKind.CLIENT]
print("RESULT", json.dumps({
    "traceparent": seen["traceparent"],
    "x_request_id": seen["x-request-id"],
    "client_span_count": len(client_spans),
    "attributes": json.dumps({k: str(v) for k, v in client_spans[0].attributes.items()}),
}))
"""
    )
    assert result["traceparent"]
    assert result["x_request_id"] is None
    assert result["client_span_count"] == 1
    assert "secret" not in result["attributes"]


@requires_sdk
def test_prez_configures_its_own_providers_and_bridges_prez_logs():
    result = run_isolated(
        """
import json, logging
from opentelemetry import metrics, trace
from prez.config import Settings
from prez.services import telemetry
from prez.services.prez_logging import bind_request_ids, setup_logger

settings = Settings(_env_file=None, otel_enabled=True, prez_version="1.2.3")
enabled = telemetry.setup_telemetry(settings)
setup_logger(settings)

# Capture what the OpenTelemetry handler emits.
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
logs_exporter = InMemoryLogRecordExporter()
handler = telemetry.get_log_handler()
handler._logger_provider.add_log_record_processor(SimpleLogRecordProcessor(logs_exporter))

prez_logger = logging.getLogger("prez")
bind_request_ids("req-1", None)
with trace.get_tracer("test").start_as_current_span("work") as span:
    logging.getLogger("prez.example").info("hello", extra={"event.name": "example.done", "result.count": 3})
    span_trace_id = format(span.get_span_context().trace_id, "032x")
setup_logger(settings)  # a second setup must not duplicate the OTel handler

exported = logs_exporter.get_finished_logs()
record = exported[0].log_record
print("RESULT", json.dumps({
    "enabled": enabled,
    "tracer_provider": type(trace.get_tracer_provider()).__module__,
    "meter_provider": type(metrics.get_meter_provider()).__module__,
    "service_name": trace.get_tracer_provider().resource.attributes["service.name"],
    "otel_handlers_on_prez": sum(h is handler for h in prez_logger.handlers),
    "exported_count": len(exported),
    "body": record.body,
    "trace_id": format(record.trace_id, "032x"),
    "span_trace_id": span_trace_id,
    "attributes": {k: v for k, v in record.attributes.items()},
}))
""",
        env={
            "OTEL_ENABLED": "true",
            "OTEL_TRACES_EXPORTER": "none",
            "OTEL_METRICS_EXPORTER": "none",
            "OTEL_LOGS_EXPORTER": "console",
            "LOG_LEVEL": "INFO",
        },
    )
    assert result["enabled"]
    assert result["tracer_provider"].startswith("opentelemetry.sdk.trace")
    assert result["meter_provider"].startswith("opentelemetry.sdk.metrics")
    assert result["service_name"] == "prez"
    assert result["otel_handlers_on_prez"] == 1
    assert result["exported_count"] == 1
    assert result["body"] == "hello"
    assert result["trace_id"] == result["span_trace_id"]
    assert result["attributes"]["prez.request.id"] == "req-1"
    assert result["attributes"]["result.count"] == 3
