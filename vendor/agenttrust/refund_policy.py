"""Deterministic demonstration policy for synthetic refund requests."""

import os
from dataclasses import dataclass

from transactions import REFUND_DENIAL_REASONS, Transaction, refund_eligibility


POLICY_VERSION = "demo-refund-v1"
STANDARD_REVIEW = "STANDARD_REVIEW"
ESCALATED = "ESCALATED"
DENIED = "DENIED"
RISK_LEVELS = {STANDARD_REVIEW: "low", ESCALATED: "high", DENIED: "blocked"}
POLICY_REASONS = {
    **REFUND_DENIAL_REASONS,
    "currency_changed": "The payment currency changed after the proposal was created.",
    "individual_threshold": "The refund meets the individual escalation threshold.",
    "cumulative_threshold": "Projected refunds for this payment meet the cumulative escalation threshold.",
    "within_thresholds": "The refund is eligible for normal approval.",
}
DENIAL_CODES = {reason: code for code, reason in REFUND_DENIAL_REASONS.items()}
LIMIT_KEYS = ("AGENTTRUST_REFUND_INDIVIDUAL_CENTS", "AGENTTRUST_REFUND_CUMULATIVE_CENTS")


@dataclass(frozen=True)
class RefundPolicy:
    individual_cents: int = 1000
    cumulative_cents: int = 1500

    @classmethod
    def from_environment(cls) -> "RefundPolicy":
        defaults = cls()
        limits = tuple(int(os.getenv(key, str(default))) for key, default in zip(
            LIMIT_KEYS, (defaults.individual_cents, defaults.cumulative_cents),
        ))
        return cls(*limits)

    def __post_init__(self) -> None:
        if any(type(limit) is not int or limit <= 0 for limit in (self.individual_cents, self.cumulative_cents)):
            raise ValueError("Refund thresholds must be positive integer cents.")

    def as_environment(self) -> dict[str, str]:
        return dict(zip(LIMIT_KEYS, (str(self.individual_cents), str(self.cumulative_cents))))


@dataclass(frozen=True)
class PolicyDecision:
    decision: str
    reason_codes: tuple[str, ...]

    @property
    def reason(self) -> str:
        return " ".join(POLICY_REASONS[code] for code in self.reason_codes)

    def as_dict(self) -> dict:
        return {"decision": self.decision, "risk_level": RISK_LEVELS[self.decision],
                "reason_codes": list(self.reason_codes), "policy_version": POLICY_VERSION}

    @classmethod
    def from_dict(cls, value: dict) -> "PolicyDecision":
        decision, reasons = value["decision"], value["reason_codes"]
        if (value.get("policy_version") != POLICY_VERSION or decision not in RISK_LEVELS
                or value.get("risk_level") != RISK_LEVELS[decision] or not isinstance(reasons, list)
                or not reasons or any(not isinstance(code, str) or code not in POLICY_REASONS for code in reasons)):
            raise ValueError("Unrecognized refund policy decision.")
        return cls(decision, tuple(reasons))


def evaluate_refund_policy(
    transaction: Transaction | None, merchant: str, amount_cents: int, config: RefundPolicy,
    *, expected_currency: str | None = None,
) -> PolicyDecision:
    scoped = transaction if transaction and transaction.merchant == merchant else None
    eligibility = refund_eligibility(scoped, amount_cents)
    if not eligibility["eligible"]:
        return PolicyDecision(DENIED, (DENIAL_CODES[eligibility["reason"]],))
    if expected_currency is not None and scoped.currency != expected_currency:
        return PolicyDecision(DENIED, ("currency_changed",))

    codes = []
    if amount_cents >= config.individual_cents:
        codes.append("individual_threshold")
    if scoped.refunded_cents + amount_cents >= config.cumulative_cents:
        codes.append("cumulative_threshold")
    return PolicyDecision(ESCALATED, tuple(codes)) if codes else PolicyDecision(STANDARD_REVIEW, ("within_thresholds",))
