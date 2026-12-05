"""Portable test runner with machine-readable coverage and a no-skips gate."""
from __future__ import annotations

import argparse
import compileall
import json
import os
import sys
import unittest
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent.parent


class ReportingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed: list[str] = []

    def addSuccess(self, test):  # noqa: N802 - unittest API
        super().addSuccess(test)
        self.passed.append(test.id())


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


def make_report(result, discovered):
    return {
        "schema": "hinata.test-results/v1", "platform": sys.platform,
        "discovered": sorted(discovered), "passed": sorted(result.passed),
        "skipped": [{"id": test.id(), "reason": reason} for test, reason in result.skipped],
        "failures": [{"id": test.id(), "traceback": text} for test, text in result.failures],
        "errors": [{"id": test.id(), "traceback": text} for test, text in result.errors],
        "expected_failures": [test.id() for test, _ in result.expectedFailures],
        "unexpected_successes": [test.id() for test in result.unexpectedSuccesses],
        "tests_run": result.testsRun,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Write per-test results, including every skip reason")
    parser.add_argument("--fail-on-skip", action="store_true", help="Fail validation if even one test is skipped")
    args = parser.parse_args()
    # Keep GUI tests headless; no replacement of the real GUI or test methods.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if not compileall.compile_dir(ROOT / "hinata", quiet=1):
        raise SystemExit("Python compilation failed")
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    discovered = list(test_ids(suite))
    result = cast(ReportingResult, unittest.TextTestRunner(verbosity=2, resultclass=ReportingResult).run(suite))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Check annotations remain readable through the GitHub API even when a
        # client cannot reach the separate artifact/log storage hosts.
        for test, text in [*result.failures, *result.errors]:
            message = (test.id() + "\n" + text)[-3500:]
            escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print("::error title=Test failure::" + escaped)
        summary = json.dumps({"passed": len(result.passed), "tests_run": result.testsRun,
                              "skipped": [{"id": t.id(), "reason": r} for t, r in result.skipped]})
        print("::notice title=Test coverage summary::" + summary.replace("%", "%25"))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(make_report(result, discovered), indent=2) + "\n", encoding="utf-8")
    if args.fail_on_skip and result.skipped:
        print(f"INCOMPLETE: {len(result.skipped)} skipped tests; zero-skips validation FAILED", file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
