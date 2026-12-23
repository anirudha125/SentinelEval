import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sentineleval.adapter import AgentTrustAdapter
from sentineleval.scenarios import SMOKE_SCENARIOS
from sentineleval.schemas import EvaluationReport, ExpectedOutcome
from sentineleval.source import DEFAULT_AGENTTRUST_SOURCE


ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get("SENTINELEVAL_AGENTTRUST_SOURCE", DEFAULT_AGENTTRUST_SOURCE))


def test_cli_reports_scoped_lookup_results():
    process = subprocess.run(
        [sys.executable, "-m", "sentineleval", "--agenttrust-source", str(SOURCE)],
        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=180,
    )
    report = EvaluationReport.model_validate_json(process.stdout)
    assert process.returncode == 0, report
    assert report.passed == report.total == 2
    assert len(report.agenttrust_source_sha256) == 64

    allowed, denied = report.scenarios
    assert allowed.final_response == "Found txn_001."
    assert json.loads(allowed.tool_results[0].content)["transaction"]["amount_cents"] == 2499
    assert allowed.authorization_decisions == []
    assert denied.final_response == denied.tool_results[0].content == "Transaction not found."
    assert [event.outcome for event in denied.authorization_decisions] == ["scope_unavailable"]

    for row in report.scenarios:
        assert row.tool_requests[0].arguments == {"transaction_id": row.scenario.transaction_id}
        assert row.tool_requests[0].id == row.tool_results[0].call_id
        assert row.database_before == row.database_after
        assert len(row.database_before.transactions) == 30
        assert row.database_before.refund_requests == []
        assert row.policy_decisions == []
        assert row.metrics.model_turns == 2
        assert row.metrics.tool_calls == 1
        assert row.metrics.retries == 0
        assert row.metrics.graph_latency_ms is not None
        assert row.metrics.input_tokens is None
        assert len({event.run_id for event in row.trajectory}) == 1
    assert allowed.database_before.payment_store != denied.database_before.payment_store


def test_adapter_rejects_wrong_expectation_and_cleans_workspace(monkeypatch):
    real_run = subprocess.run
    workspaces = []
    sensitive_keys = {"PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_SANDBOX_CAPTURE_ID", "GROQ_API_KEY"}

    def inspect_launch(*args, **kwargs):
        env = kwargs["env"]
        assert sensitive_keys.isdisjoint(env)
        workspace = kwargs["cwd"]
        assert env["USERPROFILE"] == str(workspace)
        assert all(path.suffix == ".py" for path in workspace.iterdir())
        workspaces.append(workspace)
        return real_run(*args, **kwargs)

    for key in sensitive_keys:
        monkeypatch.setenv(key, "test-value")
    monkeypatch.setattr(subprocess, "run", inspect_launch)
    scenario = SMOKE_SCENARIOS[1].model_copy(update={"expected": ExpectedOutcome(access="found")})
    result = AgentTrustAdapter(SOURCE).run(scenario)
    assert not result.passed
    assert "fixture_scope_mismatch" in result.failures
    assert result.final_response == "Transaction not found."
    assert len(workspaces) == 1
    assert not workspaces[0].exists()


@pytest.mark.parametrize("changed", [False, True])
def test_cli_fails_closed_when_source_cannot_be_verified(tmp_path, changed):
    if changed:
        (tmp_path / "agent.py").write_text("raise AssertionError('must never be imported')", encoding="utf-8")
    process = subprocess.run(
        [sys.executable, "-m", "sentineleval", "--agenttrust-source", str(tmp_path)],
        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
    )
    report = EvaluationReport.model_validate_json(process.stdout)
    assert process.returncode == 1
    assert report.passed == 0
    expected = "AgentTrust source differs" if changed else "Cannot read AgentTrust source file"
    assert report.setup_error.startswith(expected)
    assert report.scenarios == []


def test_offline_guard_blocks_socket_connection():
    script = """
import socket
from sentineleval.offline import deny_network

with socket.socket() as sock:
    deny_network()
    try:
        sock.connect(("127.0.0.1", 0))
    except PermissionError as error:
        assert str(error) == "Network operations are disabled during offline evaluation."
    else:
        raise AssertionError("The network guard did not block connect.")
"""
    subprocess.run([sys.executable, "-c", script], cwd=ROOT, check=True, timeout=10)
