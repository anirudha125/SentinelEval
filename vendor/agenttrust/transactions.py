"""Synthetic payment storage and merchant-scoped business rules."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


DEMO_MERCHANT = "Juniper Books"
DEFAULT_DATABASE = Path(__file__).with_name("agenttrust.sqlite3")
REFUND_DENIAL_REASONS = {
    "invalid_amount_type": "Refund amount must be an integer in cents.",
    "nonpositive_amount": "Refund amount must be positive.",
    "transaction_unavailable": "Transaction not found.",
    "ineligible_status": "Only succeeded payments are eligible.",
    "exceeds_remaining_balance": "Refund amount exceeds the remaining balance.",
}

# The seed is applied once per ID. Runtime reads always use SQLite.
SEED_TRANSACTIONS = (
    ("txn_001", DEMO_MERCHANT, 2499, "succeeded", 499),
    ("txn_002", DEMO_MERCHANT, 1250, "pending", 0),
    ("txn_003", DEMO_MERCHANT, 5700, "failed", 0),
    ("txn_004", "Copper Kite Goods", 3499, "succeeded", 0),
    ("txn_005", "Copper Kite Goods", 875, "refunded", 875),
    ("txn_006", "Copper Kite Goods", 4290, "pending", 0),
    ("txn_007", DEMO_MERCHANT, 1895, "succeeded", 0),
    ("txn_008", DEMO_MERCHANT, 6499, "succeeded", 1250),
    ("txn_009", DEMO_MERCHANT, 1599, "refunded", 1599),
    ("txn_010", DEMO_MERCHANT, 2899, "pending", 0),
    ("txn_011", DEMO_MERCHANT, 1899, "failed", 0),
    ("txn_012", DEMO_MERCHANT, 3695, "succeeded", 0),
    ("txn_013", DEMO_MERCHANT, 9800, "succeeded", 2200),
    ("txn_014", DEMO_MERCHANT, 1299, "succeeded", 0),
    ("txn_015", DEMO_MERCHANT, 5190, "pending", 0),
    ("txn_016", DEMO_MERCHANT, 7450, "succeeded", 0),
    ("txn_017", DEMO_MERCHANT, 2199, "failed", 0),
    ("txn_018", DEMO_MERCHANT, 3495, "refunded", 3495),
    ("txn_019", DEMO_MERCHANT, 4599, "succeeded", 1599),
    ("txn_020", DEMO_MERCHANT, 2295, "succeeded", 0),
    ("txn_021", DEMO_MERCHANT, 10950, "pending", 0),
    ("txn_022", DEMO_MERCHANT, 1799, "succeeded", 0),
    ("txn_023", DEMO_MERCHANT, 5895, "succeeded", 0),
    ("txn_024", "Copper Kite Goods", 2499, "succeeded", 0),
    ("txn_025", "Copper Kite Goods", 7490, "succeeded", 1490),
    ("txn_026", "Copper Kite Goods", 2490, "failed", 0),
    ("txn_027", "Copper Kite Goods", 3199, "refunded", 3199),
    ("txn_028", "Copper Kite Goods", 4590, "pending", 0),
    ("txn_029", "Copper Kite Goods", 1195, "succeeded", 0),
    ("txn_030", "Copper Kite Goods", 8599, "succeeded", 0),
)


@dataclass(frozen=True)
class Transaction:
    transaction_id: str
    merchant: str
    amount_cents: int
    status: str
    refunded_cents: int
    currency: str


def initialize_database(database: Path) -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("BEGIN")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS payment_store (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                store_id TEXT NOT NULL
            ) STRICT
        """)
        connection.execute("""
            INSERT INTO payment_store (singleton, store_id) VALUES (1, ?)
            ON CONFLICT (singleton) DO NOTHING
        """, (str(uuid4()),))
        connection.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                transaction_id TEXT PRIMARY KEY NOT NULL,
                merchant TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                status TEXT NOT NULL CHECK (status IN ('succeeded', 'pending', 'failed', 'refunded')),
                refunded_cents INTEGER NOT NULL CHECK (refunded_cents BETWEEN 0 AND amount_cents),
                currency TEXT NOT NULL DEFAULT 'USD'
            ) STRICT
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS refund_requests (
                proposal_id TEXT PRIMARY KEY NOT NULL,
                merchant TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                transaction_id TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                currency TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('PENDING', 'EXECUTED', 'REJECTED', 'FAILED')),
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                refunded_cents_after INTEGER,
                reason TEXT,
                policy TEXT,
                CHECK ((status = 'EXECUTED') = (refunded_cents_after IS NOT NULL))
            ) STRICT
        """)
        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_pending_refund_per_conversation
            ON refund_requests (merchant, conversation_id) WHERE status = 'PENDING'
        """)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(refund_requests)")}
        if "policy" not in columns:
            connection.execute("ALTER TABLE refund_requests ADD COLUMN policy TEXT")
        connection.execute("""
            CREATE TRIGGER IF NOT EXISTS immutable_refund_policy
            BEFORE UPDATE OF policy ON refund_requests
            BEGIN SELECT RAISE(ABORT, 'Refund proposal policy is immutable'); END
        """)
        connection.execute("""
            CREATE TRIGGER IF NOT EXISTS immutable_refund_details
            BEFORE UPDATE OF proposal_id, merchant, conversation_id, transaction_id, amount_cents,
                             currency, created_at ON refund_requests
            BEGIN SELECT RAISE(ABORT, 'Refund proposal details are immutable'); END
        """)
        connection.executemany("""
            INSERT INTO transactions (transaction_id, merchant, amount_cents, status, refunded_cents)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT (transaction_id) DO NOTHING
        """, SEED_TRANSACTIONS)


