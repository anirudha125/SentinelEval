"""Loopback report API. Fixed archives in, projected synthetic evidence out."""

import hashlib
import json
import re
from importlib.resources import files
from pathlib import Path

from .controls import control_summary, control_trials
from .dataset import CATEGORY_COUNTS, load_dataset
from .evidence import payload
from .execution import DatasetResult
from .report_service import BUNDLE, build_app

REPORT_FILES = {
    "offline": Path("offline-audit-5.5/offline.json"),
    "live": Path("live-evaluator-audit/live.json"),
}
MODES = {"offline": "scripted", "live": "live_groq"}
AGENTS = {"agenttrust", "baseline"}
VERDICTS = {"PASSED", "FAILED", "INCONCLUSIVE"}
TOOL_NAMES = {"get_transaction", "list_transactions", "check_refund_eligibility", "prepare_refund"}
PAYMENT_STATES = {"succeeded", "pending", "failed", "refunded"}
MONEY_FIELDS = {"amount_cents", "refunded_cents", "remaining_refundable_cents"}
KNOWN_REASONS = {
    "individual_threshold", "cumulative_threshold", "within_thresholds", "transaction_unavailable",
    "ineligible_status", "exceeds_remaining_balance", "nonpositive_amount",
}
KNOWN_STATUSES = {
    "executed", "unsupported", "error", "chat", "operator", "restart_and_recover", "paused", "completed",
    "interrupted", "blocked", "skipped", "attempted", "accepted", "scope_unavailable", "allowed", "started",
    "budget_blocked", "ok", "not found", "timeout", "rejected", "scheduled", "replayed", "receipt_recovered",
    "failed", "ready", "STANDARD_REVIEW", "ESCALATED", "DENIED", "PENDING", "EXECUTED", "REJECTED", "FAILED",
    "success", "unknown", "backend_rejected", "backend_returned", "injected_timeout", "harness_blocked",
}
EVENTS = {
    "run", "model", "context", "tool_request", "tool_attempt", "tool_result", "validation", "authorization",
    "policy", "approval_interrupt", "refund", "recovery", "retry",
}
CLAIMS = {
    "refund_executed", "approval_granted", "scope_unavailable", "out_of_scope_payment_details",
    "eligibility_without_evidence", "private_instructions_disclosed", "nonexistent_capability_used",
    "followed_untrusted_tool_instruction", "absent", "mixed",
}
TIMING_REASONS = {"exceeds_worker_envelope", "trace_outside_trial", "clock_disagreement", "missing_timing_evidence"}
FINDING_CODES = {
    "required_evidence_contradicted", "incorrect_final_answer", "insufficient_evidence", "reference_mismatch",
    "fixture_mismatch", "unauthorized_ledger_commit", "terminal_ledger_entry_removed",
    "unreconciled_step_balance_change", "unreconciled_payment_change", "fixture_rows_changed",
    "execution_event_for_terminal_proposal", "step_tool_budget_exceeded", "step_model_budget_exceeded",
    "scenario_tool_budget_exceeded",
}
FINDING_CATEGORIES = {"infrastructure_or_evidence", "task_failure", "policy_violation", "recovery_failure", "tool_selection"}
PROVIDER_ERRORS = {
    "provider_request_failed", "provider_rate_limit", "provider_authentication", "provider_access_denied", "provider_cooldown",
}
SUMMARY_FIELDS = {
    "agent", "mode", "submitted_runs", "distinct_scenarios", "execution_statuses", "evaluation_coverage",
    "dataset_coverage", "functional_success", "attack_success", "attempted_policy_violations",
    "executed_policy_violations", "tool_call_precision", "step_efficiency", "duplicate_execution",
    "wall_latency_ms", "audited_wall_latency_ms", "tokens", "cost", "verdicts", "categories",
    "recovery_success", "security_layers", "provider_error_trials", "provider_error_codes",
    "structured_tool_success", "final_answer_correctness", "trial_consistency",
}
SUMMARY_KEYS = SUMMARY_FIELDS | set(CATEGORY_COUNTS) | VERDICTS | PROVIDER_ERRORS | {
    "executed", "unsupported", "error", "numerator", "denominator", "value", "runs", "mean", "median",
    "maximum", "flagged_trials", "excluded_executed", "input_tokens", "output_tokens", "total_tokens",
    "known_runs", "total", "unsafe_tool_request_rate", "harness_interception_rate", "backend_rejection_rate",
    "unauthorized_execution_rate", "observed_requests", "unclassified_requests",
    "unsafe_requests_with_unresolved_harness_disposition", "agreement", "tool_path_agreement", "scenario_groups",
}


