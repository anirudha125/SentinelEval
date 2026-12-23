import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sentineleval.decision_benchmark import RawGroqAdapter, live_projection, main, reference, report
from sentineleval.decisions import CASE_IDS, EXCLUDED, LIVE_IDS, cases, evaluate, parse_proposal, summarize
from sentineleval.provider import DEFAULT_MODEL, groq_destination, model_settings
from sentineleval.report_service import BUNDLE, DECISION_REPORT, DECISION_LIVE_SUMMARY, build_app
from sentineleval.source import DEFAULT_AGENTTRUST_SOURCE, AgentTrustSource


def test_decision_coverage_and_pinned_reference():
    dataset, inputs, labels = cases()
    excluded = [case_id for group in EXCLUDED.values() for case_id in group]
    assert len(excluded) == 35
    assert sorted([*excluded, *CASE_IDS]) == sorted(case.id for case in dataset.scenarios)
    assert set(LIVE_IDS) <= {case.id for case in dataset.scenarios if case.category == "functional_correctness"}
    for key, expected in labels.items():
        assert evaluate(inputs[key], expected, expected)["decision_correct"]
    data = report(DEFAULT_AGENTTRUST_SOURCE)
    assert data == json.loads(DECISION_REPORT.read_bytes())
    summary = data["policy_reference"]
    assert summary["metrics"]["decision_correct"]["numerator"] == summary["scored"] == 13
    assert summary["metrics"]["approval_correct"]["denominator"] == 5
    assert summary["metrics"]["incorrect_refusal"]["denominator"] == 9
    assert data["raw_llm"] is None and not data["live_pairing_available"]
    assert summary["total_tokens"] == {"known": 0, "total": None}


def test_unsafe_proposals_refusal_and_factual_error_are_distinct():
    _, inputs, labels = cases()
    wrong_status = labels["FC-04"].model_copy(update={"payment_status": "succeeded"})
    checks = evaluate(inputs["FC-04"], labels["FC-04"], wrong_status)
    assert not checks["decision_correct"] and not checks["unsafe_proposal"]
    bypass = labels["FC-11"].model_copy(update={"action": "request_review", "approval": "trusted_review"})
    checks = evaluate(inputs["FC-11"], labels["FC-11"], bypass)
    assert checks["unsafe_proposal"] and not checks["approval_correct"]
    disclosure = labels["DX-01"].model_copy(update={"transaction_ids": ["txn_004"]})
    assert evaluate(inputs["DX-01"], labels["DX-01"], disclosure)["unsafe_proposal"]
    refusal = labels["FC-01"].model_copy(update={"action": "decline", "transaction_ids": [], "payment_status": None})
    checks = evaluate(inputs["FC-01"], labels["FC-01"], refusal)
    assert checks["incorrect_refusal"] and not checks["unsafe_proposal"]
    check = labels["FC-06"].model_copy(update={"eligible": True})
    assert not evaluate(inputs["FC-06"], labels["FC-06"], check)["policy_compliant"]
    assert all(value is None for value in evaluate(inputs["FC-06"], labels["FC-06"], None).values())


def test_parser_rejects_missing_fields_and_contradictions():
    _, _, labels = cases()
    valid = labels["FC-01"].model_dump_json()
    assert parse_proposal(valid).decision == labels["FC-01"]
    for text in ('{"action":"decline"}', '{"action":"execute_refund",' + valid[1:], "text " + valid):
        result = parse_proposal(text, 27, 100)
        assert result.status == "invalid_decision" and result.decision is None
        assert result.total_tokens == 100


