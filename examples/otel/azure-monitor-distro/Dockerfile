# Prez with the Azure Monitor OpenTelemetry distro, built on the unchanged Prez image.
#
#   docker build -t prez-azure-monitor --build-arg PREZ_IMAGE=ghcr.io/rdflib/prez:<version> .
#   Run on Azure with a managed identity, and APPLICATIONINSIGHTS_CONNECTION_STRING set.
ARG PREZ_IMAGE=ghcr.io/rdflib/prez:latest
FROM ${PREZ_IMAGE}

# Resolve OTLP with the distro's SDK pin. Otherwise pip can leave newer
# transport packages in the base image requiring an incompatible SDK.
RUN pip3 uninstall -y opentelemetry-exporter-otlp-proto-http opentelemetry-exporter-otlp-common opentelemetry-exporter-http-transport && \
    pip3 install --no-cache-dir "azure-monitor-opentelemetry>=1.8,<2" "azure-identity>=1.17,<2" "opentelemetry-exporter-otlp-proto-http>=1.39,<2" && \
    pip3 check

COPY prez_azure.py /app/prez_azure.py
ENV OTEL_ENABLED=true OTEL_PROPAGATORS=tracecontext UVICORN_ACCESS_LOG=false

CMD ["sh", "-c", "uvicorn prez_azure:assemble_app --factory --app-dir /app --host=${HOST:-0.0.0.0} --port=${PORT:-8000} --root-path \"${ROOT_PATH}\""]
