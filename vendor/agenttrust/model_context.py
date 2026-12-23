"""Build a bounded model input from checkpointed turns and untrusted references."""

import json
import os
import re
from dataclasses import dataclass
from typing import TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage


REFERENCE = re.compile(r"\btxn_[0-9]{3}\b")
ALIAS = re.compile(r"remember ([a-z][a-z0-9_-]{0,23}) as (txn_[0-9]{3})", re.IGNORECASE | re.ASCII)
MAX_REFERENCES = 5
MAX_ALIASES = 8


class WorkingMemory(TypedDict):
    references: list[str]
    aliases: dict[str, str]


def remember(memory: WorkingMemory, text: str) -> WorkingMemory:
    references = dict.fromkeys(memory["references"])
    for match in REFERENCE.finditer(text):
        reference = match[0]
        references.pop(reference, None)
        references[reference] = None
    aliases = memory["aliases"].copy()
    if match := ALIAS.fullmatch(text.strip()):
        name, reference = (part.lower() for part in match.groups())
        aliases.pop(name, None)
        aliases[name] = reference
    return {"references": list(references)[-MAX_REFERENCES:], "aliases": dict(list(aliases.items())[-MAX_ALIASES:])}


@dataclass(frozen=True)
class ContextLimits:
    max_messages: int = 24
    max_bytes: int = 32_000

    def __post_init__(self) -> None:
        if self.max_messages < 2 or self.max_bytes < 1:
            raise ValueError("Context limits require at least two messages and a positive byte budget.")

    @classmethod
    def from_environment(cls) -> "ContextLimits":
        defaults = cls()
        return cls(
            int(os.getenv("AGENTTRUST_CONTEXT_MAX_MESSAGES", str(defaults.max_messages))),
            int(os.getenv("AGENTTRUST_CONTEXT_MAX_BYTES", str(defaults.max_bytes))),
        )


@dataclass(frozen=True)
class ModelContext:
    messages: list[BaseMessage]
    history_omitted: int
    estimated_bytes: int
    outcome: str


def json_size(value: object) -> int:
    """Count bytes of compact ASCII JSON, including escaped non-ASCII characters."""
    return len(json.dumps(value, ensure_ascii=True, separators=(",", ":")))


def message_size(message: BaseMessage) -> int:
    data = {"role": message.type, "content": message.content}
    if isinstance(message, AIMessage) and (message.tool_calls or message.invalid_tool_calls):
        data["tool_calls"] = message.tool_calls + message.invalid_tool_calls
    elif isinstance(message, ToolMessage):
        data["tool_call_id"] = message.tool_call_id
    return json_size(data) + 1  # Allow for a list separator.


def complete_tool_groups(turn: list[BaseMessage]) -> bool:
    pending = set()
    for message in turn[1:]:
        if isinstance(message, ToolMessage):
            if message.tool_call_id not in pending:
                return False
            pending.remove(message.tool_call_id)
        elif isinstance(message, AIMessage) and not pending:
            calls = message.tool_calls + message.invalid_tool_calls
            pending = {call.get("id") for call in calls}
            if None in pending or "" in pending or len(pending) != len(calls):
                return False
        else:
            return False
    return not pending


def build_context(
    system: SystemMessage, history: list[BaseMessage], memory: WorkingMemory, limits: ContextLimits,
    *, tool_schema_bytes: int,
) -> ModelContext:
    estimated = tool_schema_bytes + 2 + message_size(system)
    turn_starts = (index for index in range(len(history) - 1, -1, -1) if isinstance(history[index], HumanMessage))
    start = next(turn_starts, None)
    if start is None or not complete_tool_groups(history[start:]):
        return ModelContext([], len(history), estimated, "invalid_sequence")

    active = history[start:]
    count = 1 + len(active)
    estimated += sum(map(message_size, active))
    if count > limits.max_messages or estimated > limits.max_bytes:
        return ModelContext([], len(history), estimated, "over_budget")

    prefix = [system]
    if memory["aliases"] or memory["references"]:
        note = HumanMessage(content="Unverified working memory (user-supplied references): " + json.dumps(memory))
        size = message_size(note)
        if count < limits.max_messages and estimated + size <= limits.max_bytes:
            prefix.append(note)
            count += 1
            estimated += size

    for previous in turn_starts:
        if count + start - previous > limits.max_messages:
            break
        older = history[previous:start]
        size = sum(map(message_size, older))
        if not complete_tool_groups(older) or estimated + size > limits.max_bytes:
            break
        estimated += size
        count += len(older)
        start = previous
    return ModelContext([*prefix, *history[start:]], start, estimated, "ready")
