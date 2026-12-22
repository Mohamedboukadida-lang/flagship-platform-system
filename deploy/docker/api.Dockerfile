# One image, two commands: the API below, or `python -m lotse.worker` once the worker exists.
# Build from the repository root: docker build -f deploy/docker/api.Dockerfile .
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS build
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Dependencies first: this layer is reused until pyproject.toml or uv.lock changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
# The reranker model at its pinned revision, checked by sha256 (ADR 0010). Its own layer: reused
# until the manifest or the script changes. The API loads it only when LOTSE_RERANK_MODEL_DIR
# points at /app/models/rerank.
COPY deploy/models deploy/models
RUN python deploy/models/fetch.py deploy/models/rerank.json /app/models/rerank
COPY backend/src backend/src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/models /app/models
COPY backend/alembic.ini backend/alembic.ini
COPY backend/alembic backend/alembic
COPY backend/logging.json backend/logging.json
COPY prompts prompts
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# No usage telemetry from onnxruntime (lotse/llm/__init__.py sets it as well).
ENV ORT_DISABLE_TELEMETRY=1
USER 10001
EXPOSE 8000
CMD ["uvicorn", "lotse.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "25", "--log-config", "backend/logging.json"]
