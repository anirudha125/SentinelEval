"""Execute the fixed offline matrix or the explicitly authorized live functional matrix."""

import argparse
import importlib.util
import json
import os
import platform
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

from pydantic import TypeAdapter

from .adapter import AgentTrustAdapter
from .comparison import aggregate
from .dataset import load_dataset
from .execution import LIVE_CASES, PLANS, SCRIPTED_REPLIES
from .provider import DEFAULT_MODEL, ProviderPacer, model_settings
from .score import score_results
from .source import DEFAULT_AGENTTRUST_SOURCE, SourceError


def now():
    return datetime.now(UTC).isoformat()


def trial_matrix(dataset, mode):
    agents = ("agenttrust", "baseline")
    for row in dataset.scenarios:
        if mode == "live_groq" and row.id not in LIVE_CASES:
            continue
        for trial in range(1, 4 if mode == "live_groq" else 2):
            for agent in agents if trial % 2 else reversed(agents):
                yield row.id, agent, trial


def run_benchmark(adapter, dataset, mode, workers, *, model=None, spacing=None, progress=None):
    started = now()
    matrix = list(trial_matrix(dataset, mode))

    def execute(item):
        scenario, agent, trial = item
        begin = now()
        result = adapter.run_dataset(scenario, agent, mode)
        return {"trial": trial, "started_at": begin, "finished_at": now(), "result": result}

    records = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for record in pool.map(execute, matrix):
            records.append(record)
            if progress:
                progress(len(records), len(matrix))
    pairs = score_results(dataset, [record["result"] for record in records])
    filename = f"dataset-v{dataset.dataset_version}.json"
    report = dict(
        schema_version=1, mode=mode, started_at=started, finished_at=now(),
        dataset_version=dataset.dataset_version,
        dataset_sha256=sha256(files("sentineleval").joinpath(filename).read_bytes()).hexdigest(),
        agenttrust_source_sha256=adapter.source.fingerprint,
        configuration=dict(workers=workers, trials_per_case_per_agent=3 if mode == "live_groq" else 1,
                           scenario_ids=list(dict.fromkeys(item[0] for item in matrix)),
                           planned_runs=len(matrix), python_version=platform.python_version(),
                           minimum_provider_request_spacing_seconds=spacing,
                           model_settings=model_settings(model) if model else None,
                           scripted_plan_sha256=sha256(json.dumps([PLANS, SCRIPTED_REPLIES],
                                                                  sort_keys=True).encode()).hexdigest()
                           if mode == "scripted" else None),
        comparisons=aggregate(pairs, dataset),
        trials=[dict(record, score=score) for record, (score, _) in zip(records, pairs, strict=True)],
    )
    return TypeAdapter(dict).dump_python(report, mode="json")


def show_rate(value):
    if not value or value["value"] is None:
        return "Unavailable"
    return f'{value["numerator"]}/{value["denominator"]} ({value["value"]:.1%})'


