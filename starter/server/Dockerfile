FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10001 app && \
    useradd --uid 10001 --gid app --create-home --shell /usr/sbin/nologin app && \
    pip install --no-cache-dir uv==0.6.14

WORKDIR /tmp/crapload-src
COPY pyproject.toml LICENSE README.md ./
COPY packages/crapload ./packages/crapload
COPY ops ./ops
RUN uv pip install --system --no-cache /tmp/crapload-src && \
    rm -rf /tmp/crapload-src

WORKDIR /app
COPY starter/pyproject.toml starter/VERSION ./
COPY starter/server ./server

RUN mkdir -p /app/data/logs /app/data/mediafiles /app/data/staticfiles && \
    chown -R app:app /app

USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8000"]