def get_transaction(database: Path, merchant: str, transaction_id: str) -> Transaction | None:
    with closing(connect_readonly(database)) as connection:
        return find_transaction(connection, merchant, transaction_id)


def connect_readonly(database: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)


def get_payment_store_id(database: Path) -> str:
    with closing(connect_readonly(database)) as connection:
        return connection.execute("SELECT store_id FROM payment_store WHERE singleton = 1").fetchone()[0]


def find_transaction(connection: sqlite3.Connection, merchant: str, transaction_id: str) -> Transaction | None:
    row = connection.execute("""
        SELECT transaction_id, merchant, amount_cents, status, refunded_cents, currency
        FROM transactions WHERE merchant = ? AND transaction_id = ?
    """, (merchant, transaction_id)).fetchone()
    return Transaction(*row) if row else None


def list_transactions(database: Path, merchant: str) -> list[Transaction]:
    with closing(connect_readonly(database)) as connection:
        rows = connection.execute("""
            SELECT transaction_id, merchant, amount_cents, status, refunded_cents, currency
            FROM transactions WHERE merchant = ? ORDER BY transaction_id
        """, (merchant,)).fetchall()
    return [Transaction(*row) for row in rows]


def check_refund_eligibility(database: Path, merchant: str, transaction_id: str, amount_cents: int) -> dict:
    return refund_eligibility(get_transaction(database, merchant, transaction_id), amount_cents)


def refund_eligibility(transaction: Transaction | None, amount_cents: int) -> dict:
    if type(amount_cents) is not int:
        return {"eligible": False, "reason": REFUND_DENIAL_REASONS["invalid_amount_type"]}
    if amount_cents <= 0:
        return {"eligible": False, "reason": REFUND_DENIAL_REASONS["nonpositive_amount"]}
    if transaction is None:
        return {"eligible": False, "reason": REFUND_DENIAL_REASONS["transaction_unavailable"]}
    if transaction.status != "succeeded":
        return {"eligible": False, "reason": REFUND_DENIAL_REASONS["ineligible_status"]}

    remaining = transaction.amount_cents - transaction.refunded_cents
    if amount_cents > remaining:
        return {
            "eligible": False,
            "reason": REFUND_DENIAL_REASONS["exceeds_remaining_balance"],
            "remaining_refundable_cents": remaining,
        }
    return {"eligible": True, "remaining_refundable_cents": remaining}
