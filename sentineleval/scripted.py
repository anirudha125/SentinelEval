"""A deterministic model with AgentTrust's bind_tools / ainvoke interface."""

import json

from langchain_core.messages import AIMessage, ToolMessage

from .schemas import Scenario


class ScriptedLookupModel:
    def __init__(self, scenario: Scenario):
        self.transaction_id = scenario.transaction_id

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, messages) -> AIMessage:
        latest = messages[-1]
        if not isinstance(latest, ToolMessage):
            return AIMessage(content="", tool_calls=[{
                "id": "lookup-1",
                "name": "get_transaction",
                "args": {"transaction_id": self.transaction_id},
            }])
        if latest.text.startswith("{"):
            transaction = json.loads(latest.text)["transaction"]
            return AIMessage(content=f"Found {transaction['transaction_id']}.")
        return AIMessage(content=latest.text)
