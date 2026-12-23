FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates redis-server \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts

RUN useradd --create-home --uid 10001 aigameria \
    && chown -R aigameria:aigameria /app

USER aigameria

# The platform sets $PORT (8080 on Cloud Run); the VPS Compose file pins 8095.
# scripts/start.sh starts the bundled loopback redis-server only when no
# external Redis is configured, then execs uvicorn exactly as before.
EXPOSE 8080

CMD ["sh", "/app/scripts/start.sh"]
