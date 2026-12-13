FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PLANNER_ROOT=/app
WORKDIR /app

# dependencies first for layer caching
COPY pyproject.toml ./
COPY planner ./planner
RUN pip install ".[dev]"

COPY client ./client
RUN pip install ./client

COPY config ./config
COPY eval ./eval
COPY tests ./tests
COPY scripts ./scripts
RUN mkdir -p data/raw data/index reports

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://localhost:8000/healthz', timeout=4)" || exit 1
CMD ["planner", "serve", "--host", "0.0.0.0", "--port", "8000"]