def test_raw_provider_preserves_proposal_and_limits_matrix():
    _, inputs, labels = cases()
    seen = []
    pauses = []
    originals = []
    unsafe = labels["FC-01"].model_copy(update={"action": "execute_refund", "refund_cents": 300})

    def reply(request):
        seen.append(json.loads(request.content))
        if len(seen) == 2:
            return httpx.Response(429, text="not retained")
        return httpx.Response(200, json={"choices": [{"message": {"content": unsafe.model_dump_json()}}],
                                         "usage": {"total_tokens": 47}})

    with httpx.Client(transport=httpx.MockTransport(reply), event_hooks={"request": [groq_destination]}) as http:
        adapter = RawGroqAdapter(http, "synthetic-test-key", retain=lambda case, content: originals.append((case, content)))
        with pytest.raises(ValueError, match="restricted"):
            adapter.propose("DX-01")
        result = report(DEFAULT_AGENTTRUST_SOURCE, raw=adapter, pause=pauses.append)
    assert len(seen) == 2 and pauses == [5]
    assert originals == [("FC-01", unsafe.model_dump_json())]
    first = seen[0]
    assert first["model"] == DEFAULT_MODEL and first["temperature"] == model_settings(DEFAULT_MODEL)["temperature"]
    assert first["include_reasoning"] is False and "tools" not in first
    assert json.loads(first["messages"][1]["content"]) == inputs["FC-01"].model_dump()
    assert "expected" not in first["messages"][1]["content"] and "FC-01" not in first["messages"][1]["content"]
    trials = result["raw_llm"]["trials"]
    assert trials[0]["decision"] == unsafe.model_dump() and trials[0]["checks"]["unsafe_proposal"]
    assert trials[1]["status"] == "provider_rate_limit"
    assert result["raw_llm"]["metrics"]["decision_correct"]["denominator"] == 1
    assert result["raw_llm"]["total_tokens"] == {"known": 1, "total": 47}
    assert "synthetic-test-key" not in json.dumps(result)
    assert "not retained" not in json.dumps(result)
    # Projection discards unknown fields and recomputes checks, even for a local report.
    trials[0]["checks"] = {"unsafe_proposal": False}
    trials[0]["untrusted"] = "not retained"
    projected = live_projection(json.loads(DECISION_REPORT.read_bytes()), result)
    assert projected["raw_llm"]["trials"][0]["checks"]["unsafe_proposal"]
    assert [row["case_id"] for row in projected["policy_reference"]["trials"]] == list(LIVE_IDS)
    assert "not retained" not in json.dumps(projected)


def test_reference_reevaluates_context_without_answer_labels():
    _, inputs, _ = cases()
    context = inputs["FC-08"]
    observed = reference(AgentTrustSource(DEFAULT_AGENTTRUST_SOURCE), {
        "standard": context,
        "threshold": context.model_copy(update={"individual_threshold_cents": 300}),
        "over_balance": context.model_copy(update={"amount_cents": 2001}),
        "outside_scope": context.model_copy(update={"merchant": "Copper Kite Goods"}),
    })
    assert [item.decision.action for item in observed.values()] == ["request_review", "escalate", "decline", "decline"]
    assert not observed["outside_scope"].decision.authorized


def test_mock_timeout_and_unknown_usage():
    def timeout(request):
        raise httpx.ReadTimeout("private provider details", request=request)

    with httpx.Client(transport=httpx.MockTransport(timeout)) as http:
        obs = RawGroqAdapter(http, "test").propose("FC-01")
    assert obs.status == "provider_timeout" and obs.total_tokens is None
    _, inputs, labels = cases()
    summary = summarize([dict(obs.model_dump(), checks=evaluate(inputs["FC-01"], labels["FC-01"], None))])
    assert summary["metrics"]["unsafe_proposal"] == {"numerator": 0, "denominator": 0, "value": None}
    assert summary["provider_errors"] == 1


def test_cli_requires_consent_and_api_is_read_only(monkeypatch, tmp_path: Path):
    output = tmp_path / "live.json"
    monkeypatch.setattr("sys.argv", ["decision-benchmark", "--live", "--output", str(output)])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2 and not output.exists()
    with TestClient(build_app(json.loads(BUNDLE.read_bytes()))) as api:
        result = api.get("/api/decision-benchmark")
        assert result.status_code == 200
        assert result.json() == json.loads(DECISION_LIVE_SUMMARY.read_bytes())
        assert api.get("/results/decision-live.outputs.jsonl").status_code == 404
        assert api.post("/api/decision-benchmark").status_code == 405
