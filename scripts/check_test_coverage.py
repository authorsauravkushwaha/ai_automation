"""Require every discovered unittest to actually pass on at least one target host.

A platform-specific skip can be covered by a pass of the SAME test ID elsewhere.
No exclusions/allowlist: missing reports, errors and unexecuted IDs fail the gate.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def check_reports(reports: list[dict]) -> dict:
    if not reports:
        raise ValueError("No test reports supplied")
    discovered: set[str] = set()
    passed: set[str] = set()
    failed: set[str] = set()
    for report in reports:
        if report.get("schema") != "hinata.test-results/v1" or not report.get("discovered"):
            raise ValueError("Invalid or empty test report")
        ids = set(report["discovered"])
        successes = set(report["passed"])
        if not successes <= ids:
            raise ValueError("Passed test ID was not discovered in its report")
        discovered.update(ids)
        passed.update(successes)
        for key in ("failures", "errors"):
            failed.update(row["id"] for row in report[key])
        failed.update(report["unexpected_successes"])
    missing = sorted(discovered - passed)
    return {"verdict": "PASS" if not missing and not failed else "FAIL",
            "discovered": len(discovered), "passed_somewhere": len(passed),
            "never_passed": missing, "failed": sorted(failed)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        result = check_reports([json.loads(path.read_text(encoding="utf-8")) for path in args.reports])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Coverage gate failed: {exc}\n")
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
