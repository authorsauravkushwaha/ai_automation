"""Coverage gates must not turn skips, expected failures or missing runs green."""
from __future__ import annotations

import io
import unittest

from scripts.check_test_coverage import check_reports
from scripts.run_tests import ReportingResult, make_report, test_ids


def report(discovered, passed=(), skipped=(), failures=()):
    return {"schema": "hinata.test-results/v1", "discovered": list(discovered),
            "passed": list(passed), "skipped": list(skipped), "failures": list(failures),
            "errors": [], "expected_failures": [], "unexpected_successes": []}


class TestReportingTests(unittest.TestCase):
    def test_skipped_test_is_not_coverage(self):
        result = check_reports([report(["a"], skipped=[{"id": "a", "reason": "missing"}])])
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual(result["never_passed"], ["a"])

    def test_platform_skip_needs_real_pass_on_other_host(self):
        result = check_reports([report(["linux", "windows"], ["linux"]),
                                report(["linux", "windows"], ["windows"])])
        self.assertEqual(result["verdict"], "PASS")

    def test_failure_cannot_be_hidden_by_pass_elsewhere(self):
        result = check_reports([report(["a"], failures=[{"id": "a"}]), report(["a"], ["a"])])
        self.assertEqual(result["verdict"], "FAIL")

    def test_no_reports_or_empty_report_rejected(self):
        for reports in [[], [{}], [report([])]]:
            with self.subTest(reports=reports), self.assertRaises(ValueError):
                check_reports(reports)

    def test_extra_success_id_rejected(self):
        with self.assertRaises(ValueError):
            check_reports([report(["a"], ["a", "invented"])])

    def test_expected_failure_does_not_count_as_pass(self):
        data = report(["a"])
        data["expected_failures"] = ["a"]
        self.assertEqual(check_reports([data])["verdict"], "FAIL")

    def test_runner_records_success_and_skip_without_editing_tests(self):
        class Cases(unittest.TestCase):
            def test_pass(self):
                pass

            @unittest.skip("needs different host")
            def test_skip(self):
                self.fail("must not run unsupported host test")

        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Cases)
        discovered = list(test_ids(suite))
        result = unittest.TextTestRunner(stream=io.StringIO(), resultclass=ReportingResult).run(suite)
        data = make_report(result, discovered)
        self.assertEqual(len(data["passed"]), 1)
        self.assertEqual(data["skipped"][0]["reason"], "needs different host")
        self.assertEqual(check_reports([data])["verdict"], "FAIL")

    def test_nested_suites_preserve_all_ids(self):
        case = unittest.FunctionTestCase(lambda: None)
        self.assertEqual(list(test_ids(unittest.TestSuite([unittest.TestSuite([case])]))), [case.id()])
