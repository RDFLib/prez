# Prez with the Azure Monitor OpenTelemetry distro

An alternative to the Collector route in [`../collector-azure-monitor.yaml`](../collector-azure-monitor.yaml). It sends telemetry straight from Prez to Application Insights, using Microsoft's [Azure Monitor OpenTelemetry distro](https://learn.microsoft.com/azure/azure-monitor/app/opentelemetry-enable?tabs=python). Data goes into the classic Application Insights tables, and you get extras such as Live Metrics. The cost is a derived image to maintain.

`prez_azure.py` configures the distro, then imports Prez. Prez finds the distro's tracer, meter and logger providers already set, and uses them instead of creating its own. Prez's own image and code are unchanged.

## Authentication

The example authenticates with a **managed identity** (Microsoft Entra ID), so it works when the Application Insights resource has local (key-based) authentication disabled. It needs:

- A managed identity on the Container App or App Service. For a user-assigned identity, set `AZURE_CLIENT_ID` to its client ID. For a system-assigned identity, leave `AZURE_CLIENT_ID` unset.
- On AKS using Entra Workload ID instead, federate the Kubernetes service account and enable workload identity injection. With `AZURE_FEDERATED_TOKEN_FILE`, `AZURE_CLIENT_ID` and `AZURE_TENANT_ID` injected, the example uses `WorkloadIdentityCredential`. Allow HTTPS to the Entra token endpoint.
- The **Monitoring Metrics Publisher** role for that identity on the Application Insights resource.
- `APPLICATIONINSIGHTS_CONNECTION_STRING`. If local authentication is disabled, it only identifies the resource. Keep it out of source control; otherwise the instrumentation key can allow ingestion.

To use the connection string's key instead, remove the `credential=` argument in `prez_azure.py`. That works only if local authentication is still enabled on the resource.

## Other configuration

- `OTEL_ENABLED=true`: set in the Dockerfile.
- Sampling: the distro defaults to rate-limited sampling of 5 traces per second. Set `OTEL_TRACES_SAMPLER=microsoft.fixed_percentage` with `OTEL_TRACES_SAMPLER_ARG=1.0` to keep every trace, or adjust `OTEL_TRACES_SAMPLER_ARG` for the rate-limited sampler.
- Outbound firewall: HTTPS to the ingestion endpoint in the connection string, such as `<region>.in.applicationinsights.azure.com`. The `AzureMonitor` service tag covers it. Managed identity on App Service or Container Apps uses the platform's local identity endpoint. This does not apply to federated workload identity.

The Prez image's entrypoint and other settings work as usual. Because this replaces the image's `CMD`, the `PROXY_HEADERS` and `FORWARDED_ALLOW_IPS` handling of the default command is not included. Add `--proxy-headers --forwarded-allow-ips=...` to the command if Prez runs behind a proxy.
