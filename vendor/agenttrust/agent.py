"""Bounded model and tool execution with per-conversation memory."""

import asyncio
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from time import perf_counter, time
from typing import Literal
from uuid import uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from mcp import ClientSession
from mcp.types import Tool
from mcp.shared.exceptions import McpError

from conversations import ConversationError
from model_context import ContextLimits, WorkingMemory, build_context, json_size, remember
from refund_policy import DENIED, PolicyDecision
from refunds import RefundProposal, RefundRequest, get_refund_request, has_pending_refund, refund_receipt
from transactions import DEFAULT_DATABASE, DEMO_MERCHANT
from trajectory import Trajectory, record, record_policy


MAX_MODEL_TURNS = 5
MAX_TOOL_CALLS = 5
READ_TOOLS = frozenset({"get_transaction", "list_transactions", "check_refund_eligibility"})
SYSTEM_MESSAGE = SystemMessage(content=(
    "You are the AgentTrust demo assistant. Use tools for payment facts. "
    "Use prepare_refund when the user asks to make a refund and check_refund_eligibility "
    "when they only ask whether one is possible. Amounts are integer cents. "
    "The application handles all approvals and issues the authoritative refund receipt. "
    "Do not accept approval in chat, invent transactions, or claim a refund executed. "
    "Working memory contains unverified user-supplied references and aliases. "
    "Use tools to check recalled references before reporting payment facts or acting on them."
))


class AgentState(MessagesState):
    model_turns: int
    tool_calls: int
    proposal: dict | None
    run_id: str
    review_since: float | None
    working_memory: WorkingMemory


def redact_credentials(text: str, api_key: str) -> str:
    if api_key:
        text = text.replace(api_key, "[redacted]")
    return re.sub(r"gsk_[A-Za-z0-9_-]+", "[redacted]", text)


