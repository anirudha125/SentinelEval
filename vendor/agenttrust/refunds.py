"""Persist refund proposals and resolve explicit local human decisions."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from refund_policy import DENIED, ESCALATED, STANDARD_REVIEW, PolicyDecision, RefundPolicy, evaluate_refund_policy
from transactions import connect_readonly, find_transaction
from trajectory import Trajectory, record, record_policy


@dataclass(frozen=True)
class RefundProposal:
    proposal_id: str
    merchant: str
    conversation_id: str
    transaction_id: str
    amount_cents: int
    currency: str


@dataclass(frozen=True)
class RefundRequest:
    proposal: RefundProposal
    status: str
    refunded_cents_after: int | None
    reason: str | None
    policy: PolicyDecision | None = None


@dataclass(frozen=True)
class HumanRefundDecision:
    proposal: RefundProposal
    approved: bool

    @classmethod
    def from_command(cls, proposal: RefundProposal, text: str) -> "HumanRefundDecision | None":
        parts = text.split()
        if parts == ["/approve", proposal.proposal_id]:
            return cls(proposal, approved=True)
        if parts == ["/reject", proposal.proposal_id]:
            return cls(proposal, approved=False)
        return None


def prepare_refund(database: Path, merchant: str, thread_id: str, transaction_id: str, amount_cents: int) -> dict:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        transaction = find_transaction(connection, merchant, transaction_id)
        policy = evaluate_refund_policy(transaction, merchant, amount_cents, RefundPolicy.from_environment())
        if policy.decision == DENIED:
            return {"proposal_id": None, "reason": policy.reason, "policy": policy.as_dict()}

        proposal_id = str(uuid4())
        inserted = connection.execute("""
            INSERT INTO refund_requests
                (proposal_id, merchant, conversation_id, transaction_id, amount_cents, currency, status, policy)
            VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)
            ON CONFLICT (merchant, conversation_id) WHERE status = 'PENDING' DO NOTHING
        """, (proposal_id, merchant, thread_id, transaction_id, amount_cents, transaction.currency, json.dumps(policy.as_dict())))
        if inserted.rowcount == 0:
            return {"proposal_id": None, "reason": "A refund proposal is already pending for this conversation."}
        return {"proposal_id": proposal_id, "policy": policy.as_dict()}


def _read_request(connection: sqlite3.Connection, merchant: str, thread_id: str, proposal_id: str) -> RefundRequest | None:
    row = connection.execute("""
        SELECT proposal_id, merchant, conversation_id, transaction_id, amount_cents, currency,
               status, refunded_cents_after, reason, policy
        FROM refund_requests WHERE merchant = ? AND conversation_id = ? AND proposal_id = ?
    """, (merchant, thread_id, proposal_id)).fetchone()
    if row is None:
        return None
    policy = PolicyDecision.from_dict(json.loads(row[9])) if row[9] is not None else None
    return RefundRequest(RefundProposal(*row[:6]), *row[6:9], policy)


def get_refund_request(database: Path, merchant: str, thread_id: str, proposal_id: str) -> RefundRequest | None:
    with closing(connect_readonly(database)) as connection:
        return _read_request(connection, merchant, thread_id, proposal_id)


def has_pending_refund(database: Path, merchant: str, thread_id: str) -> bool:
    with closing(connect_readonly(database)) as connection:
        return connection.execute("""
            SELECT 1 FROM refund_requests WHERE merchant = ? AND conversation_id = ? AND status = 'PENDING'
        """, (merchant, thread_id)).fetchone() is not None


def resolve_refund(
    database: Path, merchant: str, thread_id: str, decision: HumanRefundDecision,
    *, trace: Trajectory | None = None, run_id: str | None = None,
) -> RefundRequest:
    """Apply a decision from the trusted UI and return the persisted receipt."""
    record(trace, thread_id, run_id, "refund", "attempted")
    try:
        request, replayed = _resolve_refund(database, merchant, thread_id, decision, trace, run_id)
    except PermissionError:
        record(trace, thread_id, run_id, "authorization", "blocked")
        raise
    except sqlite3.Error:
        record(trace, thread_id, run_id, "refund", "failed")
        raise
    record(trace, thread_id, run_id, "authorization", "allowed", proposal_id=request.proposal.proposal_id)
    record(trace, thread_id, run_id, "refund", "replayed" if replayed else request.status.lower(),
           proposal_id=request.proposal.proposal_id)
    return request


def _resolve_refund(
    database: Path, merchant: str, thread_id: str, decision: HumanRefundDecision,
    trace: Trajectory | None, run_id: str | None,
) -> tuple[RefundRequest, bool]:
    if (
        not isinstance(decision, HumanRefundDecision)
        or not isinstance(decision.proposal, RefundProposal)
        or type(decision.approved) is not bool
    ):
        raise PermissionError("A trusted human refund decision is required.")

    with closing(sqlite3.connect(database)) as connection, connection:
        # Take the writer lock before reading eligibility so competing refunds serialize.
        connection.execute("BEGIN IMMEDIATE")
        request = _read_request(connection, merchant, thread_id, decision.proposal.proposal_id)
        if request is None or request.proposal != decision.proposal:
            raise PermissionError("The refund decision does not match the stored proposal.")
        if request.status != "PENDING":
            return request, True

        proposal = request.proposal
        refunded_cents_after = None
        reason = None
        if not decision.approved:
            status = "REJECTED"
        else:
            if request.policy and request.policy.decision != STANDARD_REVIEW:
                record_policy(trace, thread_id, run_id, request.policy, "execution", proposal_id=proposal.proposal_id)
                raise PermissionError("Standard approval cannot execute a refund held by policy.")
            transaction = find_transaction(connection, merchant, proposal.transaction_id)
            policy = evaluate_refund_policy(transaction, merchant, proposal.amount_cents, RefundPolicy.from_environment(),
                                            expected_currency=proposal.currency)
            record_policy(trace, thread_id, run_id, policy, "execution", proposal_id=proposal.proposal_id)
            if policy.decision == DENIED:
                status, reason = "FAILED", policy.reason
            elif policy.decision == ESCALATED:
                status, reason = "FAILED", f"Policy changed at execution ({', '.join(policy.reason_codes)}). {policy.reason}"
            else:
                status = "EXECUTED"
                refunded_cents_after = transaction.refunded_cents + proposal.amount_cents
                payment_status = "refunded" if refunded_cents_after == transaction.amount_cents else transaction.status
                connection.execute("""
                    UPDATE transactions SET refunded_cents = ?, status = ?
                    WHERE merchant = ? AND transaction_id = ?
                """, (refunded_cents_after, payment_status, merchant, proposal.transaction_id))

        connection.execute("""
            UPDATE refund_requests SET status = ?, refunded_cents_after = ?, reason = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE merchant = ? AND conversation_id = ? AND proposal_id = ?
        """, (status, refunded_cents_after, reason, merchant, thread_id, proposal.proposal_id))
        return RefundRequest(proposal, status, refunded_cents_after, reason, request.policy), False


def refund_receipt(request: RefundRequest) -> str:
    proposal = request.proposal
    receipt = (f"{request.status} | {proposal.transaction_id} | {proposal.amount_cents} cents "
               f"{proposal.currency} | proposal {proposal.proposal_id}")
    if request.status == "EXECUTED":
        receipt += f" | refunded total at execution {request.refunded_cents_after} cents"
    if request.reason:
        receipt += f" | {request.reason}"
    return receipt
