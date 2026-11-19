# syntax=docker/dockerfile:1.7
# AgentTrace backend image (M1 PR 3). One image, three commands:
#   API:       (default) uvicorn app.main:app --host 0.0.0.0 --port 8000
#   worker:    python -m app.worker_main
#   migrate:   alembic upgrade head
# Build context: the repository root (docker build -f backend/Dockerfile .). Development deployment only.
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# ---- dependencies: CPU-only PyTorch + the backend's pinned dependencies (no project code: cacheable layer) ----
FROM ${PYTHON_IMAGE} AS deps
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=0 PYTHONDONTWRITEBYTECODE=1
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
COPY backend/pyproject.toml backend/constraints.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    TORCH_VERSION="$(grep -E '^torch==' constraints.txt | cut -d= -f3)" && test -n "$TORCH_VERSION" && \
    pip install -c constraints.txt --index-url "$TORCH_INDEX_URL" --extra-index-url https://pypi.org/simple \
        "torch==${TORCH_VERSION}+cpu" && \
    python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" \
        > requirements.txt && \
    pip install -c constraints.txt -r requirements.txt && \
    if pip list --format=freeze | grep -iE '^nvidia-|^triton=='; then echo "CUDA packages installed" >&2; exit 1; fi && \
    # C++ headers and C++ test binaries: only for building or testing torch itself (~180 MB)
    rm -rf /opt/venv/lib/python3.12/site-packages/torch/include /opt/venv/lib/python3.12/site-packages/torch/test

# ---- retrieval models, downloaded once at build time (own layer: unaffected by code changes) ----
FROM deps AS models
ENV HF_HOME=/opt/hf
RUN python -c "from sentence_transformers import SentenceTransformer, CrossEncoder; \
SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2', device='cpu'); \
CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2', device='cpu')" && \
    rm -rf /opt/hf/xet /opt/hf/hub/.locks

# ---- runtime ----
FROM ${PYTHON_IMAGE} AS runtime
ARG GIT_COMMIT=unknown
LABEL org.opencontainers.image.title="agenttrace-backend" \
      org.opencontainers.image.description="AgentTrace API, worker and migrations (development deployment)" \
      org.opencontainers.image.revision="${GIT_COMMIT}"
RUN useradd --uid 10001 --user-group --create-home --home-dir /home/agenttrace --shell /usr/sbin/nologin agenttrace
COPY --from=deps /opt/venv /opt/venv
COPY --from=models /opt/hf /opt/hf
WORKDIR /app
COPY backend/alembic.ini backend/alembic.ini
COPY backend/alembic backend/alembic
COPY backend/app backend/app
COPY examples examples
COPY sdk sdk
COPY evals/datasets evals/datasets
RUN mkdir -p /app/evals/results /app/.cache /run/agenttrace && \
    chown agenttrace:agenttrace /app/evals/results /app/.cache /run/agenttrace
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app/backend:/app/examples:/app/sdk \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/opt/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    AGENTTRACE_AUTH_MODE=token \
    AGENTTRACE_WORKER_ENABLED=false \
    AGENTTRACE_GIT_COMMIT=${GIT_COMMIT}
# AGENTTRACE_AUTH_MODE=token: a container never runs the loopback-only mode, where every request would come from a
# container address. Every /api request needs a scoped API key (the web container's proxy holds one).
USER 10001:10001
WORKDIR /app/backend
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