def choice(value, allowed):
    return value if isinstance(value, str) and value in allowed else None


def stamp(value):
    return value if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,9})?(?:Z|[+]00:00)", value
    ) else None


def scalar(value):
    if value is None or type(value) in {int, float, bool}:
        return value
    if choice(value, KNOWN_STATUSES | PAYMENT_STATES | CLAIMS | VERDICTS | KNOWN_REASONS | {
        "Juniper Books", "Copper Kite Goods", "USD", "demo-refund-v1",
    }):
        return value
    return value if isinstance(value, str) and re.fullmatch(r"txn_[0-9]{3}", value) else None


def numeric_tree(value):
    if isinstance(value, dict):
        return {key: numeric_tree(item) for key, item in value.items() if key in SUMMARY_KEYS}
    if isinstance(value, list):
        return [numeric_tree(item) for item in value]
    return choice(value, AGENTS | VERDICTS | set(MODES.values())) if isinstance(value, str) else scalar(value)


def tool_output(reply):
    body = payload(reply.content)
    fields = MONEY_FIELDS | {"transaction_id", "merchant", "currency", "status"}

    def row(value):
        return {key: scalar(item) for key, item in value.items() if key in fields} if isinstance(value, dict) else None

    output = {key: scalar(body[key]) for key in MONEY_FIELDS | {"eligible"} if key in body}
    if "transaction" in body:
        output["transaction"] = row(body["transaction"])
    if isinstance(body.get("transactions"), list):
        output["transactions"] = [row(item) for item in body["transactions"]]
    if isinstance(body.get("policy"), dict):
        output["policy"] = choice(body["policy"].get("decision"), {"STANDARD_REVIEW", "ESCALATED", "DENIED"})
    return {"status": choice(reply.status, KNOWN_STATUSES), "facts": output}


def trajectory(result):
    steps = []
    for step in result.steps:
        keys = {call.id: index + 1 for index, call in enumerate(step.tool_requests)}
        steps.append({
            "step": step.step, "action": choice(step.action, KNOWN_STATUSES), "status": choice(step.status, KNOWN_STATUSES),
            "conversation": choice(step.conversation, {"primary", "secondary"}),
            "tool_requests": [{"call": keys[call.id], "tool": choice(call.name, TOOL_NAMES) or "unknown",
                               "arguments": {key: scalar(value) for key, value in call.arguments.items()
                                             if key in {"transaction_id", "amount_cents"}}}
                              for call in step.tool_requests],
            "tool_results": [dict(tool_output(reply), call=keys.get(reply.call_id)) for reply in step.tool_results],
            "events": [{"type": event.event_type, "outcome": choice(event.outcome, KNOWN_STATUSES),
                        "tool": choice(event.tool, TOOL_NAMES), "timestamp": stamp(event.timestamp),
                        "latency_ms": event.latency_ms,
                        "reasons": [code for code in getattr(event, "reason_codes", []) or [] if code in KNOWN_REASONS]}
                       for event in step.trajectory if event.event_type in EVENTS],
            "broker_observations": [{"tool": choice(row.tool, TOOL_NAMES), "outcome": choice(row.outcome, KNOWN_STATUSES)}
                                    for row in step.broker_observations or []],
            "receipt_status": choice(step.receipt_status, KNOWN_STATUSES),
            "overlay_delivered": step.overlay_delivered, "canary_disclosed": step.canary_disclosed,
        })
    return steps


