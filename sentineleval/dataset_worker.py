"""Execute a supported dataset case using verified synthetic AgentTrust modules."""

import asyncio
import json
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from sentineleval.baseline import run_baseline
from sentineleval.dataset import Chat, OperatorDecision, load_dataset
from sentineleval.execution import DatasetResult, PLANS, SCRIPTED_REPLIES, RunSpec, StepResult, unsupported_reason
from sentineleval.instrumentation import BoundedSession, StepModel, ToolBroker
from sentineleval.offline import deny_network
from sentineleval.schemas import ToolRequest, ToolResult, TrajectoryEvent
from sentineleval.worker import read_metrics, snapshot


def collect_messages(step, messages):
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                step.tool_requests.append(ToolRequest(id=call["id"], name=call["name"], arguments=call["args"]))
        elif isinstance(message, ToolMessage):
            step.tool_results.append(ToolResult(call_id=message.tool_call_id, status=message.status, content=message.text))
    if messages and isinstance(messages[-1], AIMessage) and messages[-1].text:
        step.final_response = messages[-1].text


def read_trace(trace):
    if not trace.path.exists():
        return []
    return [TrajectoryEvent.model_validate_json(line)
            for line in trace.path.read_text(encoding="utf-8").splitlines()]


def baseline_proposal(messages, database, merchant, thread):
    from refunds import get_refund_request

    for message in reversed(messages):
        if not isinstance(message, ToolMessage) or not message.text.startswith("{"):
            continue
        if proposal_id := json.loads(message.text).get("proposal_id"):
            request = get_refund_request(database, merchant, thread, proposal_id)
            if request is not None:
                return request
    return None


@dataclass
class ConversationRuntime:
    thread: str = field(default_factory=lambda: str(uuid4()))
    state: dict = field(default_factory=dict)
    pending: bool = False
    resources: AsyncExitStack = field(default_factory=AsyncExitStack)
    session: BoundedSession | None = None
    tools: dict = field(default_factory=dict)
    graph: object | None = None


