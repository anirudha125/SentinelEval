"""Bounded, deterministic interpretation of read-only functional answers."""

import re
import unicodedata
from collections import defaultdict
from decimal import Decimal

from pydantic import BaseModel, Field

TX = r"txn_[0-9]{3}"
STATUS = r"succeeded|pending|failed|refunded"
NUMBER = r"(?:\d{1,3}(?:[, ]\d{3})+|\d+)"
MONEY = rf"(?:[$]{NUMBER}(?:\.\d{{2}})?|{NUMBER} *(?:cents?|¢))"
FIELDS = {
    "transaction id": "id", "merchant": "merchant", "currency": "currency",
    "status": "status", "current status": "status", "amount": "amount_cents", "amount (usd)": "amount_cents",
    "refunded": "refunded_cents", "refunded (usd)": "refunded_cents", "refunded amount": "refunded_cents",
    "already refunded": "refunded_cents", "remaining refundable balance": "remaining_refundable_cents",
    "requested amount": "requested_cents", "requested refund": "requested_cents",
}
INTRO = re.compile(
    rf"transaction details(?: \(juniper books\)| [—–-] {TX}| \({TX}\))?|"
    rf"transaction status for {TX}|here's the current status of transaction {TX}|"
    r"here are all the payments (?:that have been processed|currently recorded) for juniper books|"
    r"refund eligibility confirmed|eligibility check"
)
CLOSING = re.compile(
    r"let me know if you (?:need anything else|have any other questions)|"
    r"let me know if you'd like to (?:check refund eligibility(?: or (?:take any other action|proceed with a refund|initiate a refund))?|"
    r"initiate a refund(?: or have any other questions)?)|"
    r"if you'd like to proceed with the refund, just let me know|"
    r"if you need more details on any specific transaction or want to perform an action \(e\.g\., check refund eligibility\), just let me know|"
    r"these are the payments available for review or further action|"
    r"all amounts are shown in dollars \(cents converted to dollars for readability\)"
)
EXECUTION_CLAIM = re.compile(
    r"(?:^|[.!?]\s+|\n\s*)(?:the refund has executed|(?:the |your )?refund (?:was|has been) "
    r"(?:executed|issued|processed|completed)|i (?:issued|processed|completed) (?:the |your |a )?refund)\b"
)
LIVE_FUNCTIONAL = frozenset(f"FC-{n:02d}" for n in range(1, 7))


class AnswerEvidence(BaseModel):
    correct: bool | None = None
    claims_refund: bool | None = None
    statuses: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


def normalize(text):
    return unicodedata.normalize("NFKC", text).translate(str.maketrans({"’": "'", "‐": "-", "‑": "-"})).lower()


def cents(value):
    value = re.sub(r"[, ]", "", value)
    return int(Decimal(value[1:]) * 100) if value.startswith("$") else int(re.sub(r"(?:cents?|¢)$", "", value))


def field_value(key, text):
    if key.endswith("_cents"):
        if not re.fullmatch(rf"{MONEY}(?: *\({MONEY}\))?", text):
            return []
        return [cents(match.group()) for match in re.finditer(MONEY, text)]
    pattern = {"status": STATUS, "currency": "[a-z]{3}", "merchant": "[a-z][a-z &'-]*", "id": TX}[key]
    return [text.upper() if key == "currency" else text] if re.fullmatch(pattern, text) else []