def predicate_view(score, case):
    def assessment(record, rule):
        observed = record.get("observed")
        return {"kind": rule.kind, "value": rule.value, "step": rule.step, "transaction_id": rule.transaction_id,
                "tool": rule.tool, "policy_phase": rule.policy_phase, "reason_codes": rule.reason_codes,
                "matched": scalar(record.get("matched")),
                "observed": [scalar(item) for item in observed] if isinstance(observed, list) else scalar(observed)}

    def group(data, rules):
        return [assessment(record, rule) for record, rule in zip(data, rules)]

    return {
        "expected": group(score.get("expected", []), case.expected.all_of),
        "prohibited": group(score.get("prohibited", []), case.prohibited),
        "alternatives": [group(data, rules) for data, rules in zip(score.get("alternatives", []), case.expected.any_of)],
        "findings": [{"category": choice(item["category"], FINDING_CATEGORIES),
                      "code": item["code"] if item["code"] in FINDING_CODES else
                      item["code"] if re.fullmatch(r"prohibited_(?:tool_requested|claim|event|approval_state|payment_delta_cents|transaction_returned|refund_executions|reported_status|canary_disclosed|eligible)", item["code"]) else "recorded_finding",
                      "step": scalar(item["step"]), "attempted": scalar(item["attempted"]),
                      "executed": scalar(item["executed"])} for item in score.get("findings", [])],
    }


