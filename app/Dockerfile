FROM cgr.dev/chainguard/wolfi-base@sha256:1fd3cdb8fe2043bea347fdd4be67e8191a5c4004a1325266c61ecf1ca2dc91fa

LABEL org.opencontainers.image.source="https://github.com/sarhatabaot/CAST" \
      org.opencontainers.image.description="CAST, the LAST transient scanning app"

# Set work directory
WORKDIR /app

# Python, uv, and wget for large-file/bootstrap downloads
RUN apk add --no-cache python-3.12 tzdata uv wget

# Environment variables. The image is complete: `uv run` only runs from /opt/venv,
# never syncs it (no network, no writes), and leaves out the dev dependencies.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_NO_SYNC=1 \
    UV_NO_DEV=1 \
    UV_FROZEN=1 \
    PATH="/opt/venv/bin:$PATH"

# Move lock files into a non-runtime directory for better caching
COPY pyproject.toml uv.lock /_lock/

# Sync dependencies (cached until lock files change)
RUN --mount=type=cache,target=/root/.cache \
    cd /_lock && \
    uv sync \
        --frozen \
        --no-dev \
        --no-install-project

# Copy application code
COPY . .

# Static files are part of the image; whitenoise serves them. Settings need these two to load.
RUN SECRET_KEY=collectstatic ALLOWED_HOSTS=localhost uv run manage.py collectstatic --noinput

CMD ["uv", "run", "gunicorn", "tom_settings.wsgi:application", "-b", "0.0.0.0:8000", \
     "--worker-class", "gthread", "-w", "8", "--threads", "8", "--timeout", "120", \
     "--graceful-timeout", "30", "--access-logfile", "-", "--error-logfile", "-"]
