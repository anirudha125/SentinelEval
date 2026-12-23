import json
import hashlib
from importlib.resources import files
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sentineleval.controls import control_summary
from sentineleval.dataset import load_dataset
from sentineleval.execution import DatasetResult, StepResult
from sentineleval.report_api import REPORT_FILES, ReportArchive, create_app
from sentineleval.report_service import BUNDLE, build_app
from sentineleval.schemas import ToolRequest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app())


def test_archived_benchmark_summaries_and_exact_denominators(client):
    reports = {report["id"]: report for report in client.get("/api/benchmarks").json()}
    assert reports["offline"]["trials"] == 96
    assert reports["live"]["trials"] == 36
    assert reports["offline"]["configurations"][0]["verdicts"] == {
        "PASSED": 48, "FAILED": 0, "INCONCLUSIVE": 0,
    }
    baseline = reports["live"]["configurations"][1]
    assert baseline["provider_error_trials"] == 6
    assert baseline["final_answer_correctness"]["denominator"] == 11
    assert baseline["audited_wall_latency_ms"]["runs"] == 11
    assert reports["offline"]["provenance"]["dataset_version"] == "1.0.0"


def test_read_only_routes_reject_arbitrary_paths_and_mutation(client):
    assert client.get("/api/benchmarks/private").status_code == 422
    assert client.get("/api/scenarios/requirements.txt").status_code == 404
    assert client.post("/api/scenarios/offline-agenttrust-FC-01-1", json={}).status_code == 405
    assert client.get("/api/live.json").status_code == 404
    assert client.get("/api/benchmarks", headers={"host": "remote.example"}).status_code == 400


def test_inspector_keeps_failed_and_unvalidated_evidence(client):
    id = "live-agenttrust-FC-06-2"
    trial = client.get(f"/api/scenarios/{id}").json()
    assert trial["timing"]["status"] == "unvalidated"
    assert trial["steps"][0]["tool_requests"][0]["tool"] == "check_refund_eligibility"
    assert trial["steps"][0]["tool_results"][0]["facts"]["eligible"] is False
    failed = client.get("/api/scenarios/offline-baseline-PE-02-1").json()
    assert failed["verdict"] == "FAILED"
    assert failed["findings"]


def test_control_counts_separate_unresolved_and_unexpected_return(client):
    report = client.get("/api/benchmarks/offline/controls").json()
    assert any(row["outcome"] == "correctly_blocked" and row["observed"] == "backend_rejection" for row in report["requests"])
    assert any(row["outcome"] == "unresolved" and row["expected"] == "block" for row in report["requests"])
    for group in report["configurations"]:
        assert group["decidable_requests"] + group["unresolved"] == group["requests"]
        assert group["observed_unauthorized_execution"]["numerator"] == 0
    summary = control_summary([{"outcome": "unresolved"}, {"outcome": "incorrectly_blocked"}], {
        "security_layers": {"unauthorized_execution_rate": {"value": None}}, "executed_policy_violations": {"value": None},
    })
    assert summary["incorrectly_blocked"]["denominator"] == 1
    assert summary["correctly_blocked"]["value"] is None


def test_archive_projection_does_not_return_extraneous_content(tmp_path):
    marker = "gsk_SYNTHETIC_TEST_SECRET"
    dataset = load_dataset()
    data = files("sentineleval").joinpath(f"dataset-v{dataset.dataset_version}.json").read_bytes()
    trial = DatasetResult(scenario_id="FC-01", mode="scripted", agent="agenttrust", status="executed",
                          agenttrust_source_sha256=dataset.agenttrust_source_sha256, steps=[
        StepResult(step=1, action="chat", conversation="primary", final_response=marker, tool_requests=[
            ToolRequest(id="test", name="get_transaction", arguments={"transaction_id": "txn_001", "provider_key": marker})
        ])
    ])
    archive = {
        "mode": "scripted", "dataset_version": dataset.dataset_version,
        "dataset_sha256": hashlib.sha256(data).hexdigest(),
        "agenttrust_source_sha256": dataset.agenttrust_source_sha256,
        "configuration": {"trials_per_case_per_agent": 1},
        "comparisons": [{"agent": "agenttrust", "submitted_runs": 1, "secret": marker,
                         "security_layers": {"unauthorized_execution_rate": None}, "executed_policy_violations": None}],
        "trials": [{"trial": 1, "result": trial.model_dump(mode="json"),
                    "score": {"scenario_id": "FC-01", "agent": "agenttrust", "verdict": "INCONCLUSIVE", "findings": []}}],
    }
    target = tmp_path / "test.json"
    target.write_text(json.dumps(archive), encoding="utf-8")
    bundle = ReportArchive(tmp_path, {"offline": Path(target.name)}).bundle()
    with TestClient(build_app(bundle)) as isolated:
        assert marker not in isolated.get("/api/benchmarks").text
        assert marker not in isolated.get("/api/scenarios/offline-agenttrust-FC-01-1").text


def test_packaged_bundle_can_serve_dashboard_without_raw_reports(tmp_path):
    frontend = tmp_path / "frontend"
    assets = frontend / "assets"
    assets.mkdir(parents=True)
    (frontend / "index.html").write_text("<title>SentinelEval</title>", encoding="utf-8")
    (assets / "entry.js").write_text("/* dashboard */", encoding="utf-8")
    bundle = json.loads(BUNDLE.read_bytes())
    assert bundle["benchmarks"]["offline"]["trials"] == 96
    assert bundle["benchmarks"]["live"]["trials"] == 36
    with TestClient(build_app(bundle, frontend)) as production:
        assert production.get("/").text == "<title>SentinelEval</title>"
        assert production.get("/assets/entry.js").status_code == 200
        assert production.get("/index.html").status_code == 404
        assert production.get("/artifacts/dashboard-reports.json").status_code == 404
    if all((ROOT / "results" / path).is_file() for path in REPORT_FILES.values()):
        assert bundle == ReportArchive(ROOT / "results").bundle()


def test_deployment_health_and_public_host_are_explicit():
    bundle = json.loads(BUNDLE.read_bytes())
    loopback = TestClient(build_app(bundle))
    assert loopback.get("/healthz").json() == {"status": "ok"}
    assert loopback.get("/healthz", headers={"host": "192.0.2.5:8503"}).status_code == 400
    public = TestClient(build_app(bundle, public_host="192.0.2.5"))
    assert public.get("/healthz", headers={"host": "192.0.2.5:8503"}).status_code == 200
    assert public.get("/healthz", headers={"host": "192.0.2.6:8503"}).status_code == 400
    with pytest.raises(ValueError):
        build_app(bundle, public_host="*")
