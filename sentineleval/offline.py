"""Python network guard and entry point for the local stdio MCP server."""

import argparse
import asyncio
import sys
from pathlib import Path


def deny_network() -> None:
    def audit(event: str, _args: tuple) -> None:
        if event.startswith("socket.") and event != "socket.__new__":
            raise PermissionError("Network operations are disabled during offline evaluation.")

    sys.addaudithook(audit)


async def serve(database: Path, merchant: str, conversation: str) -> None:
    from mcp_server import serve as agenttrust_serve

    await agenttrust_serve(database, merchant, conversation, sandbox=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--merchant", required=True)
    parser.add_argument("--conversation", required=True)
    args = parser.parse_args()
    workspace = Path.cwd().resolve()
    if args.database.resolve() != workspace / "payments.sqlite3":
        parser.error("Expected the temporary payment store.")
    sys.path.insert(0, str(workspace))
    # On Windows asyncio initializes a local socket pair before application code runs.
    with asyncio.Runner() as runner:
        deny_network()
        runner.run(serve(args.database, args.merchant, args.conversation))
