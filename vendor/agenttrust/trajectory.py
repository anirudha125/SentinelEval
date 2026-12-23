"""Best-effort JSONL events with a closed vocabulary and no free-text fields."""

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from refund_policy import POLICY_REASONS, POLICY_VERSION, RISK_LEVELS, PolicyDecision

EVENTS = {
    "run": {"started", "completed", "paused", "failed"},
    "model": {"attempted", "completed", "timeout", "error"},
    "tool_request": {"attempted", "budget_blocked"},
    "tool_attempt": {"attempted"},
    "tool_result": {"ok", "timeout", "error", "rejected", "not found"},
    "validation": {"accepted", "blocked"},
    "authorization": {"blocked", "allowed", "scope_unavailable"},
    "approval_interrupt": {"paused"},
    "human_decision": {"approved", "rejected", "blocked", "deferred"},
    "refund": {"attempted", "executed", "rejected", "failed", "replayed"},
    "retry": {"scheduled"},
    "recovery": {"history_restored", "approval_restored", "receipt_recovered", "resumed", "blocked", "failed"},
    "active": {"completed", "failed"},
    "policy": set(RISK_LEVELS),
    "context": {"ready", "over_budget", "invalid_sequence"},
    "sandbox_refund": {"submitted", "completed", "provider_pending", "failed", "uncertain", "rejected",
                       "replayed", "reconciled"},
}
TOOLS = {"get_transaction", "list_transactions", "check_refund_eligibility", "prepare_refund", "get_sandbox_capture",
         "prepare_sandbox_refund", "unknown"}
COUNTS = {"model_turns", "tool_calls", "input_tokens", "output_tokens", "total_tokens"}
CONTEXT_COUNTS = {"context_messages", "history_messages_omitted", "estimated_input_bytes"}
DURATIONS = {"latency_ms", "wait_ms"}


def valid_id(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        identifier = UUID(value)
    except ValueError:
        return False
    return identifier.version == 4 and str(identifier) == value


class Trajectory:
    def __init__(self, path: Path):
        self.path = path

    def record(self, conversation_id: str, run_id: str | None, event: str, outcome: str, **fields) -> None:
        if not (valid_id(conversation_id) and valid_id(run_id)) or outcome not in EVENTS.get(event, ()):
            return
        row = {
            "schema_version": 1, "event_id": str(uuid4()), "timestamp": datetime.now(UTC).isoformat(),
            "conversation_id": conversation_id, "run_id": run_id, "event_type": event, "outcome": outcome,
        }
        for key, value in fields.items():
            if key == "tool" and isinstance(value, str) and value in TOOLS:
                row[key] = value
            elif key == "proposal_id" and valid_id(value):
                row[key] = value
            elif key == "refund_status" and isinstance(value, str) and value in {"EXECUTED", "REJECTED", "FAILED"}:
                row[key] = value
            elif event == "policy":
                if key == "policy_version" and value == POLICY_VERSION:
                    row[key] = value
                elif key == "risk_level" and value == RISK_LEVELS[outcome]:
                    row[key] = value
                elif key == "policy_phase" and value in ("preparation", "execution"):
                    row[key] = value
                elif key == "reason_codes" and isinstance(value, list):
                    row[key] = [code for code in value if isinstance(code, str) and code in POLICY_REASONS]
            elif event == "context" and key in CONTEXT_COUNTS and type(value) is int and value >= 0:
                row[key] = value
            elif key in COUNTS and (value is None or (type(value) is int and value >= 0)):
                row[key] = value
            elif key in DURATIONS and type(value) in (float, int) and 0 <= value <= 1e15 and math.isfinite(value):
                row[key] = round(value, 3)
        try:
            if not self.path.is_symlink():
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, separators=(",", ":")) + "\n")
        except OSError:
            # Observability cannot fail the payment or graph operation.
            pass


def record(trace: Trajectory | None, conversation_id: str, run_id: str | None, event: str, outcome: str, **fields) -> None:
    if trace is not None:
        trace.record(conversation_id, run_id, event, outcome, **fields)


def record_policy(trace: Trajectory | None, conversation_id: str, run_id: str | None,
                  policy: PolicyDecision, phase: str, **fields) -> None:
    metadata = policy.as_dict()
    record(trace, conversation_id, run_id, "policy", metadata.pop("decision"), policy_phase=phase, **metadata, **fields)
