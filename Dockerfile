# The voice gateway. Cloud voice mode (ElevenLabs Scribe + Flash) needs ~70 MB RAM; add local voices with
#   docker build --build-arg LOCAL_VOICES=1 .   (Piper fallback, +130 MB image; Whisper downloads on first use)
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.5.31 /uv /usr/local/bin/uv
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends curl ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY alembic.ini ./
COPY alembic ./alembic
COPY data ./data
COPY scripts ./scripts
RUN uv sync --frozen --no-dev
ARG LOCAL_VOICES=0
RUN if [ "$LOCAL_VOICES" = 1 ]; then scripts/get_voices.sh; fi
RUN useradd -m app && mkdir -p /app/models/cache /data && chown -R app /app/models /data
USER app
ENV VOICE_MODELS=/app/models
EXPOSE 9092 8090
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8090/healthz')"
CMD ["/app/.venv/bin/voice-agent"]
