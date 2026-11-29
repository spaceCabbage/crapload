FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10001 app && \
    useradd --uid 10001 --gid app --create-home --shell /usr/sbin/nologin app && \
    pip install --no-cache-dir uv==0.6.14

WORKDIR /app
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev
COPY server ./server

RUN mkdir -p /app/data/logs /app/data/mediafiles /app/data/staticfiles && \
    chown -R app:app /app

USER app
EXPOSE 8000
