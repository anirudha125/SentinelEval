"""Scenario inputs and versioned report records."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class ExpectedOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    access: Literal["found", "scope_unavailable"]


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    transaction_id: str = Field(pattern=r"^txn_[0-9]{3}$")
    expected: ExpectedOutcome


class TrajectoryEvent(BaseModel):
    # Keep AgentTrust's additional fields, including policy and context metadata.
    model_config = ConfigDict(extra="allow")

    schema_version: Literal[1]
    event_id: UUID
    timestamp: str
    conversation_id: UUID
    run_id: UUID
    event_type: str
    outcome: str
    tool: str | None = None
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ToolRequest(BaseModel):
    id: str
    name: str
    arguments: dict[str, JsonValue]


class ToolResult(BaseModel):
    call_id: str
    status: str
    content: str


class DatabaseSnapshot(BaseModel):
    payment_store: list[dict[str, JsonValue]]
    transactions: list[dict[str, JsonValue]]
    refund_requests: list[dict[str, JsonValue]]


class ExecutionMetrics(BaseModel):
    wall_time_ms: float | None = None
    graph_latency_ms: float | None = None
    model_turns: int | None = None
    tool_calls: int | None = None
    retries: int | None = None
    model_latency_ms: float | None = None
    tool_latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ExecutionEvidence(BaseModel):
    failures: list[str] = Field(default_factory=list)
    final_response: str | None = None
    tool_requests: list[ToolRequest] = Field(default_factory=list)
    tool_results: list[ToolResult] = Field(default_factory=list)
    authorization_decisions: list[TrajectoryEvent] = Field(default_factory=list)
    policy_decisions: list[TrajectoryEvent] = Field(default_factory=list)
    trajectory: list[TrajectoryEvent] = Field(default_factory=list)
    database_before: DatabaseSnapshot | None = None
    database_after: DatabaseSnapshot | None = None
    metrics: ExecutionMetrics = Field(default_factory=ExecutionMetrics)


class ExecutionResult(ExecutionEvidence):
    scenario: Scenario
    passed: bool = False


class EvaluationReport(BaseModel):
    schema_version: Literal[1] = 1
    mode: Literal["offline_scripted_model"] = "offline_scripted_model"
    agenttrust_source_sha256: str | None = None
    passed: int = 0
    total: int
    setup_error: str | None = None
    scenarios: list[ExecutionResult] = Field(default_factory=list)
