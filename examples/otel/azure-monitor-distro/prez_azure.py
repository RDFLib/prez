"""Run Prez with the Azure Monitor OpenTelemetry distro.

Configures the distro before Prez is imported, so Prez finds the distro's providers
and uses them rather than creating its own. Requires
APPLICATIONINSIGHTS_CONNECTION_STRING and OTEL_ENABLED=true.

Authenticates with a managed identity (Microsoft Entra ID), so this works when the
Application Insights resource has local (key-based) authentication disabled. The
connection string then only identifies the resource. Set AZURE_CLIENT_ID for a
user-assigned identity; leave it unset for a system-assigned one.

    uvicorn prez_azure:assemble_app --factory
"""

import os

from azure.identity import ManagedIdentityCredential, WorkloadIdentityCredential
from azure.monitor.opentelemetry import configure_azure_monitor

if os.environ.get("OTEL_ENABLED", "").lower() in {
    "true",
    "1",
    "yes",
    "on",
} and os.environ.get("OTEL_SDK_DISABLED", "").lower() not in {"true", "1", "yes", "on"}:
    configure_azure_monitor(
        credential=(
            WorkloadIdentityCredential()
            if os.environ.get("AZURE_FEDERATED_TOKEN_FILE")
            else ManagedIdentityCredential(client_id=os.environ.get("AZURE_CLIENT_ID"))
        ),
        # Only Prez should create HTTP spans: it strips URL queries and avoids
        # recording exception payloads before the distro's SDK sees them.
        instrumentation_options={
            "fastapi": {"enabled": False},
            "httpx": {"enabled": False},
        },
    )

from prez.app import assemble_app  # noqa: E402

__all__ = ["assemble_app"]
