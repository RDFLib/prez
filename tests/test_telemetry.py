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


def run_isolated(script: str, env: dict[str, str] | None = None) -> dict | list:
    """Run ``script`` in a fresh interpreter; it prints one ``RESULT {json}`` line."""
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    # Never contact a developer's local Collector during a test.
    clean_env.update(
        OTEL_METRICS_EXPORTER="none",
        OTEL_LOGS_EXPORTER="none",
        OTEL_TRACES_EXPORTER="none",
    )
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


@pytest.mark.skipif(TracerProvider is not None, reason="requires core-only install")
def test_app_runs_with_opt_in_but_no_sdk():
    result = run_isolated(
        """
import json
from fastapi.testclient import TestClient
from prez.app import assemble_app
from prez.config import Settings
from prez.services import telemetry
with TestClient(assemble_app(local_settings=Settings(sparql_repo_type="pyoxigraph_memory", otel_enabled=True))) as client:
    assert client.get("/catalogs").status_code == 200
print("RESULT", json.dumps({"enabled":telemetry.telemetry_enabled()}))
"""
    )
    assert not result["enabled"]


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
def test_stdout_formatters_add_trace_ids_only_inside_a_span(fresh_state):
    telemetry._state.enabled = True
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
try:
    from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
except ImportError:
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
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


@requires_sdk
@pytest.mark.parametrize("conventions", ["", "http", "http/dup"])
def test_http_and_exception_privacy_across_signals(conventions):
    result = run_isolated(
        DISTRO_PRELUDE
        + """
import asyncio, httpx
from fastapi.testclient import TestClient
from prez.app import assemble_app
from prez.config import Settings, settings
from prez.repositories.remote_sparql import RemoteSparqlRepo
from prez.services import telemetry
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
try:
    from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
except ImportError:
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

app = assemble_app(local_settings=Settings(sparql_repo_type="pyoxigraph_memory", enable_sparql_endpoint=True, otel_enabled=True))
logs = InMemoryLogRecordExporter()
telemetry.get_log_handler()._logger_provider.add_log_record_processor(SimpleLogRecordProcessor(logs))
query = 'SELECT * WHERE { ?s ?p "PrivateLiteral" }'

@app.get("/test-failure")
async def fail():
    try:
        raise RuntimeError("PrivateException")
    except Exception:
        logging.getLogger("prez.test").exception("Request failed")
        raise

with TestClient(app, raise_server_exceptions=False) as client:
    assert client.get("/sparql", params={"query":query}).status_code == 200
    assert client.get("/test-failure").status_code == 500
    before = len(exporter.get_finished_spans())
    client.get("/health")
    assert len(exporter.get_finished_spans()) == before

async def remote():
    settings.sparql_endpoint = "https://user:PrivatePassword@example.com/db"
    def respond(request):
        if request.method == "GET":
            assert request.url.params["query"] == query
            assert "baggage" not in request.headers
            assert request.headers["traceparent"] != "stale"
        return httpx.Response(500, text="PrivateBody")
    async with telemetry.instrument_http_client(httpx.AsyncClient(transport=httpx.MockTransport(respond))) as c:
        repo = RemoteSparqlRepo(c)
        headers = [(b"Baggage", b"secret=PrivateBaggage"), (b"traceparent", b"stale")]
        for call in [repo.sparql(query, headers), repo.tabular_query_to_table(query)]:
            try:
                await call
            except httpx.HTTPStatusError:
                pass
            else:
                raise AssertionError("Expected HTTP failure")
asyncio.run(remote())
spans = exporter.get_finished_spans()
records = [entry.log_record for entry in logs.get_finished_logs()]
data = [span.to_json() for span in spans] + [str((r.body, dict(r.attributes))) for r in records]
data.append(reader.get_metrics_data().to_json())
assert any(r.body == "Request failed" and r.attributes.get("error.type") == "RuntimeError" for r in records)
assert sum(s.kind == trace.SpanKind.CLIENT for s in spans) == 2
assert not any("http send" in s.name or "http receive" in s.name for s in spans)
assert sum(s.name == "sparql passthrough" for s in spans) == 2
assert any(s.name == "sparql table" and s.status.status_code == trace.StatusCode.ERROR for s in spans)
print("RESULT", json.dumps({"leaks": [d for d in data if "Private" in d]}))
""",
        env={
            "OTEL_LOGS_EXPORTER": "console",
            "OTEL_PYTHON_FASTAPI_EXCLUDED_URLS": "health",
            "OTEL_SEMCONV_STABILITY_OPT_IN": conventions,
            "OTEL_PROPAGATORS": "tracecontext",
        },
    )
    assert result["leaks"] == []


