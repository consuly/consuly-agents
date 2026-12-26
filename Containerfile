FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM docker.io/library/node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS frontend
WORKDIR /src
RUN npm install --global --ignore-scripts pnpm@11.25.0
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM docker.io/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS backend
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/venv
WORKDIR /src
COPY backend/pyproject.toml backend/uv.lock backend/README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM docker.io/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS app
COPY --from=backend /app/venv /app/venv
COPY --from=frontend /src/build /app/ui
COPY LICENSE NOTICE /app/
ENV PATH=/app/venv/bin:$PATH PYTHONUNBUFFERED=1 CONSULY_STATIC_DIR=/app/ui
WORKDIR /app
# New volumes take over these owners. Only compose.sandbox.yaml uses them.
RUN install -d -o 10001 -g 10001 /run/consuly-packages /run/consuly-exit /var/cache/consuly-packages
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "--factory", "consuly.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

# Only for the packages of agent code: the same, with npm. See compose.sandbox.yaml.
FROM app AS downloader
USER root
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*
COPY --from=frontend /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
USER 10001:10001

# The last one is what a build without a target gives.
FROM app
