"""Optional, vendor-neutral OpenTelemetry support for Prez.

Prez instruments itself against the OpenTelemetry *API*, which is a core dependency
and does nothing until an SDK is configured. The SDK, the OTLP exporter and the
FastAPI, HTTPX and logging instrumentations are in the optional ``otel`` extra
(``pip install prez[otel]``) and are imported only when telemetry is enabled.

Telemetry is off unless ``OTEL_ENABLED=true``. ``OTEL_SDK_DISABLED=true`` turns it off
regardless. Everything else uses the standard OpenTelemetry environment variables
(``OTEL_EXPORTER_OTLP_ENDPOINT``, ``OTEL_TRACES_SAMPLER``, ``OTEL_RESOURCE_ATTRIBUTES``,
``OTEL_SERVICE_NAME`` and so on), so where telemetry goes is a deployment decision,
not something Prez knows about.

If a vendor distribution (for example the Azure Monitor, Datadog or Elastic
OpenTelemetry distros) has already installed global providers before Prez starts,
Prez uses them and does not install its own. Prez never imports vendor packages.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import logging
import os
import time
import uuid
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from opentelemetry import metrics, trace

log = logging.getLogger(__name__)

INSTRUMENTATION_SCOPE = "prez"
DEFAULT_SERVICE_NAME = "prez"
_UNSET_SERVICE_NAME_PREFIX = "unknown_service"
_SUPPORTED_EXPORTERS = {"otlp", "console", "none"}

_tracer = trace.get_tracer(INSTRUMENTATION_SCOPE)
_meter = metrics.get_meter(INSTRUMENTATION_SCOPE)

sparql_query_duration = _meter.create_histogram(
    "prez.sparql.query.duration",
    unit="s",
    description="Time to run a SPARQL query and load its results, by repository type.",
)
cache_lookups = _meter.create_counter(
    "prez.cache.lookups",
    unit="{lookup}",
    description="Cache lookups, by cache name and result (hit, miss or skip).",
)


@dataclass
class _TelemetryState:
    configured: bool = False
    enabled: bool = False
    # Providers Prez created itself, and is therefore responsible for flushing.
    owned_providers: list[Any] = field(default_factory=list)
    log_handler: logging.Handler | None = None


_state = _TelemetryState()


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def telemetry_enabled() -> bool:
    return _state.enabled


def _is_unset(provider: Any) -> bool:
    """True when the global provider is still the API's placeholder.

    The API installs proxy providers until an SDK (Prez's, or a vendor distro's)
    sets a real one; they are ``ProxyTracerProvider``, ``_ProxyMeterProvider`` and
    ``ProxyLoggerProvider``.
    """
    return type(provider).__name__.lstrip("_").startswith("Proxy")


def _exporter_choice(signal: str) -> str:
    value = os.environ.get(f"OTEL_{signal.upper()}_EXPORTER", "otlp").strip().lower()
    if value not in _SUPPORTED_EXPORTERS:
        log.warning(
            "Unsupported OpenTelemetry exporter; disabling this signal",
            extra={
                "event.name": "telemetry.exporter.unsupported",
                "otel.signal": signal,
                "otel.exporter": value,
            },
        )
        return "none"
    return value


def _build_resource(settings: Any):
    from opentelemetry.sdk.resources import Resource

    detected = Resource.create()
    defaults: dict[str, Any] = {"service.instance.id": uuid.uuid4().hex}
    if settings.prez_version:
        defaults["service.version"] = str(settings.prez_version)
    if str(detected.attributes.get("service.name", "")).startswith(
        _UNSET_SERVICE_NAME_PREFIX
    ):
        defaults["service.name"] = DEFAULT_SERVICE_NAME
    # Attributes from OTEL_RESOURCE_ATTRIBUTES / OTEL_SERVICE_NAME win over Prez's
    # defaults, except for the SDK's placeholder service name.
    merged = Resource(defaults).merge(detected)
    if "service.name" in defaults:
        merged = merged.merge(Resource({"service.name": DEFAULT_SERVICE_NAME}))
    return merged


def _import_log_sdk():
    """Import the logs SDK across the 1.4x module moves.

    ``opentelemetry.sdk._logs`` became ``opentelemetry.sdk.logs`` in 1.46. Vendor
    distros can pin older SDKs, so both locations are supported.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            from opentelemetry.sdk.logs import LoggerProvider
            from opentelemetry.sdk.logs.export import (
                BatchLogRecordProcessor,
                ConsoleLogRecordExporter,
            )
        except ImportError:
            from opentelemetry.sdk._logs import LoggerProvider
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

            try:
                from opentelemetry.sdk._logs.export import ConsoleLogRecordExporter
            except ImportError:  # named ConsoleLogExporter before 1.39
                from opentelemetry.sdk._logs.export import (
                    ConsoleLogExporter as ConsoleLogRecordExporter,
                )
    return LoggerProvider, BatchLogRecordProcessor, ConsoleLogRecordExporter


