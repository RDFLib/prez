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

import httpx
from opentelemetry import metrics, trace

from prez.services.telemetry_privacy import HttpTracerProvider, SafeExceptionFilter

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
    # The SDK's first positive default boundary is 5 (seconds here, not ms).
    explicit_bucket_boundaries_advisory=[
        0.001,
        0.0025,
        0.005,
        0.01,
        0.025,
        0.05,
        0.1,
        0.25,
        0.5,
        1,
        2.5,
        5,
        10,
        30,
        60,
        120,
    ],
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
    cls = type(provider)
    return cls.__module__.startswith("opentelemetry.") and cls.__name__ in {
        "ProxyTracerProvider",
        "_ProxyMeterProvider",
        "ProxyLoggerProvider",
    }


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


def _build_traces(resource):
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
    return provider


def _build_metrics(resource):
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
    return MeterProvider(resource=resource, metric_readers=readers)


def _build_logs(resource):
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
        return provider
    else:
        log.info(
            "Using the OpenTelemetry logger provider that is already configured",
            extra={"event.name": "telemetry.logs.external_provider"},
        )


@functools.cache
def _load_instrumentations():
    # Fail before installing any process-wide providers, not at app startup or
    # on the first remote request, if only part of the extra is installed.
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    return FastAPIInstrumentor, HTTPXClientInstrumentor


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

    # Global providers cannot be rolled back. Stage all imports, exporters and
    # handlers first, and dispose of any workers started by a failed setup.
    pending = []
    handler = None

    def stage(provider, install):
        if provider is not None:
            pending.append((install, provider))
        return provider

    try:
        resource = _build_resource(settings)
        _load_instrumentations()
        logs_api = _logs_api()
        stage(_build_traces(resource), trace.set_tracer_provider)
        stage(_build_metrics(resource), metrics.set_meter_provider)
        logger_provider = stage(_build_logs(resource), logs_api.set_logger_provider)
        if logger_provider is None:
            logger_provider = logs_api.get_logger_provider()
        if not _is_unset(logger_provider):
            handler = _logging_handler_class()(logger_provider=logger_provider)
            handler.addFilter(SafeExceptionFilter())
    except (ImportError, ValueError, TypeError) as exc:
        for _, provider in reversed(pending):
            with contextlib.suppress(Exception):
                provider.shutdown()
        reason = (
            f"missing or incompatible module {exc.name or 'unknown'}; install prez[otel]"
            if isinstance(exc, ImportError)
            else "invalid SDK or exporter configuration"
        )
        log.error(
            "OpenTelemetry setup failed (%s). Continuing without telemetry.",
            reason,
            extra={
                "event.name": "telemetry.setup.failed",
                "error.type": type(exc).__name__,
            },
        )
        return False

    for install, provider in pending:
        install(provider)
        _state.owned_providers.append(provider)
    _state.log_handler = handler
    _state.enabled = True
    return True


def instrument_app(app: Any) -> None:
    """Add server spans and HTTP server metrics, continuing incoming W3C traces.

    ``OTEL_PYTHON_FASTAPI_EXCLUDED_URLS`` excludes paths such as health checks.
    """
    if not _state.enabled:
        return
    FastAPIInstrumentor, _ = _load_instrumentations()
    if not getattr(app, "_is_instrumented_by_opentelemetry", False):
        FastAPIInstrumentor.instrument_app(
            app, tracer_provider=HttpTracerProvider(), exclude_spans=["receive", "send"]
        )


def instrument_http_client(client: Any) -> Any:
    """Add client spans to an HTTPX client and send ``traceparent`` downstream.

    The instrumentation removes credentials from the URLs it records.
    """
    if _state.enabled:
        _, HTTPXClientInstrumentor = _load_instrumentations()
        # Class-level instrumentation wraps the transport, not the instance;
        # instrument_client alone doesn't detect it and would record twice.
        if not HTTPXClientInstrumentor().is_instrumented_by_opentelemetry:
            HTTPXClientInstrumentor.instrument_client(
                client, tracer_provider=HttpTracerProvider()
            )
    return client