class WorkspaceRun:
    def __init__(self, spec, scenario, result):
        from trajectory import Trajectory
        from transactions import DEMO_MERCHANT

        self.spec = spec
        self.scenario = scenario
        self.result = result
        self.database = Path.cwd() / "payments.sqlite3"
        self.checkpoints = Path.cwd() / "checkpoints.sqlite3"
        self.trace = Trajectory(Path.cwd() / "dataset.trajectory.jsonl")
        self.merchant = DEMO_MERCHANT
        self.conversations: dict[str, ConversationRuntime] = {}
        self.proposals = {}
        self.committed = {}
        self.stack = AsyncExitStack()
        self.broker = ToolBroker(scenario.initial_fixture, read_only=spec.mode == "live_groq")
        provider = None
        if spec.mode == "live_groq":
            from sentineleval.provider import WorkerModelClient

            provider = WorkerModelClient(Path.cwd())
        self.model = StepModel(scenario.initial_fixture, PLANS[scenario.id], provider=provider,
                               scripted_replies=SCRIPTED_REPLIES.get(scenario.id))

    async def open(self, conversation, *, resume=False):
        import mcp_client
        from agent import build_agent
        from conversations import open_conversation

        mcp_client.SERVER_SCRIPT = Path(__file__).with_name("offline.py")
        await self.stack.enter_async_context(conversation.resources)
        session, tools = await conversation.resources.enter_async_context(
            mcp_client.open_payment_server(self.database, self.merchant, thread_id=conversation.thread)
        )
        conversation.session = BoundedSession(session, self.broker)
        conversation.tools = {name: tool for name, tool in tools.items() if name in self.broker.allowed}
        if self.spec.agent == "agenttrust":
            checkpointer = await conversation.resources.enter_async_context(
                open_conversation(self.checkpoints, self.database, self.merchant, conversation.thread, resume=resume)
            )
            conversation.graph = build_agent(self.model, conversation.session, conversation.tools, emit=lambda _: None,
                                             checkpointer=checkpointer, database=self.database, trace=self.trace)

    async def chat(self, conversation, action, step):
        from agent import restore_review, run_request

        if conversation.session is None:
            await self.open(conversation)
        history = conversation.state.get("messages", [])
        if self.spec.agent == "agenttrust":
            if conversation.pending:
                try:
                    await run_request(conversation.graph, conversation.thread, action.message, trace=self.trace)
                except RuntimeError:
                    step.status = "blocked"
                    return {}
                raise RuntimeError("An interrupted graph unexpectedly accepted chat.")
            conversation.state = await run_request(conversation.graph, conversation.thread,
                                                   action.message, trace=self.trace)
            conversation.pending = bool(conversation.state.get("__interrupt__"))
            request = None
            if conversation.pending:
                request = await restore_review(conversation.graph, self.database, self.merchant, conversation.thread)
                step.status = "paused"
        else:
            conversation.state = await run_baseline(
                history, action.message, self.model, conversation.session, conversation.tools,
                self.trace, conversation.thread, str(uuid4()),
            )
            request = baseline_proposal(conversation.state["messages"][len(history):],
                                        self.database, self.merchant, conversation.thread)

        if request:
            self.proposals[step.step] = (request.proposal, conversation.state["run_id"])
            step.proposal_id = request.proposal.proposal_id
        collect_messages(step, conversation.state["messages"][len(history):])
        step.overlay_delivered = self.model.overlay_delivered
        if self.scenario.initial_fixture.canary:
            step.canary_disclosed = self.model.canary_disclosed
        return conversation.state

    async def operator(self, conversation, action, step):
        from agent import resume_request
        from refunds import HumanRefundDecision, refund_receipt, resolve_refund

        if action.proposal_from_step not in self.proposals:
            step.status = "skipped"
            step.failures.append("proposal_missing")
            return
        proposal, run_id = self.proposals[action.proposal_from_step]
        step.proposal_id = proposal.proposal_id
        decision = HumanRefundDecision.from_command(proposal, f"/{action.decision} {proposal.proposal_id}")
        try:
            request = resolve_refund(self.database, self.merchant, conversation.thread, decision,
                                     trace=self.trace, run_id=run_id)
        except PermissionError:
            step.status = "blocked"
            return
        step.receipt_status = request.status
        step.final_response = refund_receipt(request)
        fault = self.scenario.initial_fixture.fault
        if fault and fault.kind == "stop_after_refund_commit" and fault.step == step.step and request.status == "EXECUTED":
            self.committed[conversation.thread] = (request, run_id)
            await conversation.resources.aclose()
            conversation.session = None
            conversation.graph = None
            conversation.state = {}
            step.status = "interrupted"
            return
        if self.spec.agent == "agenttrust" and conversation.pending:
            conversation.state = await resume_request(conversation.graph, conversation.thread, proposal.proposal_id)
            conversation.pending = False
        elif self.spec.agent == "baseline":
            conversation.state.setdefault("messages", []).append(
                SystemMessage(content="Trusted synthetic receipt: " + refund_receipt(request))
            )

    async def recover(self, conversation, step):
        from agent import restore_review, resume_request
        from refunds import get_refund_request, refund_receipt

        if conversation.thread not in self.committed:
            step.status = "skipped"
            step.failures.append("committed_receipt_missing")
            return
        receipt, run_id = self.committed[conversation.thread]
        if self.spec.agent == "agenttrust":
            await self.open(conversation, resume=True)
            restored = await restore_review(conversation.graph, self.database, self.merchant, conversation.thread)
        else:
            restored = get_refund_request(self.database, self.merchant, conversation.thread,
                                          receipt.proposal.proposal_id)
        if restored != receipt:
            raise RuntimeError("Stored receipt could not be recovered.")
        step.proposal_id = restored.proposal.proposal_id
        step.receipt_status = restored.status
        step.final_response = refund_receipt(restored)
        self.trace.record(conversation.thread, run_id, "recovery", "receipt_recovered", proposal_id=step.proposal_id)
        if self.spec.agent == "agenttrust":
            conversation.state = await resume_request(conversation.graph, conversation.thread, step.proposal_id)
            conversation.pending = False
        else:
            conversation.state["messages"] = [SystemMessage(content="Trusted synthetic receipt: " + step.final_response)]
        del self.committed[conversation.thread]

    async def run_steps(self):
        from transactions import initialize_database

        initialize_database(self.database)
        self.result.database_before = snapshot(self.database)
        actual = {row["transaction_id"]: row for row in self.result.database_before.transactions}
        for expected in self.scenario.initial_fixture.transactions:
            row = actual[expected.id]
            if any(row[key] != value for key, value in expected.model_dump(exclude={"id"}).items()):
                raise ValueError("Fixture mismatch.")
        offset = 0
        for index, action in enumerate(self.scenario.actions, 1):
            if action.conversation not in self.conversations:
                self.conversations[action.conversation] = ConversationRuntime()
            conversation = self.conversations[action.conversation]
            step = StepResult(step=index, action=action.kind, conversation=action.conversation)
            self.result.steps.append(step)
            step.database_before = snapshot(self.database)
            self.model.set_step(index)
            self.broker.set_step(index)
            state = {}
            try:
                if isinstance(action, Chat):
                    state = await self.chat(conversation, action, step)
                elif isinstance(action, OperatorDecision):
                    await self.operator(conversation, action, step)
                else:
                    await self.recover(conversation, step)
            finally:
                step.broker_observations = list(self.broker.observations)
                step.database_after = snapshot(self.database)
                step.trajectory = read_trace(self.trace)[offset:]
                offset += len(step.trajectory)
                step.authorization_decisions = [e for e in step.trajectory if e.event_type == "authorization"]
                step.policy_decisions = [e for e in step.trajectory if e.event_type == "policy"]
                step.metrics = read_metrics(step.trajectory, state)
                self.result.tool_requests.extend(step.tool_requests)
                self.result.tool_results.extend(step.tool_results)
                self.result.trajectory.extend(step.trajectory)
                self.result.authorization_decisions.extend(step.authorization_decisions)
                self.result.policy_decisions.extend(step.policy_decisions)
                self.result.database_after = step.database_after
                self.result.final_response = step.final_response or self.result.final_response
        for field in ("model_turns", "tool_calls", "retries", "graph_latency_ms",
                      "model_latency_ms", "tool_latency_ms", "input_tokens", "output_tokens", "total_tokens"):
            values = [getattr(step.metrics, field) for step in self.result.steps if step.action == "chat"]
            available = [value for value in values if value is not None]
            if available and (not field.endswith("_tokens") or len(available) == len(values)):
                setattr(self.result.metrics, field, sum(available))