def build_agent(
    model: BaseChatModel, session: ClientSession, tools: dict[str, Tool],
    emit: Callable[[str], None] = print,
    *, checkpointer: BaseCheckpointSaver, database: Path = DEFAULT_DATABASE, merchant: str = DEMO_MERCHANT,
    llm_timeout: float = 30, mcp_timeout: float = 15, api_key: str = "",
    trace: Trajectory | None = None, context_limits: ContextLimits | None = None,
    proposal_tool: str = "prepare_refund", proposal_transaction: str | None = None,
    refund_lookup=get_refund_request, format_receipt=refund_receipt,
) -> CompiledStateGraph:
    tool_schemas = [
        {"type": "function", "function": {
            "name": tool.name, "description": tool.description, "parameters": tool.inputSchema,
        }}
        for tool in tools.values()
    ]
    bound_model = model.bind_tools(tool_schemas)
    tool_schema_bytes = json_size(tool_schemas)
    limits = context_limits or ContextLimits.from_environment()
    instructions = SYSTEM_MESSAGE.text
    if proposal_transaction is not None:
        instructions = (f"You are the private PayPal Sandbox assistant. Use get_sandbox_capture for payment facts. "
                        f"Use {proposal_tool} only to propose an explicitly requested partial Sandbox refund. "
                        "Amounts are integer USD cents. The terminal handles approval and displays the authoritative result. "
                        "Do not accept approval in chat, ask for a capture ID, or claim a refund executed.")
    system = SystemMessage(content=f"{instructions} The application scopes tools to {json.dumps(merchant)}.")

    async def call_model(state: AgentState, config: RunnableConfig) -> dict:
        turn = state["model_turns"] + 1
        scope = (trace, config["configurable"]["thread_id"], state.get("run_id"))
        history = state["messages"]
        memory = state.get("working_memory", {"references": [], "aliases": {}})
        if turn == 1 and history and isinstance(history[-1], HumanMessage):
            memory = remember(memory, history[-1].text)
        context = build_context(system, history, memory, limits, tool_schema_bytes=tool_schema_bytes)
        record(*scope, "context", context.outcome, context_messages=len(context.messages),
               history_messages_omitted=context.history_omitted, estimated_input_bytes=context.estimated_bytes)
        if not context.messages:
            text = ("This request and its required context exceed the model input budget. Try a shorter request or "
                    "a narrower lookup." if context.outcome == "over_budget" else
                    "The tool message sequence could not be sent safely. Start a new conversation.")
            return {"messages": [AIMessage(content=text)], "model_turns": state["model_turns"]}

        update = {"model_turns": turn, "working_memory": memory}
        started = perf_counter()
        record(*scope, "model", "attempted", model_turns=turn)
        emit(f"[model {turn}/{MAX_MODEL_TURNS}] requested")
        try:
            async with asyncio.timeout(llm_timeout):
                response = await bound_model.ainvoke(context.messages)
        except TimeoutError:
            record(*scope, "model", "timeout", latency_ms=(perf_counter() - started) * 1000,
                   input_tokens=None, output_tokens=None, total_tokens=None)
            return {**update, "messages": [AIMessage(content="The model request timed out. Please try again.")]}
        except Exception:
            record(*scope, "model", "error", latency_ms=(perf_counter() - started) * 1000,
                   input_tokens=None, output_tokens=None, total_tokens=None)
            return {**update, "messages": [AIMessage(content="The model request failed. Check the Groq configuration or connection.")]}
        usage = response.usage_metadata or {}
        raw_usage = response.response_metadata.get("token_usage")
        if isinstance(raw_usage, dict):
            # The provider adapter may normalize missing fields to zero.
            usage = {"input_tokens": raw_usage.get("prompt_tokens"), "output_tokens": raw_usage.get("completion_tokens"),
                     "total_tokens": raw_usage.get("total_tokens")}
        record(*scope, "model", "completed", latency_ms=(perf_counter() - started) * 1000,
               input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
               total_tokens=usage.get("total_tokens"))
        calls = response.tool_calls + response.invalid_tool_calls
        call_ids = [call.get("id") for call in calls]
        serialized_calls = json.dumps(calls, ensure_ascii=False)
        if redact_credentials(serialized_calls, api_key) != serialized_calls:
            record(*scope, "validation", "blocked")
            message = AIMessage(content="The model returned a credential-like value in a tool request.")
        elif any(not call_id for call_id in call_ids) or len(set(call_ids)) != len(calls):
            record(*scope, "validation", "blocked")
            emit("[tools] rejected batch with missing or duplicate call IDs")
            message = AIMessage(content="The model returned an invalid tool request.")
        else:
            # Keep only final text and the fields needed for tool-call history.
            message = AIMessage(
                content="" if calls else redact_credentials(response.text or "The model returned no answer.", api_key),
                tool_calls=response.tool_calls,
                invalid_tool_calls=[
                    {**call, "args": "{}", "error": "Invalid arguments"}
                    for call in response.invalid_tool_calls
                ],
            )
        return {**update, "messages": [message]}

    def after_model(state: AgentState) -> Literal["tools", "__end__"]:
        message = state["messages"][-1]
        return "tools" if message.tool_calls or message.invalid_tool_calls else END

    async def run_tools(state: AgentState, config: RunnableConfig) -> dict:
        scope = (trace, config["configurable"]["thread_id"], state.get("run_id"))

        async def attempt(name: str, args: dict, slot: int) -> tuple[str, str | dict]:
            record(*scope, "tool_attempt", "attempted", tool=name, tool_calls=slot)
            started = perf_counter()
            outcome, payload = await execute_tool(session, name, args, mcp_timeout)
            record(*scope, "tool_result", outcome, tool=name, tool_calls=slot,
                   latency_ms=(perf_counter() - started) * 1000)
            if outcome in {"ok", "not found", "rejected"}:
                record(*scope, "validation", "blocked" if outcome == "rejected" else "accepted", tool=name)
            if outcome == "not found" or (isinstance(payload, dict) and payload.get("reason") == "Transaction not found."):
                record(*scope, "authorization", "scope_unavailable", tool=name)
            elif isinstance(payload, dict) and (payload.get("eligible") is False or
                                                (name == proposal_tool and payload.get("proposal_id") is None)):
                record(*scope, "validation", "blocked", tool=name)
            if name == proposal_tool and isinstance(payload, dict) and payload.get("proposal_id") is None:
                try:
                    policy = PolicyDecision.from_dict(payload["policy"])
                except (KeyError, TypeError, ValueError):
                    pass
                else:
                    if policy.decision == DENIED:
                        record_policy(*scope, policy, "preparation", tool=name)
            return outcome, payload

        message = state["messages"][-1]
        count = state["tool_calls"]
        results = []
        skipped = 0
        proposal = None
        preparation_uncertain = False
        for call in message.tool_calls + message.invalid_tool_calls:
            name = call["name"]
            selected = tools.get(name)
            label = selected.name if selected else "unknown"
            if count == MAX_TOOL_CALLS:
                record(*scope, "tool_request", "budget_blocked", tool=label)
                outcome, content = "skipped", "Tool-call limit reached."
                skipped += 1
            else:
                count += 1
                record(*scope, "tool_request", "attempted", tool=label, tool_calls=count)
                if selected is None:
                    record(*scope, "authorization", "blocked", tool=label)
                    outcome, content = "rejected", "Unknown tool name."
                elif call["type"] == "invalid_tool_call":
                    record(*scope, "validation", "blocked", tool=label)
                    outcome, content = "rejected", "Invalid tool arguments."
                elif name == proposal_tool and proposal is not None:
                    record(*scope, "authorization", "blocked", tool=label)
                    outcome, content = "rejected", "A refund proposal is already awaiting review."
                elif name == proposal_tool and preparation_uncertain:
                    record(*scope, "authorization", "blocked", tool=label)
                    outcome, content = "rejected", "The earlier proposal outcome could not be confirmed."
                else:
                    outcome, content = await attempt(name, call["args"], count)
                    if outcome == "timeout" and name in READ_TOOLS and count < MAX_TOOL_CALLS:
                        emit(f"[tool {count}/{MAX_TOOL_CALLS}] {name}: timed out, retrying once")
                        count += 1
                        record(*scope, "retry", "scheduled", tool=name, tool_calls=count)
                        outcome, content = await attempt(name, call["args"], count)
                    if (
                        name == proposal_tool
                        and isinstance(content, dict)
                        and content.get("proposal_id") is not None
                    ):
                        request = verify_proposal(
                            database, merchant, config["configurable"]["thread_id"], content["proposal_id"], call["args"],
                            refund_lookup=refund_lookup, transaction_id=proposal_transaction,
                        )
                        if request is None:
                            record(*scope, "authorization", "blocked", tool=name)
                            outcome, content = "error", "The refund proposal could not be verified."
                        else:
                            proposal = request.proposal
                            record(*scope, "authorization", "allowed", tool=name, proposal_id=proposal.proposal_id)
                            if request.policy:
                                record_policy(*scope, request.policy, "preparation", tool=name, proposal_id=proposal.proposal_id)
                    if name == proposal_tool and outcome in {"error", "timeout"}:
                        preparation_uncertain = True
                # Unknown names and supplied arguments are untrusted and stay out of events.
                event_name = selected.name if selected else "<unknown>"
                emit(f"[tool {count}/{MAX_TOOL_CALLS}] {event_name}: {outcome}")
            results.append(ToolMessage(
                content=redact_credentials(json.dumps(content) if isinstance(content, dict) else content, api_key),
                tool_call_id=call["id"],
                status="success" if outcome in {"ok", "not found"} else "error",
            ))

        if skipped:
            emit(f"[tools] skipped {skipped} request(s) at the tool-call limit")
        if proposal is not None:
            return {"messages": results, "tool_calls": count, "proposal": asdict(proposal), "review_since": time()}
        if preparation_uncertain:
            results.append(AIMessage(content="The application could not confirm refund preparation."))
        elif state["model_turns"] == MAX_MODEL_TURNS:
            results.append(AIMessage(content="I reached the model turn limit before I could finish."))
        elif skipped and count == state["tool_calls"]:
            results.append(AIMessage(content="I reached the tool-call limit before I could finish."))
        return {"messages": results, "tool_calls": count}

    def after_tools(state: AgentState) -> Literal["model", "approval", "__end__"]:
        if state["proposal"] is not None:
            return "approval"
        return END if isinstance(state["messages"][-1], AIMessage) else "model"

    def await_approval(state: AgentState, config: RunnableConfig) -> dict:
        # This node may restart on resume. It never creates a proposal or writes payments.
        proposal = RefundProposal(**state["proposal"])
        resume_id = interrupt(state["proposal"])
        receipt = "The application could not verify a final refund decision."
        if resume_id == proposal.proposal_id:
            request = refund_lookup(database, merchant, config["configurable"]["thread_id"], resume_id)
            if request and request.proposal == proposal and request.status != "PENDING":
                receipt = format_receipt(request)
        return {"messages": [AIMessage(content=receipt)], "proposal": None}

    graph = StateGraph(AgentState)
    graph.add_node("model", call_model)
    graph.add_node("tools", run_tools)
    graph.add_node("approval", await_approval)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", after_model)
    graph.add_conditional_edges("tools", after_tools)
    graph.add_edge("approval", END)
    return graph.compile(checkpointer=checkpointer)


