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
- [`examples/otel/collector-azure-monitor.yaml`](../examples/otel/collector-azure-monitor.yaml) sends to Azure Monitor Application Insights, authenticating with a managed identity. See [Azure Monitor Application Insights](#azure-monitor-application-insights) below.

Most observability vendors accept OTLP directly or provide a Collector exporter, so the same pattern works for Grafana, Honeycomb, Datadog, Elastic and others.

### With a vendor distro

A vendor's OpenTelemetry distro can configure the SDK instead of Prez. If global tracer, meter or logger providers are already set when Prez starts, Prez uses them and does not create its own. Prez still adds its own instrumentation and attaches the log handler to the `prez` logger. That logger does not propagate to the root logger, where distros usually attach their handler.

To use a distro, build an image that installs it and configures it before Prez is imported. [`examples/otel/azure-monitor-distro`](../examples/otel/azure-monitor-distro) does this with the Azure Monitor OpenTelemetry distro. Prez's own image and code do not change.

### Azure Monitor Application Insights

There are two supported routes. Both authenticate with Microsoft Entra ID through a managed identity, so they work when the Application Insights resource has local (key-based) authentication disabled, and neither needs a secret.

| | Collector with native OTLP ingestion | Azure Monitor distro |
|---|---|---|
| Example | [`collector-azure-monitor.yaml`](../examples/otel/collector-azure-monitor.yaml) | [`azure-monitor-distro/`](../examples/otel/azure-monitor-distro) |
| Prez image | Unchanged; the Collector runs as a sidecar | A derived image |
| Data lands in | A Log Analytics workspace (traces, logs) and an Azure Monitor workspace (metrics), through a data collection rule (DCR), and shows in an OTLP-enabled Application Insights resource | Classic Application Insights tables |
| Role for the managed identity | Monitoring Metrics Publisher on the DCR | Monitoring Metrics Publisher on the Application Insights resource |
| Extras | Collector-side filtering, sampling and redaction; easy to change backends | Live Metrics |

**Collector setup (recommended):**

1. Create the Application Insights resource with OTLP support enabled. This creates the workspaces and DCR, and the resource's Overview page lists the traces, logs and metrics endpoints under "OTLP Connection Info". ([Microsoft's guide](https://learn.microsoft.com/azure/azure-monitor/containers/opentelemetry-protocol-ingestion).)
2. Give the managed identity of the Container App or pod the **Monitoring Metrics Publisher** role on that DCR.
3. Run `otel/opentelemetry-collector-contrib` as a sidecar with the example config. Set `AZURE_MONITOR_TRACES_ENDPOINT`, `AZURE_MONITOR_LOGS_ENDPOINT` and `AZURE_MONITOR_METRICS_ENDPOINT` from the Overview page, and `AZURE_CLIENT_ID` for a user-assigned identity.
4. Set on Prez:
   ```
   OTEL_ENABLED=true
   OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
   OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta
   OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION=base2_exponential_bucket_histogram
   ```
   Azure Monitor requires delta metrics with exponential histograms. Prez's exporter defaults to cumulative metrics with explicit-bucket histograms. A Collector processor can convert temporality but not histogram type, so set both variables on Prez.

Notes:

- Use a Collector release newer than 0.150.0. The `azure_auth` extension in 0.124.0 to 0.150.0 has an authentication bypass ([GHSA-pjv4-3c63-699f](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/extension/azureauthextension)). It affects only `azure_auth` on a receiver, which the example doesn't do, but newer releases avoid the question entirely. The example uses the 0.167.0 component names (`otlp_http`, exporter-level batching). Microsoft's guide still shows the older `otlphttp` name and batch processor, which 0.167.0 accepts with a deprecation warning.
- The `azure_auth` extension and the exporters are beta, and the Collector is supported by the OpenTelemetry community rather than Azure support.
- The data collection endpoints, DCR and workspaces must be in the same region.
- [`collector-azure-monitor-connection-string.yaml`](../examples/otel/collector-azure-monitor-connection-string.yaml) is a fallback using the `azuremonitor` exporter and a connection string, for resources that still allow local authentication. That exporter cannot use Entra ID itself.

**Network:** the Collector shares the pod's or replica's network, so its outbound traffic leaves the same way as Prez's. Prez reaches it at `localhost:4318`; don't expose that port. Outbound, allow HTTPS to the data collection endpoints from the Overview page (`<name>.<region>-1.ingest.monitor.azure.com` for traces and logs, and `<name>.<region>-1.metrics.ingest.monitor.azure.com` for metrics); the `AzureMonitor` service tag covers them. Managed-identity tokens come from the platform's local identity endpoint, which needs no firewall rule. Behind an egress proxy, set `HTTPS_PROXY` and `NO_PROXY=localhost` on the Collector. For private-only ingestion, use an Azure Monitor Private Link Scope.

### Azure Functions

The Azure Functions deployment in [`azure/`](../azure) runs `assemble_app()` like any other deployment. Either set `OTEL_ENABLED=true` and an OTLP endpoint, or install a distro and configure it at the top of `function_app.py`. See [`azure/README.md`](../azure/README.md).

## Development

`OTEL_ENABLED=true OTEL_TRACES_EXPORTER=console OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none` prints spans to stdout without a Collector. Tests are in `tests/test_telemetry.py`. OpenTelemetry's global providers can be set only once per process, so the tests that configure them run in a subprocess.
