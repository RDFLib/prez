# Prez with the Azure Monitor OpenTelemetry distro

An alternative to the Collector route in [`../collector-azure-monitor.yaml`](../collector-azure-monitor.yaml). It sends telemetry straight from Prez to Application Insights, using Microsoft's [Azure Monitor OpenTelemetry distro](https://learn.microsoft.com/azure/azure-monitor/app/opentelemetry-enable?tabs=python). That adds features such as Live Metrics. The cost is a derived image to maintain.

`prez_azure.py` configures the distro, then imports Prez. Prez finds the distro's tracer, meter and logger providers already set, and uses them instead of creating its own. Prez's own image and code are unchanged.

Configuration:

- `APPLICATIONINSIGHTS_CONNECTION_STRING`: required.
- `OTEL_ENABLED=true`: set in the Dockerfile.
- Sampling: the distro defaults to rate-limited sampling of 5 traces per second. Set `OTEL_TRACES_SAMPLER=microsoft.fixed_percentage` with `OTEL_TRACES_SAMPLER_ARG=1.0` to keep every trace, or adjust `OTEL_TRACES_SAMPLER_ARG` for the rate-limited sampler.

The Prez image's entrypoint and other settings work as usual. Because this replaces the image's `CMD`, the `PROXY_HEADERS` and `FORWARDED_ALLOW_IPS` handling of the default command is not included. Add `--proxy-headers --forwarded-allow-ips=...` to the command if Prez runs behind a proxy.
