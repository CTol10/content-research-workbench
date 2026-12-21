# syntax=docker/dockerfile:1

FROM node:22-alpine AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.lock ./
RUN pip install -r requirements.lock \
    && python -m playwright install --with-deps chromium

RUN useradd --create-home --uid 10001 appuser
COPY . .
COPY --from=frontend /app/frontend/dist ./frontend/dist
RUN mkdir -p /app/output && chown -R appuser:appuser /app/output

USER appuser
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)"

CMD ["python", "-m", "workbench", "--host", "0.0.0.0", "--port", "8765", "--data", "/app/output/research-workbench"]
