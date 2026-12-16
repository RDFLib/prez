# OpenTelemetry

Prez can emit OpenTelemetry traces, metrics and logs. It is vendor neutral: Prez sends OTLP, and where the data goes is a deployment decision made outside Prez, with an [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/) or a vendor's OpenTelemetry distribution. Prez itself imports no vendor packages.

Telemetry is **off by default**. When it is off, the OpenTelemetry API that Prez instruments against does nothing.

## Enabling

1. Install the `otel` extra: `pip install "prez[otel]"`. The Prez Docker image already includes it.
2. Set `OTEL_ENABLED=true`.
3. Point Prez at an OTLP/HTTP endpoint, usually a Collector: `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318`.

`OTEL_SDK_DISABLED=true` turns telemetry off even when `OTEL_ENABLED` is true. If `OTEL_ENABLED` is true but the SDK is not installed, Prez logs an error and runs without telemetry.

Everything else uses the standard [OpenTelemetry environment variables](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/):

| Variable | Use |
|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`, and the per-signal `OTEL_EXPORTER_OTLP_{TRACES,METRICS,LOGS}_*` variants | Where to send OTLP, and authentication headers. Default `http://localhost:4318`. |
| `OTEL_TRACES_EXPORTER`, `OTEL_METRICS_EXPORTER`, `OTEL_LOGS_EXPORTER` | `otlp` (default), `console` or `none`, per signal. |
| `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` | Resource identity. `service.name` defaults to `prez` and `service.version` to `PREZ_VERSION`. |
| `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` | Sampling, for example `parentbased_traceidratio` with `0.1`. |
| `OTEL_METRIC_EXPORT_INTERVAL` | Metric export interval in milliseconds. |
| `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS` | Comma-separated URL patterns not to trace, for example `health`. |

Prez exports OTLP over HTTP/protobuf only. If `OTEL_EXPORTER_OTLP_PROTOCOL` is set to anything else, Prez logs a warning and still uses HTTP.

## What Prez emits

**Traces**

- One server span per HTTP request, from the FastAPI instrumentation. An incoming W3C `traceparent` header continues the caller's trace. The span carries `prez.request.id`, and `prez.client_request.id` when the caller sent a valid `X-Request-ID`.
- One internal span per repository query: `sparql rdflib_graph`, `sparql oxigraph_store` or `sparql table`. Attributes are `prez.repository.type` (`remote`, `pyoxigraph` or `oxrdflib`), `prez.sparql.result_kind`, and `prez.sparql.query_fingerprint`. The fingerprint matches the one in the logs. Query text is never recorded.
- With a remote SPARQL repository, one client span per HTTP call to the endpoint, from the HTTPX instrumentation. `traceparent` is sent to the endpoint, so a triplestore that supports tracing joins the trace. Credentials in the endpoint URL are removed from the recorded URL. The HTTP client span ends when the response headers arrive. The enclosing `sparql …` span covers reading and parsing the body.

**Metrics**

- HTTP server metrics, such as `http.server.request.duration`, from the FastAPI instrumentation.
- HTTP client metrics for SPARQL calls, from the HTTPX instrumentation.
- `prez.sparql.query.duration` (histogram, seconds), by `prez.repository.type`, `prez.sparql.result_kind` and `error.type`.
- `prez.cache.lookups` (counter), by `prez.cache.name` and `prez.cache.result` (`hit`, `miss` or `skip`).

**Logs**

Records from Prez's `prez` logger are sent through OpenTelemetry with their structured attributes, their request IDs and the active trace and span IDs. Stdout logging is unchanged, except that records written while a span is active now include `trace_id` and `span_id`, as top-level fields in JSON output. Records from other libraries, such as uvicorn, are not bridged.

The request IDs remain separate from trace IDs, as described in the README. Use `trace_id` to follow a request across services. Use `prez.request.id` to match a response's `X-Request-ID` header.

## Sending telemetry to a backend

Prez's configuration is the same for every backend. Only the deployment around it changes.

### With an OpenTelemetry Collector (recommended)

Run a Collector next to Prez, as a sidecar or as a shared service. Point Prez at it, and configure the backend in the Collector. The Collector is also the right place for redaction, filtering and tail sampling.

- [`examples/otel/docker-compose.yml`](../examples/otel/docker-compose.yml) runs Prez, a Collector and Jaeger locally.
- [`examples/otel/collector-azure-monitor.yaml`](../examples/otel/collector-azure-monitor.yaml) sends to Azure Monitor Application Insights with the Collector's `azuremonitor` exporter. The connection string belongs to the Collector, not Prez.

Most observability vendors accept OTLP directly or provide a Collector exporter, so the same pattern works for Grafana, Honeycomb, Datadog, Elastic and others.

### With a vendor distro

A vendor's OpenTelemetry distro can configure the SDK instead of Prez. If global tracer, meter or logger providers are already set when Prez starts, Prez uses them and does not create its own. Prez still adds its own instrumentation and attaches the log handler to the `prez` logger. That logger does not propagate to the root logger, where distros usually attach their handler.

To use a distro, build an image that installs it and configures it before Prez is imported. [`examples/otel/azure-monitor-distro`](../examples/otel/azure-monitor-distro) does this with the Azure Monitor OpenTelemetry distro. Prez's own image and code do not change.

### Azure Functions

The Azure Functions deployment in [`azure/`](../azure) runs `assemble_app()` like any other deployment. Either set `OTEL_ENABLED=true` and an OTLP endpoint, or install a distro and configure it at the top of `function_app.py`. See [`azure/README.md`](../azure/README.md).

## Development

`OTEL_ENABLED=true OTEL_TRACES_EXPORTER=console OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none` prints spans to stdout without a Collector. Tests are in `tests/test_telemetry.py`. OpenTelemetry's global providers can be set only once per process, so the tests that configure them run in a subprocess.
