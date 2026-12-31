ARG PYTHON_TAG=3.14-slim

# Build stage
FROM python:${PYTHON_TAG} AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install dependencies in a virtual environment
COPY requirements.txt .
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: -r requirements.txt

# Runtime stage
FROM python:${PYTHON_TAG}

ARG PYTHON_TAG
ARG REVISION=unknown

LABEL org.opencontainers.image.title="prometheus-helper" \
      org.opencontainers.image.description="Prometheus health checker" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.vendor="wlanboy" \
      org.opencontainers.image.source="https://github.com/wlanboy/prometheus_helper" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.base.name="python:${PYTHON_TAG}"

# Verhindert, dass Python .pyc Dateien schreibt und sorgt für sofortige Log-Ausgabe
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"

# Create non-root user
RUN groupadd -r -g 1000 appuser && useradd -r -u 1000 -g appuser appuser

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /opt/venv /opt/venv

# Copy application files
COPY main.py server.py spring-client.py checks.py cli.py client.py collect.py models.py queries.py report.py llms.txt /app/

# Use non-root user
USER appuser

EXPOSE 9877

# Konfiguration per Environment (PROMETHEUS_URL, ...), weitere Optionen als Argumente an docker run anhängen.
# spring-client.py: docker run --entrypoint python <image> spring-client.py <url>
ENTRYPOINT ["python", "server.py"]
