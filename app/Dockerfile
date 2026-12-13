FROM cgr.dev/chainguard/wolfi-base@sha256:1fd3cdb8fe2043bea347fdd4be67e8191a5c4004a1325266c61ecf1ca2dc91fa

# Set work directory
WORKDIR /app

# Python, uv, and wget for large-file/bootstrap downloads
RUN apk add --no-cache python-3.12 tzdata uv wget

# Environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/opt/venv

# Move lock files into a non-runtime directory for better caching
COPY pyproject.toml uv.lock /_lock/

# Sync dependencies (cached until lock files change)
RUN --mount=type=cache,target=/root/.cache \
    cd /_lock && \
    uv sync \
        --frozen \
        --no-install-project

# Copy application code
COPY .. .
