"""Export the API's sanitized report projection without copying raw archives."""

import argparse
import json
from pathlib import Path

from .report_api import ReportArchive


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--offline", type=Path, help="export an offline benchmark instead of the two audited defaults")
    args = parser.parse_args()
    if args.offline is not None:
        archive = ReportArchive(args.offline.parent, {"offline": Path(args.offline.name)})
    else:
        archive = ReportArchive(Path("results"))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(archive.bundle(), stream, separators=(",", ":"))
        stream.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