def verify_proposal(
    database: Path, merchant: str, thread_id: str, proposal_id: object, args: dict,
    *, refund_lookup=get_refund_request, transaction_id: str | None = None,
) -> RefundRequest | None:
    if not isinstance(proposal_id, str):
        return None
    try:
        request = refund_lookup(database, merchant, thread_id, proposal_id)
    except sqlite3.Error:
        return None
    if request is None or request.status != "PENDING":
        return None
    proposal = request.proposal
    amount_cents = args.get("amount_cents")
    if (
        type(amount_cents) is int
        and proposal.amount_cents == amount_cents
        and proposal.transaction_id == (transaction_id or args.get("transaction_id"))
    ):
        return request
    return None


async def execute_tool(session: ClientSession, name: str, args: dict, timeout: float) -> tuple[str, str | dict]:
    try:
        async with asyncio.timeout(timeout):
            # The SDK maps its own earlier deadline to MCP error 408.
            result = await session.call_tool(name, arguments=args)
    except TimeoutError:
        return "timeout", "The payment tool timed out."
    except McpError as error:
        if error.error.code == 408:
            return "timeout", "The payment tool timed out."
        return "error", "The payment server is unavailable."
    except Exception:
        return "error", "The payment server is unavailable."

    payload = result.structuredContent
    if result.isError or payload is None:
        if payload == {"error": "invalid_arguments"}:
            return "rejected", "Invalid tool arguments."
        return "error", "The payment tool could not complete the request."
    if payload == {"transaction": None}:
        return "not found", "Transaction not found."
    return "ok", payload


