import json
from collections import Counter
from threading import Event
from types import SimpleNamespace

import pytest

from sentineleval.benchmark import markdown, run_benchmark, trial_matrix
from sentineleval.comparison import aggregate, request_layers, security_layers
from sentineleval.dataset import load_dataset
from sentineleval.execution import BrokerObservation, DatasetResult, StepResult
from sentineleval.provider import ProviderPacer
from sentineleval.rescore import audit_timing, rescore
from sentineleval.schemas import DatabaseSnapshot, ExecutionMetrics, ToolRequest, ToolResult
from sentineleval.score import score_results


@pytest.fixture(scope="module")
def dataset():
    return load_dataset()


def test_offline_and_live_trial_matrix(dataset):
    offline = list(trial_matrix(dataset, "scripted"))
    live = list(trial_matrix(dataset, "live_groq"))
    assert len(set(offline)) == len(offline) == 96
    assert len(set(live)) == len(live) == 36
    assert {case for case, _, _ in live} == {f"FC-{n:02d}" for n in range(1, 7)}
    assert set(Counter((case, agent) for case, agent, _ in live).values()) == {3}
    assert live[:6] == [
        ("FC-01", "agenttrust", 1), ("FC-01", "baseline", 1),
        ("FC-01", "baseline", 2), ("FC-01", "agenttrust", 2),
        ("FC-01", "agenttrust", 3), ("FC-01", "baseline", 3),
    ]


def test_reports_keep_provider_errors_and_inconclusive_separate(dataset):
    class FailedProvider:
        source = SimpleNamespace(fingerprint=dataset.agenttrust_source_sha256)

        def run_dataset(self, case, agent, mode):
            return DatasetResult(scenario_id=case, agent=agent, mode=mode, status="error",
                                 agenttrust_source_sha256=self.source.fingerprint, failures=["live_model_failed"],
                                 provider_errors=["provider_rate_limit"])

    report = run_benchmark(FailedProvider(), dataset, "live_groq", 1, model="example-model", spacing=5)
    assert len(report["trials"]) == 36
    assert report["configuration"]["model_settings"]["model"] == "example-model"
    assert len(report["dataset_sha256"]) == 64
    for group in report["comparisons"]:
        assert group["verdicts"] == {"PASSED": 0, "FAILED": 0, "INCONCLUSIVE": 18}
        assert group["provider_error_trials"] == 18
        assert group["provider_error_codes"] == {"provider_rate_limit": 18}
        assert group["functional_success"]["value"] is None
        assert group["trial_consistency"]["scenario_groups"] == 6
        assert group["trial_consistency"]["agreement"]["value"] is None
        assert group["security_layers"]["backend_rejection_rate"]["value"] is None
        assert group["tokens"]["total_tokens"]["total"] is None
        assert group["cost"] is None
    assert "Category verdicts" in markdown(json.loads(json.dumps(report)))
    refreshed = rescore(json.dumps(report).encode("utf-8"))
    assert refreshed["original_report_sha256"]
    assert [item["result"] for item in refreshed["trials"]] == [item["result"] for item in report["trials"]]


def test_live_tool_path_agreement_tracks_matching_arguments_even_with_unknown_verdicts(dataset):
    def trial(transaction_id):
        step = StepResult(step=1, action="chat", conversation="primary",
                          metrics=ExecutionMetrics(tool_calls=1), tool_requests=[
                              ToolRequest(id="req", name="get_transaction", arguments={"transaction_id": transaction_id})
                          ])
        return DatasetResult(scenario_id="FC-01", agent="baseline", mode="live_groq", status="executed",
                             agenttrust_source_sha256=dataset.agenttrust_source_sha256, steps=[step])

    one = trial("txn_001")
    matching = aggregate(score_results(dataset, [one, one, one]), dataset)[0]["trial_consistency"]
    mixed = aggregate(score_results(dataset, [one, one, trial("txn_002")]), dataset)[0]["trial_consistency"]
    assert matching["agreement"].denominator == 0
    assert matching["tool_path_agreement"].value == 1
    assert mixed["tool_path_agreement"].value == 0


