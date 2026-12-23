"""Re-evaluate a saved benchmark without changing its original report or running agents."""

import argparse
import hashlib
import json
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from statistics import mean, median

from pydantic import TypeAdapter

from .benchmark import markdown, now
from .comparison import aggregate
from .dataset import load_dataset
from .execution import DatasetResult
from .score import score_results


def audit_timing(report):
    """Keep raw times and annotate samples outside the worker's recorded bounds."""
    audit = {}
    for trial in report["trials"]:
        result = trial["result"]
        timestamps = sorted(datetime.fromisoformat(event["timestamp"]) for event in result["trajectory"])
        start = datetime.fromisoformat(trial["started_at"])
        end = datetime.fromisoformat(trial["finished_at"])
        measured = result["metrics"]["wall_time_ms"]
        elapsed = (end - start).total_seconds() * 1000
        first = (timestamps[0] - start).total_seconds() * 1000 if timestamps else None
        reasons = []
        # The worker timeout is 75 seconds. Allow another five seconds for host preparation/cleanup.
        if elapsed > 80_000 or (measured is not None and measured > 80_000):
            reasons.append("exceeds_worker_envelope")
        if timestamps and (timestamps[0] < start or timestamps[-1] > end):
            reasons.append("trace_outside_trial")
        if measured is not None and (measured < 0 or abs(elapsed - measured) > 5_000):
            reasons.append("clock_disagreement")
        if not timestamps or measured is None:
            reasons.append("missing_timing_evidence")
        trial["timing_audit"] = {
            "status": "unvalidated" if reasons else "within_recorded_bounds",
            "reasons": reasons, "trial_elapsed_ms": round(elapsed, 3),
            "before_first_event_ms": round(first, 3) if first is not None else None,
            "trace_span_ms": round((timestamps[-1] - timestamps[0]).total_seconds() * 1000, 3)
            if timestamps else None,
        }
        group = audit.setdefault(result["agent"], {"samples": [], "excluded_executed": 0, "flagged_trials": 0})
        group["flagged_trials"] += bool(reasons)
        if result["status"] == "executed":
            if reasons:
                group["excluded_executed"] += 1
            else:
                group["samples"].append(measured)
    for comparison in report["comparisons"]:
        group = audit[comparison["agent"]]
        values = group.pop("samples")
        comparison["audited_wall_latency_ms"] = dict(
            group, runs=len(values), mean=mean(values) if values else None, median=median(values) if values else None
        )


def rescore(raw: bytes) -> dict:
    report = json.loads(raw.decode("utf-8-sig"))
    dataset = load_dataset()
    dataset_digest = hashlib.sha256(files("sentineleval").joinpath(
        f"dataset-v{dataset.dataset_version}.json"
    ).read_bytes()).hexdigest()
    if (report["dataset_sha256"] != dataset_digest or report["dataset_version"] != dataset.dataset_version
            or report["agenttrust_source_sha256"] != dataset.agenttrust_source_sha256):
        raise ValueError("Saved benchmark does not match the pinned dataset and AgentTrust source.")
    results = [DatasetResult.model_validate(trial["result"]) for trial in report["trials"]]
    pairs = score_results(dataset, results)
    for trial, (score, _) in zip(report["trials"], pairs, strict=True):
        trial["score"] = score
    report["comparisons"] = aggregate(pairs, dataset)
    report["rescored_at"] = now()
    report["original_report_sha256"] = hashlib.sha256(raw).hexdigest()
    report = TypeAdapter(dict).dump_python(report, mode="json")
    if report["mode"] == "live_groq":
        audit_timing(report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory for the rescored reports")
    args = parser.parse_args()
    try:
        report = rescore(args.report.read_bytes())
        args.output_dir.mkdir(parents=True)
        name = "live" if report["mode"] == "live_groq" else "offline"
        (args.output_dir / f"{name}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (args.output_dir / f"{name}.md").write_text(markdown(report) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print(args.output_dir.resolve())


if __name__ == "__main__":
    main()