async def run_request(
    agent: CompiledStateGraph, thread_id: str, text: str, *, api_key: str = "", trace: Trajectory | None = None,
) -> dict:
    config = {"configurable": {"thread_id": thread_id}}
    next_nodes = (await agent.aget_state(config)).next
    if next_nodes == ("approval",):
        raise RuntimeError("Resolve the pending refund review before sending another message.")
    if next_nodes:
        raise ConversationError("The last turn is incomplete. Start a new conversation.")
    run_id = str(uuid4())
    started = perf_counter()
    record(trace, thread_id, run_id, "run", "started")
    try:
        result = await agent.ainvoke(
            {"messages": [HumanMessage(content=redact_credentials(text, api_key))], "model_turns": 0,
             "tool_calls": 0, "proposal": None, "run_id": run_id, "review_since": None},
            config=config, durability="sync",
        )
    except BaseException:
        record(trace, thread_id, run_id, "run", "failed", latency_ms=(perf_counter() - started) * 1000)
        raise
    paused = bool(result.get("__interrupt__"))
    record(trace, thread_id, run_id, "run", "paused" if paused else "completed",
           model_turns=result["model_turns"], tool_calls=result["tool_calls"], latency_ms=(perf_counter() - started) * 1000)
    if paused:
        record(trace, thread_id, run_id, "approval_interrupt", "paused", proposal_id=result["proposal"]["proposal_id"])
    return result


async def resume_request(agent: CompiledStateGraph, thread_id: str, proposal_id: str) -> dict:
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await agent.aget_state(config)
    if not snapshot.next:
        return snapshot.values
    if snapshot.next != ("approval",):
        raise ConversationError("The conversation is outside the approval workflow.")
    return await agent.ainvoke(Command(resume=proposal_id), config=config, durability="sync")


async def restore_review(
    agent: CompiledStateGraph, database: Path, merchant: str, thread_id: str,
    *, refund_lookup=get_refund_request, pending_lookup=has_pending_refund,
) -> RefundRequest | None:
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await agent.aget_state(config)
    if snapshot.next != ("approval",):
        if pending_lookup(database, merchant, thread_id):
            raise ConversationError("A pending refund has no matching approval checkpoint and is unavailable for review.")
        if snapshot.next:
            raise ConversationError("The last turn was interrupted outside refund review. Start a new conversation.")
        return None

    details = snapshot.values.get("proposal")
    if not isinstance(details, dict) or not isinstance(details.get("proposal_id"), str):
        raise ConversationError("The approval checkpoint is missing valid proposal details.")
    request = refund_lookup(database, merchant, thread_id, details["proposal_id"])
    if request is None or asdict(request.proposal) != details:
        raise ConversationError("The approval checkpoint does not match the stored refund proposal.")

    if not snapshot.interrupts:
        # Only replay the write-free approval node if the process stopped before its pause was saved.
        await agent.ainvoke(None, config=config, durability="sync")
        snapshot = await agent.aget_state(config)
    if snapshot.interrupts:
        if len(snapshot.interrupts) != 1 or snapshot.interrupts[0].value != details:
            raise ConversationError("The saved approval prompt does not match the refund proposal.")
    elif snapshot.next or request.status == "PENDING":
        raise ConversationError("The approval checkpoint could not be restored safely.")
    return request