def _logs_api():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            from opentelemetry import logs as logs_api
        except ImportError:
            from opentelemetry import _logs as logs_api
    return logs_api


def _otlp_log_exporter():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            from opentelemetry.exporter.otlp.proto.http.log_exporter import (
                OTLPLogExporter,
            )
        except ImportError:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import (
                OTLPLogExporter,
            )
    return OTLPLogExporter()


def _logging_handler_class():
    """``LoggingHandler`` moved from the SDK to opentelemetry-instrumentation-logging."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            from opentelemetry.instrumentation.logging.handler import LoggingHandler
        except ImportError:
            from opentelemetry.sdk._logs import LoggingHandler
    return LoggingHandler


def _configure_traces(resource) -> None:
    if not _is_unset(trace.get_tracer_provider()):
        log.info(
            "Using the OpenTelemetry tracer provider that is already configured",
            extra={"event.name": "telemetry.traces.external_provider"},
        )
        return
    choice = _exporter_choice("traces")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

    # TracerProvider reads OTEL_TRACES_SAMPLER / OTEL_TRACES_SAMPLER_ARG itself.
    provider = TracerProvider(resource=resource)
    if choice == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    elif choice == "console":
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    _state.owned_providers.append(provider)


def _configure_metrics(resource) -> None:
    if not _is_unset(metrics.get_meter_provider()):
        log.info(
            "Using the OpenTelemetry meter provider that is already configured",
            extra={"event.name": "telemetry.metrics.external_provider"},
        )
        return
    choice = _exporter_choice("metrics")
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import (
        ConsoleMetricExporter,
        PeriodicExportingMetricReader,
    )

    readers = []
    if choice == "otlp":
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )

        readers.append(PeriodicExportingMetricReader(OTLPMetricExporter()))
    elif choice == "console":
        readers.append(PeriodicExportingMetricReader(ConsoleMetricExporter()))
    provider = MeterProvider(resource=resource, metric_readers=readers)
    metrics.set_meter_provider(provider)
    _state.owned_providers.append(provider)


def _configure_logs(resource) -> None:
    logs_api = _logs_api()
    if _is_unset(logs_api.get_logger_provider()):
        choice = _exporter_choice("logs")
        if choice == "none":
            return
        LoggerProvider, BatchLogRecordProcessor, ConsoleLogRecordExporter = (
            _import_log_sdk()
        )
        provider = LoggerProvider(resource=resource)
        exporter = (
            _otlp_log_exporter() if choice == "otlp" else ConsoleLogRecordExporter()
        )
        provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
        logs_api.set_logger_provider(provider)
        _state.owned_providers.append(provider)
    else:
        log.info(
            "Using the OpenTelemetry logger provider that is already configured",
            extra={"event.name": "telemetry.logs.external_provider"},
        )
    # Distros attach their logging handler to the root logger, which never sees
    # Prez's records because the "prez" logger does not propagate. setup_logger()
    # attaches this handler to the "prez" logger instead.
    _state.log_handler = _logging_handler_class()(
        logger_provider=logs_api.get_logger_provider()
    )


def setup_telemetry(settings: Any) -> bool:
    """Configure OpenTelemetry once per process. Returns whether it is enabled.

    Safe to call repeatedly: only the first call has any effect, because global
    providers can be set only once per process.
    """
    if _state.configured:
        return _state.enabled
    _state.configured = True

    if not settings.otel_enabled or _env_flag("OTEL_SDK_DISABLED"):
        return False

    protocol = (
        os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf").strip().lower()
    )
    if protocol != "http/protobuf":
        log.warning(
            "Prez exports OTLP over HTTP/protobuf only; ignoring the configured protocol",
            extra={
                "event.name": "telemetry.exporter.protocol_unsupported",
                "otel.exporter.protocol": protocol,
            },
        )

    try:
        resource = _build_resource(settings)
        _configure_traces(resource)
        _configure_metrics(resource)
        _configure_logs(resource)
    except ImportError as exc:
        log.error(
            "OTEL_ENABLED is true but the OpenTelemetry SDK is not installed; "
            "install prez with the 'otel' extra. Continuing without telemetry.",
            extra={
                "event.name": "telemetry.sdk.missing",
                "error.type": type(exc).__name__,
            },
        )
        return False

    _state.enabled = True
    return True


def instrument_app(app: Any) -> None:
    """Add server spans and HTTP server metrics, continuing incoming W3C traces.

    ``OTEL_PYTHON_FASTAPI_EXCLUDED_URLS`` excludes paths such as health checks.
    """
    if not _state.enabled:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app)


def instrument_http_client(client: Any) -> Any:
    """Add client spans to an HTTPX client and send ``traceparent`` downstream.

    The instrumentation removes credentials from the URLs it records.
    """
    if _state.enabled:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor.instrument_client(client)
    return client


def get_log_handler() -> logging.Handler | None:
    """The OpenTelemetry logging handler for the ``prez`` logger, when enabled."""
    return _state.log_handler


def flush_telemetry(timeout_millis: int = 5000) -> None:
    """Flush the providers Prez created. Providers owned by a distro are left alone."""
    for provider in _state.owned_providers:
        try:
            provider.force_flush(timeout_millis)
        except Exception:  # never let a telemetry backend failure break shutdown
            log.warning(
                "OpenTelemetry flush failed",
                exc_info=True,
                extra={"event.name": "telemetry.flush.failed"},
            )


def current_trace_ids() -> dict[str, str]:
    """``trace_id`` and ``span_id`` of the active span, for stdout logs."""
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {
        "trace_id": trace.format_trace_id(context.trace_id),
        "span_id": trace.format_span_id(context.span_id),
    }


def set_span_attributes(attributes: dict[str, Any]) -> None:
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attributes(attributes)


@contextlib.contextmanager
def startup_span():
    """Group startup work into one trace.

    Otherwise each startup query is its own root trace, which clutters backends and
    uses up rate-limited sampling budgets (such as the Azure Monitor distro's
    default) just as the first requests arrive.
    """
    with _tracer.start_as_current_span("prez startup"):
        yield


def _fingerprint(query: object) -> str:
    return hashlib.sha256(str(query).encode("utf-8")).hexdigest()[:12]


T = TypeVar("T")


def traced_query(
    result_kind: str,
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Trace a repository query method and record its duration.

    The decorated method is ``async def method(self, query, ...)`` on a ``Repo``
    with a ``repository_type`` attribute. Query text is never recorded; only a short
    fingerprint, which matches ``prez.sparql.query_fingerprint`` in the logs.
    """

    def decorator(method: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(method)
        async def wrapper(self, query, *args, **kwargs) -> T:
            repository_type = getattr(self, "repository_type", "unknown")
            metric_attributes = {
                "prez.repository.type": repository_type,
                "prez.sparql.result_kind": result_kind,
            }
            start = time.perf_counter()
            with _tracer.start_as_current_span(f"sparql {result_kind}") as span:
                if span.is_recording():
                    span.set_attributes(
                        {
                            **metric_attributes,
                            "prez.sparql.query_fingerprint": _fingerprint(query),
                        }
                    )
                try:
                    return await method(self, query, *args, **kwargs)
                except Exception as exc:
                    metric_attributes["error.type"] = type(exc).__name__
                    raise
                finally:
                    sparql_query_duration.record(
                        time.perf_counter() - start, metric_attributes
                    )

        return wrapper

    return decorator


def record_cache_lookup(cache_name: str, result: str) -> None:
    cache_lookups.add(1, {"prez.cache.name": cache_name, "prez.cache.result": result})
