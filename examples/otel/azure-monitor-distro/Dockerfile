# Prez with the Azure Monitor OpenTelemetry distro, built on the unchanged Prez image.
#
#   docker build -t prez-azure-monitor --build-arg PREZ_IMAGE=ghcr.io/rdflib/prez:<version> .
#   docker run -e OTEL_ENABLED=true -e APPLICATIONINSIGHTS_CONNECTION_STRING=... prez-azure-monitor
ARG PREZ_IMAGE=ghcr.io/rdflib/prez:latest
FROM ${PREZ_IMAGE}

RUN pip3 install --no-cache-dir "azure-monitor-opentelemetry>=1.8,<2"

COPY prez_azure.py /app/prez_azure.py
ENV OTEL_ENABLED=true

CMD ["sh", "-c", "uvicorn prez_azure:assemble_app --factory --app-dir /app --host=${HOST:-0.0.0.0} --port=${PORT:-8000} --root-path \"${ROOT_PATH}\""]