@requires_sdk
def test_external_provider_does_not_override_opt_out():
    result = run_isolated(
        DISTRO_PRELUDE
        + """
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
from fastapi.testclient import TestClient
from prez.app import assemble_app
from prez.config import Settings
from prez.services import telemetry
with TestClient(assemble_app(local_settings=Settings(sparql_repo_type="pyoxigraph_memory", otel_enabled=False))) as client:
    with trace.get_tracer("host").start_as_current_span("host") as host:
        assert client.get("/catalogs").status_code == 200
        assert not telemetry.current_trace_ids()
        telemetry.record_cache_lookup("queryables", "hit")
        assert not host.attributes
assert reader.get_metrics_data() is None
print("RESULT", json.dumps([s.name for s in exporter.get_finished_spans()]))
"""
    )
    assert result == ["host"]


@requires_sdk
def test_concurrent_trace_context_and_unsampled_request():
    result = run_isolated(
        DISTRO_PRELUDE
        + """
import asyncio, httpx
from fastapi import FastAPI
from prez.config import Settings
from prez.middleware import RequestCorrelationMiddleware
from prez.services import telemetry
assert telemetry.setup_telemetry(Settings(otel_enabled=True))
app = FastAPI()
app.add_middleware(RequestCorrelationMiddleware)
telemetry.instrument_app(app)
@app.get("/test")
async def request():
    await asyncio.sleep(0)
    return telemetry.current_trace_ids()
async def main():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        responses = await asyncio.gather(*[
            c.get("/test", headers={"traceparent": f"00-{i:032x}-00f067aa0ba902b7-{int(i != 1):02x}"})
            for i in range(1, 5)
        ])
    assert [r.json()["trace_id"] for r in responses] == [f"{i:032x}" for i in range(1,5)]
    ids = [r.headers["X-Request-ID"] for r in responses]
    assert len(set(ids)) == 4
    spans = exporter.get_finished_spans()
    assert {s.context.trace_id: s.attributes["prez.request.id"] for s in spans} == dict(enumerate(ids[1:], 2))
    print("RESULT", json.dumps({"count":len(spans)}))
asyncio.run(main())
"""
    )
    assert result["count"] == 3


@requires_sdk
def test_existing_global_httpx_instrumentation_has_one_client_span():
    result = run_isolated(
        DISTRO_PRELUDE
        + """
import asyncio, httpx
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
HTTPXClientInstrumentor().instrument()
from prez.config import Settings
from prez.services import telemetry
assert telemetry.setup_telemetry(Settings(otel_enabled=True))
async def serve(reader, writer):
    await reader.readuntil(b"\\r\\n\\r\\n")
    writer.write(b"HTTP/1.1 200 OK\\r\\nContent-Length: 0\\r\\n\\r\\n")
    await writer.drain()
    writer.close()
async def main():
    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with telemetry.instrument_http_client(httpx.AsyncClient(trust_env=False)) as client:
            assert (await client.get(f"http://127.0.0.1:{port}/")).status_code == 200
asyncio.run(main())
print("RESULT", json.dumps([s.name for s in exporter.get_finished_spans() if s.kind == trace.SpanKind.CLIENT]))
"""
    )
    assert result == ["GET"]


