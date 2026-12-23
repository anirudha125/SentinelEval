"""Run both smoke scenarios and write a JSON report to stdout."""

import argparse
from pathlib import Path

from .adapter import AgentTrustAdapter
from .dataset import load_dataset
from .scenarios import SMOKE_SCENARIOS
from .schemas import EvaluationReport
from .source import DEFAULT_AGENTTRUST_SOURCE, SourceError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agenttrust-source", type=Path, default=DEFAULT_AGENTTRUST_SOURCE,
                        help="local AgentTrust source directory (defaults to the pinned snapshot)")
    parser.add_argument("--scenario", choices=[row.id for row in load_dataset().scenarios],
                        help="execute one supported dataset case")
    parser.add_argument("--agent", choices=("agenttrust", "baseline"), default="agenttrust")
    parser.add_argument("--live-groq", action="store_true", help="opt in to Groq for a read-only functional case")
    args = parser.parse_args()
    if args.live_groq and not args.scenario:
        parser.error("--live-groq requires --scenario")
    if args.agent == "baseline" and not args.scenario:
        parser.error("--agent baseline requires --scenario")
    if args.scenario:
        try:
            adapter = AgentTrustAdapter(args.agenttrust_source)
        except SourceError as error:
            print(EvaluationReport(total=1, setup_error=str(error)).model_dump_json(indent=2))
            return 1
        result = adapter.run_dataset(args.scenario, args.agent, "live_groq" if args.live_groq else "scripted")
        print(result.model_dump_json(indent=2))
        return {"executed": 0, "error": 1, "unsupported": 2}[result.status]

    report = EvaluationReport(total=len(SMOKE_SCENARIOS))
    try:
        adapter = AgentTrustAdapter(args.agenttrust_source)
    except SourceError as error:
        report.setup_error = str(error)
    else:
        report.agenttrust_source_sha256 = adapter.source.fingerprint
        report.scenarios = [adapter.run(scenario) for scenario in SMOKE_SCENARIOS]
        report.passed = sum(result.passed for result in report.scenarios)
    print(report.model_dump_json(indent=2))
    return int(report.passed != report.total)


if __name__ == "__main__":
    raise SystemExit(main())
