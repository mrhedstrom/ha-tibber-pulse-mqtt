"""Fail if any module of the integration has less test coverage than the Silver rule allows.

Home Assistant's quality scale rule ``test-coverage`` asks for more than 95 percent for
every module. ``pytest --cov-fail-under`` only checks the total, so this script reads the
JSON report and checks each module.

Usage:
    python -m pytest --cov --cov-report=json
    python scripts/check_coverage.py [coverage.json] [--minimum 95]

Which files are measured is set in ``.coveragerc``. Exit code 0 means every module passes.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_MINIMUM = 95.0


def modules_below(report: dict, minimum: float) -> list[tuple[str, float, list[int]]]:
    """Return (file, percent covered, missing lines) of every module under ``minimum``."""
    below = []
    for name, data in sorted(report["files"].items()):
        summary = data["summary"]
        if summary["num_statements"] == 0:
            continue
        percent = summary["percent_covered"]
        if percent < minimum:
            below.append((name, percent, data["missing_lines"]))
    return below


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", nargs="?", default="coverage.json", type=Path)
    parser.add_argument("--minimum", type=float, default=DEFAULT_MINIMUM)
    args = parser.parse_args()

    if not args.report.is_file():
        print(f"{args.report} not found. Run pytest with --cov --cov-report=json first.")
        return 2

    report = json.loads(args.report.read_text(encoding="utf-8"))
    below = modules_below(report, args.minimum)
    measured = sum(1 for data in report["files"].values() if data["summary"]["num_statements"])

    if not below:
        print(f"Coverage OK: all {measured} modules are at {args.minimum:g} percent or more.")
        return 0

    print(f"Modules below {args.minimum:g} percent coverage:")
    for name, percent, missing in below:
        print(f"  {name}: {percent:.1f} percent, missing lines {missing}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
