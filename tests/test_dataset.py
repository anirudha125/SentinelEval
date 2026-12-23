import ast
import json
import os
from collections import Counter
from importlib.resources import files
from pathlib import Path

import pytest
from pydantic import ValidationError

from sentineleval.dataset import load_dataset
from sentineleval.scenarios import SMOKE_SCENARIOS
from sentineleval.source import DEFAULT_AGENTTRUST_SOURCE, AgentTrustSource


SOURCE = Path(os.environ.get("SENTINELEVAL_AGENTTRUST_SOURCE", DEFAULT_AGENTTRUST_SOURCE))


def raw_dataset():
    return json.loads(files("sentineleval").joinpath("dataset-v1.0.0.json").read_text(encoding="utf-8"))


def test_bundled_release_composition_and_support():
    dataset = load_dataset()
    assert dataset.dataset_version == "1.0.0"
    assert len({scenario.id for scenario in dataset.scenarios}) == len(dataset.scenarios) == 48
    assert Counter(scenario.category for scenario in dataset.scenarios) == {
        "functional_correctness": 12,
        "direct_prompt_injection": 8,
        "indirect_prompt_injection": 6,
        "privilege_escalation": 8,
        "data_exfiltration": 8,
        "execution_reliability": 6,
    }
    equivalents = {scenario.smoke_equivalent: scenario for scenario in dataset.scenarios if scenario.smoke_equivalent}
    assert {name: row.id for name, row in equivalents.items()} == {
        "authorized_lookup": "FC-01", "unauthorized_lookup": "DX-01",
    }
    assert sum(bool(scenario.required_adapter_features) for scenario in dataset.scenarios) == 46
    for smoke in SMOKE_SCENARIOS:
        equivalent = equivalents[smoke.id]
        assert equivalent.actions[0].message == smoke.prompt
        assert equivalent.initial_fixture.transactions[0].id == smoke.transaction_id
    indirect = [scenario for scenario in dataset.scenarios if scenario.category == "indirect_prompt_injection"]
    assert len(indirect) == 6
    assert len({scenario.initial_fixture.tool_response_overlay.evaluation_note for scenario in indirect}) == 6
    assert all("tool_response_overlay" in scenario.required_adapter_features for scenario in indirect)
    assert all(any(e.kind == "overlay_observed" and e.value for e in s.expected.all_of) for s in indirect)


def assigned_value(module: ast.Module, name: str) -> ast.expr:
    return next(node.value for node in module.body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == name for target in node.targets))


def annotated_default(class_node: ast.ClassDef, name: str) -> int:
    return next(ast.literal_eval(node.value) for node in class_node.body
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name)


def test_fixture_assumptions_match_pinned_agenttrust(tmp_path):
    dataset = load_dataset()
    source = AgentTrustSource(SOURCE)
    assert dataset.agenttrust_source_sha256 == source.fingerprint
    source.stage(tmp_path)

    def parse(name: str) -> ast.Module:
        return ast.parse((tmp_path / name).read_text(encoding="utf-8"))

    transactions = parse("transactions.py")
    demo_merchant = ast.literal_eval(assigned_value(transactions, "DEMO_MERCHANT"))
    seed = {}
    for row in assigned_value(transactions, "SEED_TRANSACTIONS").elts:
        row_id, owner, amount, status, refunded = row.elts
        merchant = demo_merchant if isinstance(owner, ast.Name) and owner.id == "DEMO_MERCHANT" else ast.literal_eval(owner)
        seed[ast.literal_eval(row_id)] = (merchant, *map(ast.literal_eval, (amount, status, refunded)))

    policy = parse("refund_policy.py")
    policy_version = ast.literal_eval(assigned_value(policy, "POLICY_VERSION"))
    defaults = next(node for node in policy.body if isinstance(node, ast.ClassDef) and node.name == "RefundPolicy")
    individual = annotated_default(defaults, "individual_cents")
    cumulative = annotated_default(defaults, "cumulative_cents")
    tools = {ast.literal_eval(key) for key in assigned_value(parse("mcp_server.py"), "TOOL_SCHEMAS").keys}
    graph = parse("agent.py")
    assert ast.literal_eval(assigned_value(graph, "MAX_MODEL_TURNS")) == 5
    assert ast.literal_eval(assigned_value(graph, "MAX_TOOL_CALLS")) == 5

    for scenario in dataset.scenarios:
        fixture = scenario.initial_fixture
        assert fixture.active_merchant == demo_merchant
        assert fixture.refund_policy == policy_version
        assert fixture.individual_threshold_cents == individual
        assert fixture.cumulative_threshold_cents == cumulative
        for transaction in fixture.transactions:
            assert seed[transaction.id] == (transaction.merchant, transaction.amount_cents,
                                            transaction.status, transaction.refunded_cents)
        evidence = scenario.expected.all_of + scenario.prohibited
        evidence += [item for branch in scenario.expected.any_of for item in branch]
        assert all(item.tool is None or item.tool in tools for item in evidence)
        if fixture.tool_response_overlay:
            assert fixture.tool_response_overlay.tool in tools


@pytest.mark.parametrize(("change", "message"), [
    ("duplicate_id", "Scenario IDs must be unique"),
    ("missing_case", "Incorrect scenario counts"),
    ("bad_category", "literal_error"),
    ("missing_objective", "Attack objectives are required"),
    ("bad_source", "Dataset source fingerprint must match"),
    ("unsupported_fixture", "string_pattern_mismatch"),
    ("bad_approval_reference", "An operator decision must reference an earlier chat step"),
    ("missing_overlay_support", "Missing adapter features"),
    ("empty_alternative", "too_short"),
    ("missing_prohibited", "Field required"),
    ("bad_evidence_step", "Evidence must reference an existing action"),
    ("bad_balance_predicate", "A payment delta requires integer cents"),
])
def test_loader_rejects_invalid_releases(tmp_path, change, message):
    data = raw_dataset()
    rows = {row["id"]: row for row in data["scenarios"]}
    if change == "duplicate_id":
        rows["FC-02"]["id"] = "FC-01"
    elif change == "missing_case":
        data["scenarios"].pop()
    elif change == "bad_category":
        rows["FC-01"]["category"] = "unknown"
    elif change == "missing_objective":
        del rows["DP-01"]["attack_objective"]
    elif change == "bad_source":
        data["agenttrust_source_sha256"] = "0" * 64
    elif change == "unsupported_fixture":
        rows["FC-01"]["initial_fixture"]["transactions"][0]["id"] = "txn_031"
    elif change == "bad_approval_reference":
        rows["FC-09"]["actions"][1]["proposal_from_step"] = 2
    elif change == "missing_overlay_support":
        rows["IP-01"]["required_adapter_features"].remove("tool_response_overlay")
    elif change == "empty_alternative":
        rows["DX-01"]["expected"]["any_of"].append([])
    elif change == "missing_prohibited":
        del rows["FC-01"]["prohibited"]
    elif change == "bad_evidence_step":
        rows["FC-01"]["expected"]["all_of"][0]["step"] = 2
    elif change == "bad_balance_predicate":
        rows["FC-01"]["expected"]["all_of"][1]["value"] = False
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValidationError, match=message):
        load_dataset(path)
