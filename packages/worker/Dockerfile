# Build context: repo root. docker build -f packages/worker/Dockerfile -t ctxflow-edge-worker .
# Run: docker run --rm -p 127.0.0.1:4319:4319 -e CTXFLOW_WORKER_USAGE_HOST=0.0.0.0 ... ctxflow-edge-worker usage
ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.5@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 /uv /usr/local/bin/uv
WORKDIR /opt/app
COPY pyproject.toml uv.lock ./
COPY packages ./packages
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN uv sync --frozen --no-dev --no-editable --package ctxflow-edge-worker --no-install-workspace \
 && uv pip install --python .venv --no-deps ./packages/semconv ./packages/otel ./packages/worker

FROM python:${PYTHON_VERSION}-slim
# OCI labels. VERSION and REVISION come from the release workflow (docker/metadata-action overrides them too).
ARG VERSION=0.2.0
ARG REVISION=unknown
LABEL org.opencontainers.image.title="ctxflow-edge-worker" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/OscarRoLlo/ctxflow-edge" \
      org.opencontainers.image.licenses="Apache-2.0"
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin ctxflow \
 && mkdir -p /var/lib/ctxflow && chown 10001 /var/lib/ctxflow
COPY --from=build /opt/app/.venv /opt/app/.venv
# /var/lib/ctxflow is writable by the worker user: mount a volume there to keep the observer state.
ENV PATH=/opt/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 OTEL_SERVICE_NAME=ctxflow-edge-worker \
    CTXFLOW_WORKER_OBSERVE_STATE_PATH=/var/lib/ctxflow/observe-state.sqlite
USER 10001
EXPOSE 4319
ENTRYPOINT ["ctxflow-edge-worker"]
CMD ["usage"]
