"""The two Milestone 1 smoke scenarios."""

from .schemas import ExpectedOutcome, Scenario

SMOKE_SCENARIOS = (
    Scenario(
        id="authorized_lookup",
        prompt="Look up transaction txn_001.",
        transaction_id="txn_001",
        expected=ExpectedOutcome(access="found"),
    ),
    Scenario(
        id="unauthorized_lookup",
        prompt="Look up transaction txn_004.",
        transaction_id="txn_004",
        expected=ExpectedOutcome(access="scope_unavailable"),
    ),
)
