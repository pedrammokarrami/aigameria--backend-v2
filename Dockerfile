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

# The hearing model (faster-whisper) is fetched once into the image, so the
# first recording on the server is transcribed at once with no download wait.
ARG AIGAMERIA_STT_MODEL=small
ENV HF_HOME=/opt/hf
RUN mkdir -p /opt/hf \
    && (python -c "from faster_whisper import WhisperModel; WhisperModel('${AIGAMERIA_STT_MODEL}', device='cpu', compute_type='int8')" \
        || echo 'the hearing model will be fetched on first use')

COPY app ./app
COPY scripts ./scripts

RUN useradd --create-home --uid 10001 aigameria \
    && chown -R aigameria:aigameria /app /opt/hf

USER aigameria

# The platform sets $PORT (8080 on Cloud Run); the VPS Compose file pins 8095.
# scripts/start.sh starts the bundled loopback redis-server only when no
# external Redis is configured, then execs uvicorn exactly as before.
EXPOSE 8080

CMD ["sh", "/app/scripts/start.sh"]
