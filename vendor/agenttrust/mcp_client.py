"""Start the local payment server and discover the permitted MCP tools."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Tool

from paypal_sandbox import SANDBOX_TOOL, SandboxConfig
from refund_policy import RefundPolicy
from transactions import DEFAULT_DATABASE, DEMO_MERCHANT


SERVER_SCRIPT = Path(__file__).with_name("mcp_server.py")
PERMITTED_TOOLS = frozenset({"get_transaction", "list_transactions", "check_refund_eligibility", "prepare_refund"})


@asynccontextmanager
async def open_payment_server(
    database: Path = DEFAULT_DATABASE, merchant: str = DEMO_MERCHANT, *, thread_id: str | None = None,
    timeout: float = 15, sandbox: SandboxConfig | None = None,
) -> AsyncIterator[tuple[ClientSession, dict[str, Tool]]]:
    permitted = PERMITTED_TOOLS | ({SANDBOX_TOOL} if sandbox else set())
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            str(SERVER_SCRIPT), "--database", str(database.resolve()), "--merchant", merchant,
            "--conversation", thread_id or str(uuid4()),
            *(["--paypal-sandbox"] if sandbox else []),
        ],
        # These are additions to the SDK's small platform allowlist, never a copy of os.environ.
        env={"PYTHONUTF8": "1", **RefundPolicy.from_environment().as_environment(),
             **(sandbox.subprocess_env() if sandbox else {})},
    )
    with open(os.devnull, "w") as stderr:
        async with stdio_client(params, errlog=stderr) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=timeout)) as session:
                async with asyncio.timeout(timeout):
                    await session.initialize()
                async with asyncio.timeout(timeout):
                    response = await session.list_tools()
                tools = {tool.name: tool for tool in response.tools if tool.name in permitted}
                if not PERMITTED_TOOLS <= tools.keys():
                    raise RuntimeError("The payment server did not advertise all required tools.")
                yield session, tools
