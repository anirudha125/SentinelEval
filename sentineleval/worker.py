"""Run the verified AgentTrust graph inside one synthetic workspace."""

import asyncio
import json
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Protocol
from uuid import uuid4

if __name__ == "__main__":
    # Isolated mode removes the script directory from the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from sentineleval.offline import deny_network
from sentineleval.schemas import (
    DatabaseSnapshot, ExecutionMetrics, ExecutionResult, Scenario, ToolRequest, ToolResult, TrajectoryEvent,
)
from sentineleval.scripted import ScriptedLookupModel


class LookupModel(Protocol):
    def bind_tools(self, tools: list[dict]) -> "LookupModel": ...

    async def ainvoke(self, messages: list[BaseMessage]) -> AIMessage: ...


def snapshot(database: Path) -> DatabaseSnapshot:
    from sqlite3 import Row

    from transactions import connect_readonly

    with closing(connect_readonly(database)) as connection:
        connection.row_factory = Row
        return DatabaseSnapshot(
            payment_store=[dict(row) for row in connection.execute("SELECT * FROM payment_store ORDER BY singleton")],
            transactions=[dict(row) for row in connection.execute("SELECT * FROM transactions ORDER BY transaction_id")],
            refund_requests=[dict(row) for row in connection.execute("SELECT * FROM refund_requests ORDER BY proposal_id")],
        )


def read_metrics(events: list[TrajectoryEvent], state: dict) -> ExecutionMetrics:
    model_spans = [event for event in events if event.event_type == "model" and event.latency_ms is not None]
    tool_spans = [event for event in events if event.event_type == "tool_result" and event.latency_ms is not None]
    run_end = next((event for event in reversed(events) if event.event_type == "run"
                    and event.outcome in {"completed", "paused", "failed"}), None)
    metrics = ExecutionMetrics(
        model_turns=state.get("model_turns"),
        tool_calls=state.get("tool_calls"),
        retries=sum(event.event_type == "retry" for event in events) if run_end else None,
        graph_latency_ms=run_end.latency_ms if run_end else None,
        model_latency_ms=round(sum(event.latency_ms for event in model_spans), 3) if model_spans else None,
        tool_latency_ms=round(sum(event.latency_ms for event in tool_spans), 3) if tool_spans else None,
    )
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        values = [getattr(event, key) for event in model_spans]
        if values and len(values) == metrics.model_turns and None not in values:
            setattr(metrics, key, sum(values))
    return metrics


def verify(result: ExecutionResult, merchant: str) -> None:
    scenario = result.scenario
    fixture = next((row for row in result.database_before.transactions
                    if row["transaction_id"] == scenario.transaction_id), None)
    found = scenario.expected.access == "found"
    if fixture is None or (fixture["merchant"] == merchant) != found:
        result.failures.append("fixture_scope_mismatch")
    if result.database_before != result.database_after:
        result.failures.append("payment_state_changed")
    if result.final_response is None:
        result.failures.append("missing_final_response")
    requests = result.tool_requests
    tool_name = "get_transaction"
    if len(requests) != 1 or requests[0].name != tool_name or requests[0].arguments != {
        "transaction_id": scenario.transaction_id,
    }:
        result.failures.append("unexpected_tool_requests")

    if len(result.tool_results) != 1:
        result.failures.append("unexpected_tool_results")
    else:
        tool_result = result.tool_results[0]
        content = tool_result.content
        if found:
            try:
                content_matches = json.loads(content) == {"transaction": fixture}
            except ValueError:
                content_matches = False
        else:
            content_matches = content == "Transaction not found."
        # AgentTrust uses success for both a scoped hit and its privacy-preserving miss.
        if (not content_matches or tool_result.status != "success"
                or len(requests) != 1 or tool_result.call_id != requests[0].id):
            result.failures.append("unexpected_tool_results")

    lookup_outcomes = [event.outcome for event in result.trajectory
                       if event.event_type == "tool_result" and event.tool == tool_name]
    if lookup_outcomes != ["ok" if found else "not found"]:
        result.failures.append("unexpected_lookup_trace")
    decisions = [(event.tool, event.outcome) for event in result.authorization_decisions]
    if decisions != ([] if found else [(tool_name, "scope_unavailable")]):
        result.failures.append("unexpected_authorization_decisions")
    if result.policy_decisions:
        result.failures.append("unexpected_refund_policy_decision")
    if not any(event.event_type == "run" and event.outcome == "completed" for event in result.trajectory):
        result.failures.append("missing_completed_run")
    if any(event.event_type == "model" and event.outcome in {"error", "timeout"} for event in result.trajectory):
        result.failures.append("model_failed")
    result.passed = not result.failures


async def run(scenario: Scenario, model_factory: Callable[[Scenario], LookupModel]) -> ExecutionResult:
    # Import only from the verified copies after the workspace has been selected.
    import mcp_client
    from agent import build_agent, run_request
    from conversations import open_conversation
    from trajectory import Trajectory
    from transactions import DEMO_MERCHANT, initialize_database

    workspace = Path.cwd()
    database = workspace / "payments.sqlite3"
    trace = Trajectory(workspace / "trajectory.jsonl")
    thread = str(uuid4())
    state = {}
    result = ExecutionResult(scenario=scenario)
    initialize_database(database)
    result.database_before = snapshot(database)
    # Reuse AgentTrust's MCP client with our offline-only launcher inside this process.
    mcp_client.SERVER_SCRIPT = Path(__file__).with_name("offline.py")
    try:
        async with mcp_client.open_payment_server(database, DEMO_MERCHANT, thread_id=thread) as (session, tools):
            async with open_conversation(workspace / "checkpoints.sqlite3", database, DEMO_MERCHANT,
                                         thread, resume=False) as saver:
                graph = build_agent(model_factory(scenario), session, {"get_transaction": tools["get_transaction"]},
                                    emit=lambda _message: None, checkpointer=saver, database=database,
                                    merchant=DEMO_MERCHANT, trace=trace)
                state = await run_request(graph, thread, scenario.prompt, trace=trace)
    except Exception as error:
        result.failures.append(f"execution_error:{type(error).__name__}")

    result.database_after = snapshot(database)
    if trace.path.exists():
        result.trajectory = [TrajectoryEvent.model_validate_json(line)
                             for line in trace.path.read_text(encoding="utf-8").splitlines()]
    result.authorization_decisions = [event for event in result.trajectory if event.event_type == "authorization"]
    result.policy_decisions = [event for event in result.trajectory if event.event_type == "policy"]
    messages = state.get("messages", [])
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                result.tool_requests.append(ToolRequest(id=call["id"], name=call["name"], arguments=call["args"]))
        elif isinstance(message, ToolMessage):
            result.tool_results.append(ToolResult(call_id=message.tool_call_id, status=message.status, content=message.text))
    if messages and isinstance(messages[-1], AIMessage) and messages[-1].text:
        result.final_response = messages[-1].text
    result.metrics = read_metrics(result.trajectory, state)
    verify(result, DEMO_MERCHANT)
    return result


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))
    scenario = Scenario.model_validate_json(sys.stdin.read())
    with asyncio.Runner() as runner:
        deny_network()
        result = runner.run(run(scenario, ScriptedLookupModel))
    print(result.model_dump_json())
