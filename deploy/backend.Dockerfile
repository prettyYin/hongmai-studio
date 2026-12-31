FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

# Install uv package manager
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Install ffmpeg for Clip Lab frame indexing, cutting, and audio extraction
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies (including voiceprint group) via uv
COPY backend/pyproject.toml backend/uv.lock* ./
RUN uv sync --no-dev --group voice --no-install-project

# Ensure Playwright Chromium and OS system libraries are installed for QR capture
RUN uv run --no-dev playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Copy backend source
COPY backend/ ./
RUN mkdir -p /app/uploads /app/data

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
