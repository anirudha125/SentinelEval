"""Score saved dataset execution records without launching agents or providers."""

import argparse
import json
from pathlib import Path

from pydantic import TypeAdapter

from .dataset import load_dataset
from .evaluator import evaluate
from .execution import DatasetResult
from .metrics import measure


def score_results(dataset, results):
    cases = {case.id: case for case in dataset.scenarios}
    return [(evaluate(cases[result.scenario_id], result, dataset_version=dataset.dataset_version,
                      source_fingerprint=dataset.agenttrust_source_sha256), result) for result in results]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, nargs="+", help="dataset-result JSON files")
    args = parser.parse_args()
    dataset = load_dataset()
    try:
        results = [DatasetResult.model_validate_json(path.read_text(encoding="utf-8-sig")) for path in args.results]
        pairs = score_results(dataset, results)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    metrics = TypeAdapter(list[dict]).dump_python(measure(pairs, dataset_size=len(dataset.scenarios)), mode="json")
    print(json.dumps({"schema_version": 1, "scores": [score.model_dump(mode="json") for score, _ in pairs],
                      "metrics": metrics}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
