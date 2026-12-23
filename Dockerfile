# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM node:22.20.0-bookworm-slim AS frontend
WORKDIR /build
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard/index.html dashboard/tsconfig.json dashboard/vite.config.ts ./
COPY dashboard/src/ ./src/
RUN npm run build

FROM python:3.12.11-slim-bookworm AS report-runtime
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements-report-runtime.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-report-runtime.txt && python -m pip check
RUN install -d -m 0755 /app/sentineleval /app/artifacts
COPY --chmod=0444 sentineleval/__init__.py sentineleval/report_service.py ./sentineleval/
COPY --chmod=0444 artifacts/dashboard-reports.json ./artifacts/dashboard-reports.json
COPY --chmod=0444 artifacts/decision-reference.json ./artifacts/decision-reference.json
COPY --chmod=0444 artifacts/decision-live-summary.json ./artifacts/decision-live-summary.json
COPY --from=frontend /build/dist/ ./dashboard/dist/
USER 10001:10001
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=4s --start-period=10s --retries=3 CMD ["python", "-c", "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8100/healthz', timeout=3).status == 200"]
CMD ["python", "-m", "uvicorn", "sentineleval.report_service:create_production_app", "--factory", "--host", "0.0.0.0", "--port", "8100"]
