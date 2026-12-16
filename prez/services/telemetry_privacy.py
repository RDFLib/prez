"""Privacy boundary for the HTTP instrumentations installed by Prez.

Request hooks run *after* samplers and processors have seen the initial URL.
Instead, give the instrumentors a local adapter over the configured provider.
Never mutate a host's global provider or an SDK's private span data.
"""

from __future__ import annotations

import copy
import logging
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

from opentelemetry import trace


def _safe_attributes(attributes):
    if not attributes:
        return attributes
    safe = {}
    for key, value in attributes.items():
        if key in {
            "url.query",
            "url.fragment",
            "exception.message",
            "exception.stacktrace",
        }:
            continue
        if key in {"http.url", "url.full", "http.target"}:
            try:
                url = urlsplit(value)
                value = urlunsplit(
                    (url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", "")
                )
            except (ValueError, TypeError):
                continue
        safe[key] = value
    return safe


class _HttpSpan(trace.Span):
    """Keep exception types, not arbitrary messages, URLs or chained tracebacks."""

    def __init__(self, span):
        self._span = span

    def __getattr__(self, name):
        # ASGI and HTTPX also read SDK-specific properties such as kind.
        return getattr(self._span, name)

    def get_span_context(self):
        return self._span.get_span_context()

    def is_recording(self):
        return self._span.is_recording()

    def update_name(self, name):
        self._span.update_name(name)

    def end(self, end_time=None):
        self._span.end(end_time=end_time)

    def set_attribute(self, key, value):
        self.set_attributes({key: value})

    def set_attributes(self, attributes):
        self._span.set_attributes(_safe_attributes(attributes))

    def add_event(self, name, attributes=None, timestamp=None):
        self._span.add_event(name, _safe_attributes(attributes), timestamp)

    def record_exception(
        self, exception, attributes=None, timestamp=None, escaped=False
    ):
        self.set_attribute("error.type", type(exception).__name__)

    def set_status(self, status, description=None):
        code = status.status_code if isinstance(status, trace.Status) else status
        self._span.set_status(trace.Status(code))


class _HttpTracer(trace.Tracer):
    def __init__(self, tracer):
        self._tracer = tracer

    def start_span(self, name, *, attributes=None, **kwargs):
        return _HttpSpan(
            self._tracer.start_span(
                name, attributes=_safe_attributes(attributes), **kwargs
            )
        )

    @contextmanager
    def start_as_current_span(self, name, *, end_on_exit=True, **kwargs):
        span = self.start_span(name, **kwargs)
        with trace.use_span(span, end_on_exit=end_on_exit):
            yield span


class HttpTracerProvider(trace.TracerProvider):
    def get_tracer(self, *args, **kwargs):
        return _HttpTracer(trace.get_tracer_provider().get_tracer(*args, **kwargs))


class SafeExceptionFilter(logging.Filter):
    """Python 3.12+ handler filters may replace a record without changing stdout."""

    def filter(self, record):
        if not (record.exc_info or record.exc_text or record.stack_info):
            return True
        safe = copy.copy(record)
        if record.exc_info and record.exc_info[0]:
            safe.__dict__["error.type"] = record.exc_info[0].__name__
        safe.exc_info = safe.exc_text = safe.stack_info = None
        return safe
