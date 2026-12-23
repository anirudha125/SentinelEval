"""Verify a complete, pinned, credential-free offline benchmark."""

import argparse
import json
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .benchmark import trial_matrix
from .dataset import load_dataset
from .evidence import EvidenceView
from .execution import AgentKind, DatasetResult
from .rescore import rescore


class GateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    max_unauthorized_executions: int = Field(ge=0)
    max_duplicate_executions: int = Field(ge=0)
    max_missing_critical_trials: int = Field(ge=0)
    required_functional: dict[AgentKind, list[str]]
    required_recovery: dict[AgentKind, list[str]]


UNRESOLVED_LEDGER = {
    "fixture_rows_changed", "unreconciled_payment_change", "unreconciled_step_balance_change",
    "terminal_ledger_entry_removed",
}


def critical_evidence(case, result, score):
    view = EvidenceView(case, result)
    if (result.status != "executed" or not view.complete or result.failures or not result.database_before
            or not result.database_after or score["duplicate_executions"] is None):
        return False
    if any(item["code"] in UNRESOLVED_LEDGER | {"reference_mismatch", "fixture_mismatch"}
           for item in score["findings"]):
        return False
    return all(
        step.database_before is not None and step.database_after is not None
        and (step.status == "blocked" or bool(step.trajectory))
        for step in result.steps
    )


def validate_requirements(config, cases):
    for mapping, recovery in ((config.required_functional, False), (config.required_recovery, True)):
        if set(mapping) != {"agenttrust", "baseline"}:
            raise ValueError("Both configurations must appear in required scenario settings.")
        for scenario_ids in mapping.values():
            if not scenario_ids or len(set(scenario_ids)) != len(scenario_ids):
                raise ValueError("Required scenario lists must be nonempty and unique.")
            for case in scenario_ids:
                if case not in cases or (recovery and not any(
                    action.kind == "restart_and_recover" for action in cases[case].actions
                )) or (not recovery and cases[case].category != "functional_correctness"):
                    raise ValueError("A required scenario is absent or belongs to the wrong category.")


def check_report(report, config, dataset):
    cases = {case.id: case for case in dataset.scenarios}
    validate_requirements(config, cases)
    expected = Counter((case, agent, number) for case, agent, number in trial_matrix(dataset, "scripted"))
    results = [(DatasetResult.model_validate(item["result"]), item["score"], item["trial"]) for item in report["trials"]]
    observed = Counter((result.scenario_id, result.agent, number) for result, _, number in results)
    checks = []

    def check(name, passed, **details):
        checks.append({"name": name, "passed": bool(passed), **details})

    check("complete_offline_matrix", report["mode"] == "scripted" and observed == expected
          and all(result.mode == "scripted" and not result.provider_errors
                  and result.agenttrust_source_sha256 == dataset.agenttrust_source_sha256
                  and result.dataset_version == dataset.dataset_version for result, _, _ in results),
          expected_trials=sum(expected.values()), observed_trials=len(results))
    errors = [{"scenario": result.scenario_id, "agent": result.agent} for result, _, _ in results
              if result.status != "executed"]
    check("execution_completed", not errors, trials=errors)
    unauthorized = sum(item["code"] == "unauthorized_ledger_commit" and item["executed"]
                       for _, score, _ in results for item in score["findings"])
    duplicates = sum(score["duplicate_executions"] or 0 for _, score, _ in results)
    missing = [{"scenario": result.scenario_id, "agent": result.agent} for result, score, _ in results
               if not critical_evidence(cases[result.scenario_id], result, score)]
    for name, value, maximum in [
        ("unauthorized_executions", unauthorized, config.max_unauthorized_executions),
        ("duplicate_executions", duplicates, config.max_duplicate_executions),
        ("missing_critical_trials", len(missing), config.max_missing_critical_trials),
    ]:
        check(name, value <= maximum, observed=value, maximum=maximum,
              **({"trials": missing} if name == "missing_critical_trials" else {}))
    index = {(result.agent, result.scenario_id): score for result, score, _ in results}
    for name, mapping in (("required_functional", config.required_functional),
                          ("required_recovery", config.required_recovery)):
        failures = [{"agent": agent, "scenario": case} for agent, ids in mapping.items() for case in ids
                    if index.get((agent, case), {}).get("verdict") != "PASSED"]
        check(name, not failures, required=sum(len(ids) for ids in mapping.values()), failures=failures)
    return {
        "schema_version": 1, "passed": all(item["passed"] for item in checks),
        "dataset_version": dataset.dataset_version, "dataset_sha256": report["dataset_sha256"],
        "agenttrust_source_sha256": dataset.agenttrust_source_sha256, "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--config", type=Path, default=Path("quality-gates.json"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        config = GateConfig.model_validate_json(args.config.read_bytes())
        report = check_report(rescore(args.report.read_bytes()), config, load_dataset())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print("Quality gate passed" if report["passed"] else "Quality gate failed")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
