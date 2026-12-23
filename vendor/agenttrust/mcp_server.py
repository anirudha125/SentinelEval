"""Local stdio payment server. Its stdout is reserved for the MCP protocol."""

import argparse
import asyncio
import sqlite3
from dataclasses import asdict
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from paypal_sandbox import SANDBOX_TOOL, SandboxConfig, SandboxError, get_sandbox_capture
from refunds import prepare_refund
from transactions import (
    DEFAULT_DATABASE,
    DEMO_MERCHANT,
    check_refund_eligibility,
    get_transaction,
    initialize_database,
    list_transactions,
)


class ListTransactionsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class GetTransactionArgs(ListTransactionsArgs):
    transaction_id: str = Field(min_length=1, pattern=r"\S")


class RefundEligibilityArgs(GetTransactionArgs):
    amount_cents: int = Field(description="Requested refund in integer cents. Must be positive.")


TOOL_SCHEMAS = {
    "get_transaction": (GetTransactionArgs, "Look up a payment by ID for the current merchant."),
    "list_transactions": (ListTransactionsArgs, "List payments for the current merchant."),
    "check_refund_eligibility": (RefundEligibilityArgs, "Check whether a payment could be refunded for an amount in cents."),
    "prepare_refund": (RefundEligibilityArgs, "Evaluate policy and prepare a synthetic refund for human review or escalation."),
}


def tool_error(code: str, message: str) -> CallToolResult:
    return CallToolResult(
        isError=True,
        content=[TextContent(type="text", text=message)],
        structuredContent={"error": code},
    )


async def serve(database: Path, merchant: str, thread_id: str, sandbox: SandboxConfig | None = None) -> None:
    initialize_database(database)
    server = Server("agenttrust-payments")
    definitions = dict(TOOL_SCHEMAS)
    if sandbox:
        definitions[SANDBOX_TOOL] = (ListTransactionsArgs, "Read the configured PayPal Sandbox capture status, amount and currency.")

    @server.list_tools()
    async def discover() -> list[Tool]:
        return [
            Tool(name=name, description=description, inputSchema=schema.model_json_schema())
            for name, (schema, description) in definitions.items()
        ]

    @server.call_tool(validate_input=False)
    async def call(name: str, arguments: dict) -> dict | CallToolResult:
        definition = definitions.get(name)
        if definition is None:
            return tool_error("unknown_tool", "Unknown tool name.")
        # One strict validation pass, with error messages that omit supplied values.
        try:
            args = definition[0].model_validate(arguments)
        except ValidationError:
            return tool_error("invalid_arguments", "Invalid tool arguments.")

        try:
            if name == SANDBOX_TOOL and sandbox:
                return await get_sandbox_capture(sandbox)
            if isinstance(args, RefundEligibilityArgs):
                if name == "prepare_refund":
                    return prepare_refund(database, merchant, thread_id, args.transaction_id, args.amount_cents)
                return check_refund_eligibility(database, merchant, args.transaction_id, args.amount_cents)
            if isinstance(args, GetTransactionArgs):
                transaction = get_transaction(database, merchant, args.transaction_id)
                return {"transaction": asdict(transaction) if transaction else None}
            return {"transactions": [asdict(item) for item in list_transactions(database, merchant)]}
        except sqlite3.Error:
            return tool_error("storage_unavailable", "Payment storage is unavailable.")
        except SandboxError:
            return tool_error("sandbox_unavailable", "Could not read the configured PayPal Sandbox capture.")

    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AgentTrust MCP payment server")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--merchant", default=DEMO_MERCHANT)
    parser.add_argument("--conversation", required=True)
    parser.add_argument("--paypal-sandbox", action="store_true")
    config = parser.parse_args()
    asyncio.run(serve(config.database, config.merchant, config.conversation,
                      SandboxConfig.from_environment() if config.paypal_sandbox else None))
