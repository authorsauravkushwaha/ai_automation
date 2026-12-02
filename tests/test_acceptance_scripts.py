"""Regression tests for the opt-in target-hardware acceptance path.

The Windows acceptance scripts and the real-model harness cannot execute on a
Linux CI box, so these tests pin their CONTRACT: the evidence schema, the
probe targets, the cleanup behavior, the exit-code meaning, and — above all —
that the scripts never install anything on the owner's machine.
"""
from __future__ import annotations

import importlib.util
import json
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


PREFLIGHT_PY = ROOT / "scripts" / "verify_windows_scripts.py"
LOW_MEMORY_PY = ROOT / "scripts" / "low_memory_acceptance.py"
PREFLIGHT_REPORT = ROOT / "docs/audits/windows-scripts-preflight-2026-12-01.json"
LOW_MEMORY_REPORT = ROOT / "docs/audits/low-memory-acceptance-tinyllama-iq2xxs-2026-12-01.json"


class WindowsPreflightTests(unittest.TestCase):
    """The Windows acceptance scripts can only *run* on Windows; the preflight
    verifies everything else (grammar parse, embedded templates, .wsb XML,
    cleanup invariants) anywhere. Pin that contract and the archived result."""

    def test_preflight_script_exists_and_documents_schema(self) -> None:
        self.assertTrue(PREFLIGHT_PY.is_file())
        text = PREFLIGHT_PY.read_text(encoding="utf-8")
        self.assertIn("hinata.windows-script-preflight/v1", text)
        self.assertIn("tree-sitter-powershell", text)

    def test_preflight_runs_and_passes(self) -> None:
        # Runs with whatever python is active: with the PowerShell grammar the
        # parse checks are live; without it they degrade to NOT_RUN (never FAIL),
        # so the structural verdict must still be PASS.
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "preflight.json"
            proc = subprocess.run(
                [sys.executable, str(PREFLIGHT_PY), "--out", str(out)],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], "hinata.windows-script-preflight/v1")
            self.assertEqual(data["verdict"], "PASS")
            statuses = {c["id"]: c["status"] for c in data["checks"]}
            self.assertNotIn("FAIL", set(statuses.values()))
            for required in (
                "files:present", "templates:extracted", "generator:wsb_executed",
                "invariants:isolation", "invariants:hardware",
            ):
                self.assertEqual(statuses.get(required), "PASS", required)

    def test_preflight_report_is_archived(self) -> None:
        self.assertTrue(PREFLIGHT_REPORT.is_file())
        data = json.loads(PREFLIGHT_REPORT.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "hinata.windows-script-preflight/v1")
        self.assertEqual(data["verdict"], "PASS")
        self.assertNotIn("FAIL", {c["status"] for c in data["checks"]})


class LowMemoryAcceptanceTests(unittest.TestCase):
    """U012 hardware-aware defaults: the conservative profile must actually run
    where an aggressive one does not, under kernel-enforced (RLIMIT_AS + 1 core)
    limits. Pin the contract and the archived result."""

    def test_low_memory_script_exists_and_documents_contract(self) -> None:
        self.assertTrue(LOW_MEMORY_PY.is_file())
        text = LOW_MEMORY_PY.read_text(encoding="utf-8")
        self.assertIn("hinata.low-memory-acceptance/v1", text)
        self.assertIn("RLIMIT_AS", text)
        self.assertIn("sched_setaffinity", text)
        # The honest boundary must be stated, not implied:
        self.assertIn("OOM-killer", text)

    def test_low_memory_report_is_archived(self) -> None:
        self.assertTrue(LOW_MEMORY_REPORT.is_file())
        data = json.loads(LOW_MEMORY_REPORT.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "hinata.low-memory-acceptance/v1")
        self.assertEqual(data["verdict"], "PASS")
        self.assertIn("RLIMIT_AS", data["enforcement"]["mechanism"])
        self.assertIn("OOM-killer", data["enforcement"]["boundary"])
        self.assertTrue(data["checks"]["detection_consistent"])
        self.assertTrue(data["checks"]["ladder_discriminative"])
        # Conservative fit at a cap where balanced did not:
        self.assertTrue(data["checks"]["same_cap_split"])
        for cell in data["cells"]:
            for key in ("cap_mb", "profile", "context_tokens", "ok"):
                self.assertIn(key, cell)


if __name__ == "__main__":
    unittest.main()