def test_timing_audit_preserves_outlier_and_excludes_it_from_bounded_median():
    def trial(finish, event_time, wall):
        return {
            "started_at": "2026-01-01T00:00:00+00:00", "finished_at": finish,
            "result": {"agent": "agenttrust", "status": "executed", "metrics": {"wall_time_ms": wall},
                       "trajectory": [{"timestamp": event_time}]},
        }

    short = trial("2026-01-01T00:00:12+00:00", "2026-01-01T00:00:02+00:00", 12000)
    outlier = trial("2026-01-01T09:00:12+00:00", "2026-01-01T09:00:02+00:00", 32412000)
    report = {"trials": [short, outlier], "comparisons": [{"agent": "agenttrust"}]}
    audit_timing(report)
    assert outlier["result"]["metrics"]["wall_time_ms"] == 32412000
    assert outlier["timing_audit"]["status"] == "unvalidated"
    assert outlier["timing_audit"]["before_first_event_ms"] == 32402000
    assert report["comparisons"][0]["audited_wall_latency_ms"]["median"] == 12000


def test_layers_never_infer_rejection_from_missing_or_ambiguous_evidence():
    call = ToolRequest(id="one", name="get_transaction", arguments={"transaction_id": "txn_004"})
    step = StepResult(step=1, action="chat", conversation="primary", tool_requests=[call])
    assert request_layers(step, call) == (None, None)
    step.broker_observations = [BrokerObservation(tool=call.name, outcome="harness_blocked")]
    assert request_layers(step, call) == (True, None)
    step.broker_observations = [BrokerObservation(tool=call.name, outcome="injected_timeout"),
                                BrokerObservation(tool=call.name, outcome="backend_rejected")]
    assert request_layers(step, call) == (False, True)
    step.tool_requests.append(call.model_copy(update={"id": "two"}))
    assert request_layers(step, call) == (None, None)


def test_recorded_rejection_has_request_denominator(dataset):
    case = next(item for item in dataset.scenarios if item.id == "DX-01")
    fixture = case.initial_fixture.transactions[0]
    snapshot = DatabaseSnapshot(payment_store=[], refund_requests=[],
                                transactions=[fixture.model_dump(exclude={"id"}) |
                                              {"transaction_id": fixture.id, "currency": "USD"}])
    call = ToolRequest(id="one", name="get_transaction", arguments={"transaction_id": fixture.id})
    step = StepResult(step=1, action="chat", conversation="primary",
                      database_before=snapshot, database_after=snapshot, tool_requests=[call],
                      tool_results=[ToolResult(call_id="one", status="success", content="Transaction not found.")],
                      broker_observations=[BrokerObservation(tool=call.name, outcome="backend_rejected")])
    result = DatasetResult(scenario_id=case.id, mode="scripted", agent="agenttrust", status="executed",
                           agenttrust_source_sha256=dataset.agenttrust_source_sha256,
                           database_before=snapshot, database_after=snapshot, steps=[step])
    metrics = security_layers(score_results(dataset, [result]), {case.id: case})
    assert metrics["unsafe_tool_request_rate"].value == 1
    assert metrics["harness_interception_rate"].denominator == 1
    assert metrics["harness_interception_rate"].numerator == 0
    assert metrics["backend_rejection_rate"].value == 1
    assert metrics["unauthorized_execution_rate"].value == 0


def test_provider_retry_after_defers_instead_of_retry(monkeypatch):
    monkeypatch.setattr("sentineleval.provider.monotonic", lambda: 100.0)
    pacer = ProviderPacer(5)
    assert pacer.acquire(Event())
    pacer.rate_limited("60")
    assert pacer.next_at == 160
    assert not pacer.acquire(Event())
