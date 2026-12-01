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

    def test_harness_openai_compatible_path_is_loopback_only(self) -> None:
        import sys
        import unittest.mock as mock

        text = EVALUATE_PY.read_text(encoding="utf-8")
        self.assertIn("loopback endpoints only", text)
        # A non-loopback endpoint must be refused before any inference:
        argv = ["evaluate_ultron_local.py", "--provider", "openai_compatible",
                "--api-base-url", "http://models.example.com/v1",
                "--api-model", "some-model"]
        with mock.patch.object(sys, "argv", argv):
            with self.assertRaises(SystemExit):
                self.module.main()

    def test_local_gguf_server_binds_loopback_and_rejects_streaming(self) -> None:
        text = (ROOT / "scripts" / "local_gguf_server.py").read_text(encoding="utf-8")
        # The server must bind loopback only and never support streaming:
        self.assertIn('("127.0.0.1", args.port)', text)
        self.assertIn("streaming is not supported", text)
        # No auth header handling and no model download:
        self.assertNotIn("Authorization", text)
        self.assertNotIn("urlopen", text)
        self.assertNotIn("requests.get", text)

    def test_real_tinyllama_acceptance_report_is_archived(self) -> None:
        # The December 2026 real-model run (TinyLlama 1.1B IQ2_XXS via the
        # loopback GGUF server) is archived with its schema + digest + verdict.
        import json

        path = ROOT / "docs/audits/ultron-real-model-tinyllama-iq2xxs-validation.json"
        self.assertTrue(path.is_file())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "hinata.ultron-local-acceptance/v1")
        self.assertEqual(data["provider"], "openai_compatible")
        self.assertEqual(data["verdict"], "FAIL")
        self.assertTrue(data["complete"])
        self.assertEqual(len(data["model_digest"]), 64)
        modes = data["summary"]["modes"]
        self.assertEqual(modes["off"]["total"], 8)
        self.assertEqual(modes["ultra"]["total"], 8)
        self.assertLess(modes["off"]["passed"], modes["ultra"]["passed"])
        # Every row must carry the real per-case model identity:
        for row in data["results"]:
            self.assertIn("@127.0.0.1", row["model_identity"])


if __name__ == "__main__":
    unittest.main()