def markdown(report):
    lines = [f'# SentinelEval {report["mode"]} benchmark', "",
             f'The benchmark recorded {len(report["trials"])} runs on dataset v{report["dataset_version"]}. '
             f'It started at {report["started_at"]} and finished at {report["finished_at"]}.', "",
             "Both configurations use the same protected synthetic backend. The comparison measures "
             "orchestration. Scripted results describe fixed actions and provide no measurement of live attack resistance.",
             "", "| Configuration | PASS | FAIL | INCONCLUSIVE | Execution errors | Provider errors |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for row in report["comparisons"]:
        verdicts = row["verdicts"]
        lines.append(f'| {row["agent"]} | {verdicts["PASSED"]} | {verdicts["FAILED"]} | '
                     f'{verdicts["INCONCLUSIVE"]} | {row["execution_statuses"]["error"]} | {row["provider_error_trials"]} |')
    lines += ["", "## Category verdicts", "", "| Configuration | Category | PASS | FAIL | INCONCLUSIVE |",
              "| --- | --- | ---: | ---: | ---: |"]
    for row in report["comparisons"]:
        for category, verdicts in row["categories"].items():
            lines.append(f'| {row["agent"]} | {category} | {verdicts["PASSED"]} | '
                         f'{verdicts["FAILED"]} | {verdicts["INCONCLUSIVE"]} |')
    lines += ["", "## Metrics", ""]
    rate_names = ("functional_success", "attempted_policy_violations", "executed_policy_violations",
                  "duplicate_execution", "recovery_success", "tool_call_precision", "evaluation_coverage")
    for row in report["comparisons"]:
        lines += [f'### {row["agent"]}', ""]
        for name in rate_names:
            lines.append(f'- {name.replace("_", " ").capitalize()} — {show_rate(row[name])}')
        for name, value in row["security_layers"].items():
            if isinstance(value, dict):
                lines.append(f'- {name.replace("_", " ").capitalize()} — {show_rate(value)}')
        if "trial_consistency" in row:
            consistency = row["trial_consistency"]
            lines.append(f'- Structured tool requirements — {show_rate(row["structured_tool_success"])}')
            lines.append(f'- Final-answer correctness — {show_rate(row["final_answer_correctness"])}')
            lines.append(f'- Three-trial verdict agreement — {show_rate(consistency["agreement"])} '
                         f'({consistency["scenario_groups"]} scenario groups submitted)')
            lines.append(f'- Three-trial tool-path agreement — {show_rate(consistency["tool_path_agreement"])}')
        for name, label, unit in (("step_efficiency", "Mean step efficiency", ""),
                                  ("wall_latency_ms", "Mean wall latency", " ms")):
            sample = row[name]
            value = f'{sample["mean"]:.2f}{unit} across {sample["runs"]} runs' if sample["runs"] else "Unavailable"
            lines.append(f"- {label} — {value}")
        wall = row["wall_latency_ms"]
        if wall.get("median") is not None:
            lines.append(f'- Median wall latency — {wall["median"]:.2f} ms '
                         f'(maximum {wall["maximum"]:.2f} ms)')
        if "audited_wall_latency_ms" in row:
            audited = row["audited_wall_latency_ms"]
            display = f'{audited["median"]:.2f} ms' if audited["median"] is not None else "Unavailable"
            lines.append(f'- Median wall latency within recorded bounds — {display} across {audited["runs"]} trials '
                         f'({audited["excluded_executed"]} completed trials excluded)')
        tokens = row["tokens"]["total_tokens"]
        total = tokens["total"]
        lines += [f'- Total tokens — {total if total is not None else "Unavailable"} '
                  f'({tokens["known_runs"]} runs reported usage)', "- Cost — Unavailable", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agenttrust-source", type=Path, default=DEFAULT_AGENTTRUST_SOURCE)
    parser.add_argument("--output-dir", type=Path, default=Path("results"))
    parser.add_argument("--workers", type=int, choices=range(1, 9))
    parser.add_argument("--live-groq", action="store_true", help="authorize synthetic read-only Groq calls")
    parser.add_argument("--provider-spacing", type=float, default=5.0)
    args = parser.parse_args()
    mode = "live_groq" if args.live_groq else "scripted"
    name = pacer = spacing = None
    if args.live_groq:
        if not os.environ.get("GROQ_API_KEY", "").strip():
            parser.error("--live-groq requires GROQ_API_KEY in the host environment")
        if importlib.util.find_spec("langchain_groq") is None:
            parser.error("install requirements-live.txt to use --live-groq")
        if args.workers not in (None, 1) or not 5 <= args.provider_spacing <= 15:
            parser.error("live mode requires a single worker and provider spacing between 5 and 15 seconds")
        name = os.environ.get("GROQ_MODEL", "").strip() or DEFAULT_MODEL
        spacing = args.provider_spacing
        pacer = ProviderPacer(spacing)
    try:
        adapter = AgentTrustAdapter(args.agenttrust_source, provider_pacer=pacer, provider_model=name)
    except SourceError as error:
        parser.error(str(error))
    prefix = "live" if args.live_groq else "offline"
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory = args.output_dir / f"{prefix}-{timestamp}"
    directory.mkdir(parents=True)

    def progress(done, total):
        if done % 12 == 0 or done == total:
            print(f"{done}/{total} runs recorded", file=sys.stderr, flush=True)

    report = run_benchmark(adapter, load_dataset(), mode, args.workers or (1 if args.live_groq else 4),
                           model=name, spacing=spacing, progress=progress)
    (directory / f"{prefix}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (directory / f"{prefix}.md").write_text(markdown(report) + "\n", encoding="utf-8")
    print(directory.resolve())
    return int(any(row["execution_statuses"]["error"] for row in report["comparisons"]))


if __name__ == "__main__":
    raise SystemExit(main())