@requires_sdk
def test_stream_duration_covers_consumption_and_records_once():
    result = run_isolated(
        DISTRO_PRELUDE
        + """
import asyncio, httpx
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
from prez.config import Settings, settings
from prez.repositories.remote_sparql import RemoteSparqlRepo
from prez.services import telemetry
settings.sparql_endpoint = "https://example.com/db"
assert telemetry.setup_telemetry(Settings(otel_enabled=True))
class Body(httpx.AsyncByteStream):
    fail = False
    async def __aiter__(self):
        yield b"result"
        if self.fail:
            raise httpx.ReadError("PrivateStreamError")
async def main():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=Body()))) as client:
        repo = RemoteSparqlRepo(client)
        response = await repo.sparql("ASK {}", [])
        assert not exporter.get_finished_spans()
        assert not trace.get_current_span().get_span_context().is_valid
        assert await response.aread() == b"result"
        await response.aclose()
        response = await repo.sparql("ASK {}", [])
        await response.aclose()
        Body.fail = True
        response = await repo.sparql("ASK {}", [])
        try:
            await response.aread()
        except httpx.ReadError:
            await response.aclose()
asyncio.run(main())
spans = exporter.get_finished_spans()
assert len(spans) == 3 and spans[-1].status.status_code == trace.StatusCode.ERROR
assert "PrivateStreamError" not in spans[-1].to_json()
points = reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics[0].data.data_points
assert sum(p.count for p in points if p.attributes.get("error.type") == "ReadError") == 1
point = next(p for p in points if "error.type" not in p.attributes)
print("RESULT", json.dumps({"count": point.count, "bounds":point.explicit_bounds}))
"""
    )
    assert result["count"] == 2
    assert 0.001 in result["bounds"] and 0.1 in result["bounds"]


@requires_sdk
def test_azure_otlp_metrics_are_delta_exponential_histograms():
    result = run_isolated(
        """
import json
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics.export import MetricExportResult
from prez.config import Settings
from prez.services import telemetry
seen = []
def capture(self, metrics_data, **kwargs):
    for resource in metrics_data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                if metric.name == "prez.sparql.query.duration":
                    seen.append([type(metric.data).__name__, metric.data.aggregation_temporality.name])
    return MetricExportResult.SUCCESS
OTLPMetricExporter.export = capture
assert telemetry.setup_telemetry(Settings(otel_enabled=True))
telemetry.sparql_query_duration.record(0.05)
telemetry.flush_telemetry()
print("RESULT", json.dumps(seen))
""",
        env={
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "delta",
            "OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION": "base2_exponential_bucket_histogram",
        },
    )
    assert result == [["ExponentialHistogram", "DELTA"]]


def test_flush_continues_after_failure_and_timeout(fresh_state, monkeypatch):
    from unittest.mock import Mock

    failing, slow, healthy = Mock(), Mock(), Mock()
    failing.force_flush.side_effect = RuntimeError("failed")
    slow.force_flush.return_value = False
    telemetry._state.owned_providers.extend([failing, slow, healthy])
    warning = Mock()
    monkeypatch.setattr(telemetry.log, "warning", warning)
    telemetry.flush_telemetry(5000)
    assert healthy.force_flush.call_count == 1
    assert 0 < healthy.force_flush.call_args.args[0] <= 5000
    assert [call.kwargs["extra"]["event.name"] for call in warning.call_args_list] == [
        "telemetry.flush.failed",
        "telemetry.flush.timeout",
    ]


@requires_sdk
def test_partial_install_does_not_publish_providers(fresh_state, monkeypatch):
    from opentelemetry import trace, metrics

    providers = (trace.get_tracer_provider(), metrics.get_meter_provider())

    def fail(resource):
        raise ImportError("missing logs exporter")

    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    monkeypatch.setenv("OTEL_METRICS_EXPORTER", "none")
    monkeypatch.setattr(telemetry, "_build_logs", fail)
    assert not telemetry.setup_telemetry(Settings(otel_enabled=True))
    assert providers == (trace.get_tracer_provider(), metrics.get_meter_provider())
    assert not telemetry._state.owned_providers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "encoding,cached,warming,expected",
    [
        ("gzip", b"cached", False, "hit"),
        ("gzip", None, False, "miss"),
        (None, None, False, "skip"),
        ("gzip", None, True, None),
    ],
)
async def test_one_cache_decision_per_request(
    monkeypatch, encoding, cached, warming, expected
):
    from unittest.mock import AsyncMock, Mock
    from prez.services import listings

    record = Mock()
    monkeypatch.setattr(listings, "record_cache_lookup", record)
    monkeypatch.setattr(
        listings.caches.get("queryables"), "get", AsyncMock(return_value=cached)
    )
    # Stop once we reach the expensive regeneration branch.
    monkeypatch.setattr(
        listings, "extract_queryables_rdf", AsyncMock(side_effect=LookupError)
    )
    try:
        await listings.handle_queryables_rdf_response(
            "test", None, "text/turtle", None, None, encoding, warming=warming
        )
    except LookupError:
        assert cached is None
    if expected:
        record.assert_called_once_with("queryables", expected)
    else:
        record.assert_not_called()