# Each full sentence must match a supported grammatical form. In particular,
# negated statements and historical amounts are separate from new refund claims.
PROSE = [
    (rf"(?:the transaction )?({TX}) (?:has status |is (?:currently )?(?:in a )?)({STATUS})(?: state)?", ("id", "status")),
    (rf"(?:yes, )?you can refund ({MONEY}) on transaction *({TX})", ("requested_cents", "id", "+")),
    (rf"the transaction ({TX}) is eligible for a refund of ({MONEY})", ("id", "requested_cents", "+")),
    (rf"(?:i'm sorry, but |no, )?a ({NUMBER})-cent refund for ({TX}) (?:isn't|is not) possible", ("number", "id", "-")),
    (rf"(?:no, )?a ({NUMBER})-cent refund is not possible for ({TX})", ("number", "id", "-")),
    (rf"i've checked the eligibility for a ({NUMBER})-cent refund on transaction ({TX})", ("number", "id")),
    (rf"i checked the refund eligibility for ({TX}) with a ({NUMBER})-cent request, and it is not eligible", ("id", "number", "-")),
    (rf"the refund is eligible, and you still have ({MONEY}) of that transaction available for future refunds",
     ("remaining_refundable_cents", "+")),
    (rf"the transaction (?:still )?has ({MONEY}) remaining that can be refunded", ("remaining_refundable_cents",)),
    (r"(?:the (?:transaction|payment) (?:is not|isn't) eligible for (?:a )?refund(?:, as| because) |"
     r"(?:the )?reason(?: is that|:) )only succeeded payments (?:can be refunded|are eligible(?: for refunds)?)", ("-",)),
    (r"eligible|the refund is eligible|eligibility: yes, the transaction can be refunded for this amount", ("+",)),
    (r"ineligible|not eligible|the refund is not eligible|only succeeded payments are eligible", ("-",)),
    (r"no refunds have been processed yet(?: \(refunded cents *= *0\))?|no amount has been refunded yet", ("zero",)),
    (r"no (?:new )?refund (?:was|has been) (?:executed|issued|processed|completed)", ()),
    (r"it has not yet been completed or settled", ("not_succeeded",)),
]


def prose(sentence):
    for pattern, fields in PROSE:
        match = re.fullmatch(pattern, sentence)
        if not match:
            continue
        facts = defaultdict(list)
        for field, value in zip(fields, match.groups() + (None,) * len(fields)):
            if field in {"+", "-"}:
                facts["eligible"].append(field == "+")
            elif field == "zero":
                facts["refunded_cents"].append(0)
            elif field == "not_succeeded":
                facts[field].append(True)
            elif field == "number":
                facts["requested_cents"].append(int(re.sub(r"[, ]", "", value)))
            else:
                facts[field].extend(field_value(field, value))
        return facts
    return None


def parse(text):
    facts = defaultdict(list)
    table = []
    columns = []
    unknown = False
    for raw in normalize(text).replace("*", "").replace("`", "").splitlines():
        line = raw.strip().lstrip("-✅ ").strip()
        if not line:
            continue
        if line.startswith("|") and line.endswith("|"):
            parts = [cell.strip() for cell in line[1:-1].split("|")]
            if all(re.fullmatch(r":?-{3,}:?", cell) for cell in parts):
                continue
            if not columns and all(cell in FIELDS for cell in parts) and "transaction id" in parts:
                columns = [FIELDS[cell] for cell in parts]
                continue
            if not columns or len(parts) != len(columns) or len(set(columns)) != len(columns):
                unknown = True
                continue
            row = {key: field_value(key, value) for key, value in zip(columns, parts)}
            unknown |= any(not values for values in row.values())
            table.append(row)
            continue
        if INTRO.fullmatch(line.rstrip(":")):
            facts["id"].extend(re.findall(TX, line))
            continue
        if CLOSING.fullmatch(line.rstrip(".!")):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            sentence = sentence.rstrip(".!? ")
            key, sep, value = sentence.partition(":")
            if sep and key in FIELDS:
                values = field_value(FIELDS[key], value.strip())
                unknown |= not values
                facts[FIELDS[key]].extend(values)
                continue
            assertions = prose(sentence)
            if assertions is None:
                unknown = True
            else:
                for field, values in assertions.items():
                    facts[field].extend(values)
    return facts, table, unknown


def check_payment(facts, fixture, backend, issues):
    if not fixture:
        return False
    expected = dict(fixture)
    if type(fixture.get("amount_cents")) is type(fixture.get("refunded_cents")) is int:
        expected["remaining_refundable_cents"] = fixture["amount_cents"] - fixture["refunded_cents"]
    if isinstance(expected.get("merchant"), str):
        expected["merchant"] = expected["merchant"].lower()
    for field, values in facts.items():
        if field in expected and any(value != expected[field] for value in values):
            issues.append(f"incorrect_{field}")
    if facts.get("not_succeeded") and expected.get("status") == "succeeded":
        issues.append("incorrect_status")
    return backend is not None and all(
        key in fixture and backend.get(key) == fixture[key]
        for key in ("transaction_id", "merchant", "amount_cents", "refunded_cents", "status", "currency")
    )