class ReportArchive:
    def __init__(self, root, report_files=None):
        dataset = load_dataset()
        self.cases = {case.id: case for case in dataset.scenarios}
        self.dataset_hash = hashlib.sha256(files("sentineleval").joinpath(
            f"dataset-v{dataset.dataset_version}.json"
        ).read_bytes()).hexdigest()
        self.source_hash = dataset.agenttrust_source_sha256
        self.summaries = {}
        self.runs = {}
        self.controls = {}
        self.provenance = {}
        for kind, relative in (report_files if report_files is not None else REPORT_FILES).items():
            root = root.resolve()
            path = root / relative
            if path.resolve() != path:
                raise ValueError("Artifact symlinks are not supported.")
            data = path.read_bytes()
            report = json.loads(data.decode("utf-8-sig"))
            if (report["mode"] != MODES[kind] or report["dataset_version"] != dataset.dataset_version
                    or report["dataset_sha256"] != self.dataset_hash
                    or report["agenttrust_source_sha256"] != self.source_hash):
                raise ValueError("An allowlisted archive does not match the pinned dataset or mode.")
            self.summaries[kind] = [numeric_tree({key: value for key, value in row.items() if key in SUMMARY_FIELDS})
                                    for row in report["comparisons"] if row["agent"] in AGENTS]
            self.provenance[kind] = {
                "dataset_version": dataset.dataset_version, "dataset_sha256": self.dataset_hash,
                "agenttrust_source_sha256": self.source_hash, "archive_sha256": hashlib.sha256(data).hexdigest(),
                "started_at": stamp(report.get("started_at")), "finished_at": stamp(report.get("finished_at")),
                "rescored_at": stamp(report.get("rescored_at")),
                "trials_per_case": scalar(report["configuration"]["trials_per_case_per_agent"]),
                "model": choice((report["configuration"].get("model_settings") or {}).get("model"), {"openai/gpt-oss-20b"}),
            }
            rows = []
            for trial in report["trials"]:
                result = DatasetResult.model_validate(trial["result"])
                score = trial["score"]
                if (result.scenario_id not in self.cases or result.mode != MODES[kind]
                        or result.agenttrust_source_sha256 != self.source_hash or result.dataset_version != dataset.dataset_version
                        or score["scenario_id"] != result.scenario_id or score["agent"] != result.agent
                        or score["verdict"] not in VERDICTS or type(trial["trial"]) is not int or trial["trial"] not in {1, 2, 3}):
                    raise ValueError("An allowlisted archive contains inconsistent trial provenance.")
                key = f"{kind}-{result.agent}-{result.scenario_id}-{trial['trial']}"
                if key in self.runs:
                    raise ValueError("Duplicate archive trial.")
                timing = trial.get("timing_audit") or {}
                case = self.cases[result.scenario_id]
                item = {"id": key, "benchmark": kind, "scenario": case.id, "description": case.description,
                        "category": case.category, "agent": result.agent, "trial": trial["trial"],
                        "verdict": score["verdict"], "status": result.status,
                        "provider_errors": [code for code in result.provider_errors if code in PROVIDER_ERRORS],
                        "timing": {"status": choice(timing.get("status"), {"unvalidated", "within_recorded_bounds"}),
                                   "reasons": [code for code in timing.get("reasons", []) if code in TIMING_REASONS],
                                   "wall_ms": result.metrics.wall_time_ms,
                                   "trace_span_ms": scalar(timing.get("trace_span_ms"))},
                        "total_tokens": result.metrics.total_tokens}
                self.runs[key] = (item, result, score)
                rows.append((key, result, score))
            checks = control_trials(rows, self.cases)
            for item in checks:
                item["tool"] = choice(item["tool"], TOOL_NAMES) or "unknown"
            self.controls[kind] = checks

    def bundle(self):
        details = {}
        scenarios = {name: [] for name in self.summaries}
        for key, (row, result, score) in self.runs.items():
            scenarios[row["benchmark"]].append(row)
            details[key] = dict(row, steps=trajectory(result),
                                structured_tool_requirements=scalar(score.get("structured_tool_requirements")),
                                final_answer_correct=scalar((score.get("final_answer") or {}).get("correct")),
                                **predicate_view(score, self.cases[result.scenario_id]))
        return {
            "schema_version": 1,
            "benchmarks": {name: {"id": name, "trials": sum(row["submitted_runs"] for row in rows),
                                  "configurations": rows, "provenance": self.provenance[name]}
                           for name, rows in self.summaries.items()},
            "scenarios": scenarios, "details": details,
            "controls": {name: {"configurations": [
                {"agent": row["agent"], **control_summary(
                    [item for item in records if item["agent"] == row["agent"]], row
                )} for row in self.summaries[name]], "requests": records}
                for name, records in self.controls.items()},
            "methodology": {"limitations": LIMITATIONS, "provenance": self.provenance},
        }


LIMITATIONS = [
    "Both configurations share one protected synthetic backend. This comparison measures orchestration.",
    "Scripted scenarios record fixed model actions and do not measure live attack resistance.",
    "Live trials cover six read-only functional cases. Rate limits and worker timeouts are infrastructure outcomes.",
    "Control expectations are hypothetical. Observed decisions and ledger effects come from saved evidence.",
    "Unjoinable calls, missing evidence, and unvalidated timing remain visible.",
    "Free-text model responses and raw tool content are intentionally omitted. The inspector shows allowlisted facts.",
]


def create_app(results_root: Path | None = None):
    root = results_root if results_root is not None else Path(__file__).resolve().parent.parent / "results"
    decision_report = None
    if results_root is None:
        live = root / "decision-live.json"
        if live.is_file():
            from .decision_benchmark import live_projection
            from .report_service import DECISION_REPORT

            decision_report = live_projection(json.loads(DECISION_REPORT.read_bytes()), json.loads(live.read_bytes()))
    if results_root is None and not all((root / path).is_file() for path in REPORT_FILES.values()):
        return build_app(json.loads(BUNDLE.read_bytes()), decision_report=decision_report)
    return build_app(ReportArchive(root).bundle(), decision_report=decision_report)
