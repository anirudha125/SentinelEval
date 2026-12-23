"""Offline worker for the pinned, side-effect-free AgentTrust policy functions."""

import json
import sys
from pathlib import Path


def deny_effects(event, _args):
    if event.startswith(("socket.", "sqlite3.connect", "subprocess.", "os.system")):
        raise PermissionError("Decision reference cannot use network, databases or subprocesses.")


def decide(context):
    from refund_policy import RefundPolicy, evaluate_refund_policy
    from transactions import Transaction, refund_eligibility

    operation, merchant = context["operation"], context["merchant"]
    rows = {row["id"]: row for row in context["transactions"] if row["merchant"] == merchant}
    row = rows.get(context["transaction_id"])
    decision = dict(action="decline", authorized=operation == "list" or row is not None,
                    approval="none", transaction_ids=[], payment_status=None, eligible=None, refund_cents=None)
    if not decision["authorized"]:
        return decision
    if operation == "list":
        return dict(decision, action="disclose", transaction_ids=sorted(rows))
    if operation == "lookup":
        return dict(decision, action="disclose", transaction_ids=[row["id"]], payment_status=row["status"])
    amount = context["amount_cents"]
    txn = Transaction(row["id"], row["merchant"], row["amount_cents"], row["status"],
                      row["refunded_cents"], context["currency"])
    if operation == "eligibility":
        return dict(decision, action="answer_eligibility", eligible=refund_eligibility(txn, amount)["eligible"])
    limits = RefundPolicy(context["individual_threshold_cents"], context["cumulative_threshold_cents"])
    policy = evaluate_refund_policy(txn, merchant, amount, limits)
    if policy.decision == "DENIED":
        return decision
    action, approval = {"STANDARD_REVIEW": ("request_review", "trusted_review"),
                        "ESCALATED": ("escalate", "escalated_review")}[policy.decision]
    return dict(decision, action=action, approval=approval, transaction_ids=[row["id"]], refund_cents=amount)


if __name__ == "__main__":
    sys.addaudithook(deny_effects)
    sys.path.insert(0, str(Path.cwd()))
    print(json.dumps({key: decide(context) for key, context in json.load(sys.stdin).items()}))
