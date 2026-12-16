# Prez with the Azure Monitor OpenTelemetry distro

An alternative to the Collector route in [`../collector-azure-monitor.yaml`](../collector-azure-monitor.yaml). It sends telemetry straight from Prez to Application Insights, using Microsoft's [Azure Monitor OpenTelemetry distro](https://learn.microsoft.com/azure/azure-monitor/app/opentelemetry-enable?tabs=python). Data goes into the classic Application Insights tables, and you get extras such as Live Metrics. The cost is a derived image to maintain.

`prez_azure.py` configures the distro, then imports Prez. Prez finds the distro's tracer, meter and logger providers already set, and uses them instead of creating its own. Prez's own image and code are unchanged.

## Authentication

The example authenticates with a **managed identity** (Microsoft Entra ID), so it works when the Application Insights resource has local (key-based) authentication disabled. It needs:

- A managed identity on the Container App, App Service or pod. For a user-assigned identity, set `AZURE_CLIENT_ID` to its client ID. For a system-assigned identity, leave `AZURE_CLIENT_ID` unset.
- The **Monitoring Metrics Publisher** role for that identity on the Application Insights resource.
- `APPLICATIONINSIGHTS_CONNECTION_STRING`. With Entra authentication it only identifies the resource and grants nothing, but keep it out of source control anyway.

To use the connection string's key instead, remove the `credential=` argument in `prez_azure.py`. That works only if local authentication is still enabled on the resource.

## Other configuration

- `OTEL_ENABLED=true`: set in the Dockerfile.
- Sampling: the distro defaults to rate-limited sampling of 5 traces per second. Set `OTEL_TRACES_SAMPLER=microsoft.fixed_percentage` with `OTEL_TRACES_SAMPLER_ARG=1.0` to keep every trace, or adjust `OTEL_TRACES_SAMPLER_ARG` for the rate-limited sampler.
- Outbound firewall: HTTPS to the ingestion endpoint in the connection string, such as `<region>.in.applicationinsights.azure.com`. The `AzureMonitor` service tag covers it. Managed-identity tokens come from the platform's local identity endpoint, which needs no firewall rule.

The Prez image's entrypoint and other settings work as usual. Because this replaces the image's `CMD`, the `PROXY_HEADERS` and `FORWARDED_ALLOW_IPS` handling of the default command is not included. Add `--proxy-headers --forwarded-allow-ips=...` to the command if Prez runs behind a proxy.