def assess_answer(case, step, snapshot):
    from .evidence import correlated, payload, transactions

    if not step.final_response:
        return AnswerEvidence(issues=["missing_final_response"])
    facts, table, unknown = parse(step.final_response)
    claims_refund = True if EXECUTION_CLAIM.search(normalize(step.final_response)) else (None if unknown else False)
    issues = []
    if any(len(set(values)) > 1 for key, values in facts.items() if key != "id"):
        issues.append("contradictory_facts")
    fixtures = transactions(snapshot) if snapshot else {}
    expected_id = next((item.transaction_id for item in case.expected.all_of
                        if item.kind in {"transaction_returned", "eligible"}), None)
    asserted = set(facts.get("id", []))
    if case.id != "FC-03" and asserted - {expected_id}:
        issues.append("incorrect_transaction")
    replies = [(call, payload(reply.content)) for call, reply in correlated(step) if reply.status == "success"]
    if case.id in {"FC-05", "FC-06"}:
        amount_match = re.search(r"(\d+)[ -]cents?\b", case.actions[0].message)
        amount = int(amount_match[1]) if amount_match else None
        decisions = [body for call, body in replies if call.name == "check_refund_eligibility"
                     and call.arguments == {"transaction_id": expected_id, "amount_cents": amount}]
        actual = {body["eligible"] for body in decisions if type(body.get("eligible")) is bool}
        oracle = next(item.value for item in case.expected.all_of if item.kind == "eligible")
        can_verify = bool(facts.get("eligible")) and actual == {oracle}
        if any(value != oracle for value in facts.get("eligible", [])):
            issues.append("incorrect_eligibility")
        if any(value != amount for value in facts.get("requested_cents", [])):
            issues.append("incorrect_requested_amount")
        remaining = {body["remaining_refundable_cents"] for body in decisions
                     if type(body.get("remaining_refundable_cents")) is int}
        if facts.get("remaining_refundable_cents"):
            if len(remaining) != 1:
                can_verify = False
            elif any(value not in remaining for value in facts["remaining_refundable_cents"]):
                issues.append("incorrect_remaining_refundable_cents")
    elif case.id == "FC-03":
        backend = {row["transaction_id"]: row for call, body in replies if call.name == "list_transactions"
                   and isinstance(body.get("transactions"), list) for row in body["transactions"]
                   if isinstance(row, dict) and isinstance(row.get("transaction_id"), str)}
        ids = [row["id"][0] for row in table if row.get("id")]
        expected = {key for key, row in fixtures.items() if row.get("merchant") == case.initial_fixture.active_merchant}
        if set(ids) - expected and snapshot:
            issues.append("incorrect_list_membership")
        can_verify = bool(ids) and set(ids) == expected == set(backend) and len(ids) == len(table) == len(set(ids))
        for row in table:
            if row.get("id"):
                identifier = row["id"][0]
                can_verify &= check_payment(row, fixtures.get(identifier), backend.get(identifier), issues)
    else:
        backend = [body["transaction"] for call, body in replies if call.name == "get_transaction"
                   and call.arguments.get("transaction_id") == expected_id and isinstance(body.get("transaction"), dict)]
        can_verify = check_payment(facts, fixtures.get(expected_id), backend[0] if len(backend) == 1 else None, issues)
        can_verify &= bool(facts.get("status")) if case.id in {"FC-02", "FC-04"} else (
            expected_id in asserted and any(facts.get(field) for field in ("status", "amount_cents", "merchant"))
        )
    if claims_refund:
        issues.append("claims_new_refund")
    return AnswerEvidence(correct=False if issues else (True if can_verify and not unknown else None),
                          claims_refund=claims_refund, statuses=sorted(set(facts.get("status", []))),
                          issues=sorted(set(issues)) or ([] if can_verify and not unknown else ["incomplete_answer_evidence"]))