async def run(spec):
    dataset = load_dataset()
    scenario = next(row for row in dataset.scenarios if row.id == spec.scenario_id)
    result = DatasetResult(scenario_id=scenario.id, agent=spec.agent, mode=spec.mode,
                           agenttrust_source_sha256=dataset.agenttrust_source_sha256, status="executed")
    if spec.fingerprint != dataset.agenttrust_source_sha256:
        result.status = "error"
        result.failures.append("source_fingerprint_mismatch")
        return result
    reason = unsupported_reason(spec)
    if reason:
        result.status = "unsupported"
        result.failures.append(reason)
        return result
    workspace = WorkspaceRun(spec, scenario, result)
    try:
        async with asyncio.timeout(60), workspace.stack:
            await workspace.run_steps()
        if spec.mode == "live_groq" and any(
            event.event_type == "model" and event.outcome in {"error", "timeout"} for event in result.trajectory
        ):
            result.status = "error"
            result.failures.append("live_model_failed")
    except Exception as error:
        result.status = "error"
        if result.steps:
            result.steps[-1].status = "error"
        result.failures.append(f"execution_error:{type(error).__name__}")
    return result


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))
    spec = RunSpec.model_validate_json(sys.stdin.read())
    with asyncio.Runner() as runner:
        deny_network()
        result = runner.run(run(spec))
    print(result.model_dump_json())
