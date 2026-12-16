"""Run Prez with the Azure Monitor OpenTelemetry distro.

Configures the distro before Prez is imported, so Prez finds the distro's providers
and uses them rather than creating its own. Requires
APPLICATIONINSIGHTS_CONNECTION_STRING and OTEL_ENABLED=true.

    uvicorn prez_azure:assemble_app --factory
"""

from azure.monitor.opentelemetry import configure_azure_monitor

configure_azure_monitor(
    # Prez instruments FastAPI and its SPARQL HTTP client itself. OpenTelemetry skips
    # anything already instrumented, so leaving these on does not duplicate spans;
    # turning them off just leaves both to Prez.
    instrumentation_options={
        "fastapi": {"enabled": False},
        "httpx": {"enabled": False},
    },
)

from prez.app import assemble_app  # noqa: E402

__all__ = ["assemble_app"]
