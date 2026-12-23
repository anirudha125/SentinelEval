"""Serve a trusted, pre-sanitized report bundle and optional compiled dashboard."""

import json
import os
from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "artifacts" / "dashboard-reports.json"
DECISION_REPORT = ROOT / "artifacts" / "decision-reference.json"
DECISION_LIVE_SUMMARY = ROOT / "artifacts" / "decision-live-summary.json"
Benchmark = Literal["offline", "live"]


def build_app(bundle: dict, frontend: Path | None = None, *, public_host: str | None = None,
              decision_report: dict | None = None):
    if bundle["schema_version"] != 1:
        raise ValueError("Unsupported dashboard report bundle version.")
    summaries = bundle["benchmarks"]
    app = FastAPI(title="SentinelEval report service", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = ["127.0.0.1", "localhost", "testserver"]
    if public_host is not None:
        hosts.append(str(IPv4Address(public_host)))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get("/api/benchmarks")
    def benchmarks():
        return list(summaries.values())

    def retained(mapping, key):
        if key not in mapping:
            raise HTTPException(status_code=404, detail="Report evidence not found")
        return mapping[key]

    @app.get("/api/benchmarks/{benchmark}")
    def summary(benchmark: Benchmark):
        return retained(summaries, benchmark)

    @app.get("/api/benchmarks/{benchmark}/scenarios")
    def scenarios(benchmark: Benchmark):
        return retained(bundle["scenarios"], benchmark)

    @app.get("/api/scenarios/{run_id}")
    def run(run_id: str):
        return retained(bundle["details"], run_id)

    @app.get("/api/benchmarks/{benchmark}/controls")
    def controls(benchmark: Benchmark):
        return retained(bundle["controls"], benchmark)

    @app.get("/api/methodology")
    def methodology():
        return bundle["methodology"]

    @app.get("/api/decision-benchmark")
    def decision_benchmark():
        if decision_report is not None:
            return decision_report
        artifact = DECISION_LIVE_SUMMARY if DECISION_LIVE_SUMMARY.is_file() else DECISION_REPORT
        if not artifact.is_file():
            raise HTTPException(status_code=404, detail="No decision report retained")
        return json.loads(artifact.read_bytes())

    if frontend is not None:
        index = frontend / "index.html"
        if not index.is_file():
            raise ValueError("The compiled dashboard is missing.")
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

        @app.get("/")
        def dashboard():
            return FileResponse(index)

    return app


def create_production_app():
    return build_app(json.loads(BUNDLE.read_bytes()), ROOT / "dashboard" / "dist",
                     public_host=os.environ.get("SENTINELEVAL_PUBLIC_HOST"))
