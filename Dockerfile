ARG PREZ_VERSION
ARG PYTHON_VERSION=3.13
ARG POETRY_VERSION=2.1.2
ARG ALPINE_VERSION=3.21
ARG VIRTUAL_ENV=/opt/venv

#
# Base stage: build the package
#
FROM python:${PYTHON_VERSION}-alpine${ALPINE_VERSION} AS base
ARG POETRY_VERSION
ARG VIRTUAL_ENV
ENV VIRTUAL_ENV=${VIRTUAL_ENV} \
    POETRY_VIRTUALENVS_CREATE=false \
    PATH=${VIRTUAL_ENV}/bin:/root/.local/bin:${PATH}

RUN apk add --no-cache pipx git

RUN pipx install poetry==${POETRY_VERSION} && pipx inject poetry poetry-plugin-export==1.9.0

WORKDIR /app
COPY . .

RUN poetry build && poetry export --only main --extras "server otel" --without-hashes -o /tmp/requirements.txt
RUN python3 -m venv --system-site-packages ${VIRTUAL_ENV}
RUN ${VIRTUAL_ENV}/bin/pip3 install --upgrade "pip>=26.2.2"
# Install the same coordinated SDK and instrumentation versions tested in CI.
# Telemetry stays off unless OTEL_ENABLED=true.
RUN ${VIRTUAL_ENV}/bin/pip3 install --no-cache-dir --no-deps -r /tmp/requirements.txt dist/*.whl && ${VIRTUAL_ENV}/bin/pip3 check


#
# Final runtime stage
#
FROM python:${PYTHON_VERSION}-alpine${ALPINE_VERSION} AS final

ARG PREZ_VERSION
ENV PREZ_VERSION=${PREZ_VERSION}
ARG VIRTUAL_ENV
ENV VIRTUAL_ENV=${VIRTUAL_ENV} \
    PATH=${VIRTUAL_ENV}/bin:/root/.local/bin:${PATH} \
    ROOT_PATH=''

COPY --from=base ${VIRTUAL_ENV} ${VIRTUAL_ENV}

RUN apk update && apk upgrade --no-cache
RUN /usr/local/bin/pip3 install --upgrade "pip>=26.2.2"

WORKDIR /app
COPY main.py pyproject.toml ./

# Add entrypoint script
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Create writable data dir
RUN mkdir -p /data

# Where Prez reads merged configuration from
ENV PREZ_REFERENCE_DATA_DIR=/data/reference_data

ENTRYPOINT ["/bin/sh", "/entrypoint.sh"]
CMD ["sh", "-c", "uvicorn prez.app:assemble_app --factory --host=${HOST:-0.0.0.0} --port=${PORT:-8000} $([ \"$(echo \"$PROXY_HEADERS\" | tr '[:upper:]' '[:lower:]')\" = \"true\" ] || [ \"$PROXY_HEADERS\" = \"1\" ] && echo \"--proxy-headers\") --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1} --root-path \"${ROOT_PATH}\""]
