"""Regression tests for the opt-in target-hardware acceptance path.

The Windows acceptance scripts and the real-model harness cannot execute on a
Linux CI box, so these tests pin their CONTRACT: the evidence schema, the
probe targets, the cleanup behavior, the exit-code meaning, and — above all —
that the scripts never install anything on the owner's machine.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ISOLATION_PS1 = ROOT / "scripts" / "windows_isolation_acceptance.ps1"
HARDWARE_PS1 = ROOT / "scripts" / "hardware_acceptance.ps1"
EVALUATE_PY = ROOT / "scripts" / "evaluate_ultron_local.py"

INSTALL_MARKERS = (
    "Install-WindowsFeature",
    "Enable-WindowsOptionalFeature",
    "Install-Module",
    "Install-Package",
    "winget install",
    "dism /online /enable-feature",
)


def _load_evaluate_module():
    spec = importlib.util.spec_from_file_location("evaluate_ultron_local", EVALUATE_PY)
    module = importlib.util.module_from_spec(spec)
    sys.modules["evaluate_ultron_local"] = module
    spec.loader.exec_module(module)
    return module


class AcceptanceScriptContractTests(unittest.TestCase):
    def test_windows_isolation_script_exists(self) -> None:
        self.assertTrue(ISOLATION_PS1.is_file())

    def test_windows_isolation_script_contract(self) -> None:
        text = ISOLATION_PS1.read_text(encoding="utf-8")
        self.assertIn("hinata.windows-isolation-acceptance/v1", text)
        # Probes must cover public egress AND loopback:
        self.assertIn("1.1.1.1", text)
        self.assertIn("127.0.0.1", text)
        # The temporary firewall rule must be removed in cleanup:
        self.assertIn("finally {", text)
        self.assertIn("netsh advfirewall firewall delete rule", text)
        # Exit-code contract: 0 PASS / 2 PARTIAL / 1 otherwise:
        self.assertIn('"PASS" { 0 }', text)
        self.assertIn('"PARTIAL" { 2 }', text)
        # Never installs:
        for marker in INSTALL_MARKERS:
            self.assertNotIn(marker, text, f"script must not install: {marker}")

    def test_hardware_acceptance_script_exists(self) -> None:
        self.assertTrue(HARDWARE_PS1.is_file())

    def test_hardware_acceptance_script_contract(self) -> None:
        text = HARDWARE_PS1.read_text(encoding="utf-8")
        self.assertIn("hinata.hardware-acceptance/v1", text)
        for scenario in ("inventory", "window_grounding", "resource_budget",
                         "voice_barge_in", "low_confidence_clarification"):
            self.assertIn(scenario, text, f"missing scenario {scenario}")
        # Owner-participation scenarios default to pending, not passed:
        self.assertIn("MANUAL_PENDING", text)
        # Never installs:
        for marker in INSTALL_MARKERS:
            self.assertNotIn(marker, text, f"script must not install: {marker}")


class UltronAcceptanceVerdictTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _load_evaluate_module()

    def test_pass_requires_complete_and_no_failures(self) -> None:
        self.assertEqual(self.module.acceptance_verdict([], complete=True), "PASS")

    def test_incomplete_run_without_failures_is_not_complete(self) -> None:
        self.assertEqual(self.module.acceptance_verdict([], complete=False), "NOT_COMPLETE")

    def test_fail_wins_over_incomplete(self) -> None:
        self.assertEqual(
            self.module.acceptance_verdict(["ultra accuracy below required threshold"],
                                           complete=False),
            "FAIL",
        )

    def test_quality_failures_detects_runtime_errors(self) -> None:
        summary = {"modes": {"ultra": {"accuracy": 1.0}}, "regressions": [],
                   "runtime_errors": 1}
        failures = self.module.quality_failures(summary, min_accuracy=0.5, max_regressions=0)
        self.assertIn("runtime/engine/stage errors", failures)

    def test_quality_failures_detects_low_accuracy_and_regressions(self) -> None:
        summary = {"modes": {"ultra": {"accuracy": 0.4}},
                   "regressions": [{"case": "arithmetic", "repeat": 0}],
                   "runtime_errors": 0}
        failures = self.module.quality_failures(summary, min_accuracy=0.75, max_regressions=0)
        self.assertIn("ultra accuracy below required threshold", failures)
        self.assertIn("paired answer regressions exceed limit", failures)

    def test_harness_documents_schema_and_exit_contract(self) -> None:
        text = EVALUATE_PY.read_text(encoding="utf-8")
        self.assertIn("hinata.ultron-local-acceptance/v1", text)
        self.assertIn("exit 0 = PASS", text)
        self.assertIn("2 = NOT_COMPLETE", text)
        # The recorded report must carry the schema + model digest:
        self.assertIn('schema="hinata.ultron-local-acceptance/v1"', text)
        self.assertIn("model_digest", text)


if __name__ == "__main__":
    unittest.main()