def get_log_handler() -> logging.Handler | None:
    """The OpenTelemetry logging handler for the ``prez`` logger, when enabled."""
    return _state.log_handler


def flush_telemetry(timeout_millis: int = 5000) -> None:
    """Flush the providers Prez created. Providers owned by a distro are left alone."""
    deadline = time.monotonic() + timeout_millis / 1000
    for provider in _state.owned_providers:
        try:
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0 or provider.force_flush(remaining) is False:
                log.warning(
                    "OpenTelemetry flush timed out",
                    extra={"event.name": "telemetry.flush.timeout"},
                )
        except Exception:  # never let a telemetry backend failure break shutdown
            log.warning(
                "OpenTelemetry flush failed",
                exc_info=True,
                extra={"event.name": "telemetry.flush.failed"},
            )


def current_trace_ids() -> dict[str, str]:
    """``trace_id`` and ``span_id`` of the active span, for stdout logs."""
    if not _state.enabled:
        return {}
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {
        "trace_id": trace.format_trace_id(context.trace_id),
        "span_id": trace.format_span_id(context.span_id),
    }


def set_span_attributes(attributes: dict[str, Any]) -> None:
    if not _state.enabled:
        return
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
    if not _state.enabled:
        yield
        return
    with _tracer.start_as_current_span(
        "prez startup", record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield
        except BaseException as exc:
            _mark_error(span, exc)
            raise


def _mark_error(span, exc):
    span.set_attribute("error.type", type(exc).__name__)
    span.set_status(trace.Status(trace.StatusCode.ERROR))


def query_fingerprint(query: object) -> str:
    return hashlib.sha256(str(query).encode("utf-8")).hexdigest()[:12]


class _ObservedStream(httpx.AsyncByteStream):
    """Finish the detached passthrough observation at EOF, error or early close."""

    def __init__(self, stream, finish):
        self.stream = stream
        self.finish = finish

    async def __aiter__(self):
        try:
            async for chunk in self.stream:
                yield chunk
        except BaseException as exc:
            self.finish(exc)
            raise
        else:
            self.finish()

    async def aclose(self):
        try:
            await self.stream.aclose()
        except BaseException as exc:
            self.finish(exc)
            raise
        finally:
            self.finish()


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
            if not _state.enabled:
                return await method(self, query, *args, **kwargs)
            repository_type = getattr(self, "repository_type", "unknown")
            metric_attributes = {
                "prez.repository.type": repository_type,
                "prez.sparql.result_kind": result_kind,
            }
            start = time.perf_counter()
            span = _tracer.start_span(
                f"sparql {result_kind}", attributes=metric_attributes
            )
            finished = False

            def finish(exc=None):
                nonlocal finished
                if finished:
                    return
                finished = True
                if exc is not None:
                    metric_attributes["error.type"] = type(exc).__name__
                    _mark_error(span, exc)
                sparql_query_duration.record(
                    time.perf_counter() - start, metric_attributes
                )
                span.end()

            # Never capture arbitrary exceptions or chained HTTPX URLs. Detach
            # context before returning a stream: it may run in a different task.
            try:
                with trace.use_span(
                    span, record_exception=False, set_status_on_exception=False
                ):
                    if span.is_recording():
                        span.set_attribute(
                            "prez.sparql.query_fingerprint", query_fingerprint(query)
                        )
                    result = await method(self, query, *args, **kwargs)
            except BaseException as exc:
                finish(exc)
                raise
            if isinstance(result, httpx.Response) and not result.is_closed:
                result.stream = _ObservedStream(result.stream, finish)
            else:
                finish()
            return result

        return wrapper

    return decorator


def record_cache_lookup(cache_name: str, result: str) -> None:
    if _state.enabled:
        cache_lookups.add(
            1, {"prez.cache.name": cache_name, "prez.cache.result": result}
        )
