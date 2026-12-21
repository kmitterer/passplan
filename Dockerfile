# syntax=docker/dockerfile:1
# One image recipe for every application (design.md §11): docker build --build-arg APP=<name>.
# The final image holds only that application's virtual environment and Python itself.

ARG PYTHON_IMAGE=python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f

FROM ${UV_IMAGE} AS uv

# ---------------------------------------------------------------- build: resolve and install
FROM ${PYTHON_IMAGE} AS build
ARG APP
RUN test -n "$APP" || (echo "Set --build-arg APP=<application>" >&2 && exit 1)
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY apps ./apps
# Only this application and its runtime dependencies, from the lockfile, not editable.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package "$APP" \
 && ln -s "$APP" /app/.venv/bin/app

# ---------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
ARG APP
LABEL org.opencontainers.image.title="passplan ${APP}" \
      org.opencontainers.image.source="https://github.com/kmitterer/passplan" \
      app.kubernetes.io/part-of="passplan" \
      app.kubernetes.io/name="${APP}"
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HTTP_PORT=8080
COPY --from=build --chown=0:0 /app/.venv /app/.venv
USER 10001:10001
WORKDIR /app
EXPOSE 8080
CMD ["/app/.venv/bin/app"]
