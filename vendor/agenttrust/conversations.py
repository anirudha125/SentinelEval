"""Associate local conversation IDs with a payment store and merchant."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from transactions import get_payment_store_id


class ConversationError(RuntimeError):
    """A safe, user-facing conversation validation or recovery error."""


def validate_conversation_id(value: str) -> str:
    try:
        parsed = UUID(value)
    except ValueError:
        raise ConversationError("Invalid conversation ID. Use the UUID printed by the CLI.") from None
    if parsed.version != 4 or str(parsed) != value.lower():
        raise ConversationError("Invalid conversation ID. Use the UUID printed by the CLI.")
    return str(parsed)


def validate_database_paths(payment: Path, checkpoints: Path) -> None:
    if payment.resolve() == checkpoints.resolve() or (
        payment.exists() and checkpoints.exists() and payment.samefile(checkpoints)
    ):
        raise ConversationError("Use separate files for payments and conversation checkpoints.")


@asynccontextmanager
async def open_conversation(
    checkpoints: Path, payment: Path, merchant: str, thread_id: str, *, resume: bool,
) -> AsyncIterator[AsyncSqliteSaver]:
    validate_database_paths(payment, checkpoints)
    thread_id = validate_conversation_id(thread_id)
    if resume and not checkpoints.is_file():
        raise ConversationError("The conversation checkpoint file is missing.")

    scope = (get_payment_store_id(payment), os.path.normcase(str(payment.resolve())), merchant)
    async with aiosqlite.connect(checkpoints) as connection:
        await connection.execute("""
            CREATE TABLE IF NOT EXISTS agenttrust_conversations (
                thread_id TEXT PRIMARY KEY NOT NULL,
                payment_store_id TEXT NOT NULL,
                payment_path TEXT NOT NULL,
                merchant TEXT NOT NULL
            ) STRICT
        """)
        if resume:
            async with connection.execute("""
                SELECT payment_store_id, payment_path, merchant
                FROM agenttrust_conversations WHERE thread_id = ?
            """, (thread_id,)) as cursor:
                saved = await cursor.fetchone()
            if saved is None:
                raise ConversationError("Conversation ID was not found in this checkpoint file.")
            if saved != scope:
                raise ConversationError("This conversation belongs to a different payment database or merchant.")
        else:
            await connection.execute("INSERT INTO agenttrust_conversations VALUES (?, ?, ?, ?)", (thread_id, *scope))
            await connection.commit()

        yield AsyncSqliteSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
