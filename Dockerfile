# Read-only demo API: builds a synthetic demo workspace from the bundled sandbox fixture
# at startup and serves /v1 with the offline AI provider. No secrets are needed or read.
#
#   docker build -t tally-api .
#   docker run --rm -p 8000:8000 tally-api
#
# See docs/deploy.md.

FROM ghcr.io/astral-sh/uv:0.13.6 AS uv

FROM python:3.12-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY python/pyproject.toml python/uv.lock python/README.md python/LICENSE ./
RUN uv sync --locked --no-dev --no-install-project
COPY python/src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 tally
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TALLY_DEMO=1 \
    TALLY_READ_ONLY=1 \
    TALLY_AI=offline \
    PORT=8000
USER tally
WORKDIR /home/tally
EXPOSE 8000
# Shell form so $PORT (set by Railway and most hosts) is expanded.
CMD uvicorn tally.api.app:app_from_env --factory --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips='*'
