"""OS-level network boundary acceptance for sandboxed native child processes.

GAP-SECURITY-001: the app-level Python socket guard cannot constrain native
(non-Python) child processes. On Linux, ``IsolatedSandboxRunner`` instead wraps
every supervised command in a fresh user + network namespace
(``unshare --user --map-root-user --net --fork``), so the kernel itself has no
route for the child. These tests prove that boundary empirically by running
native children that attempt real TCP connects and asserting the kernel
refused them (``Network is unreachable`` / ENETUNREACH) — evidence, not a
claim.

When ``unshare`` is unavailable on the host, the OS boundary cannot be
demonstrated there; the boundary tests skip with a NOT_RUN reason, and the
honest fallback reporting is still regression-tested.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.automation.workspace import (
    IsolatedSandboxRunner,
    _linux_netns_supported,
)

NETNS_BACKEND = "linux_user_net_namespace+rlimit+socket_guard"
FALLBACK_SCOPE = "Python guard; native egress not guaranteed"


def _bash_probe(target_host: str, target_port: int) -> list[str]:
    """Native (non-Python) TCP attempt via bash /dev/tcp.

    Exits 0 with BLOCKED when the connection is refused by the kernel and
    exits 1 with CONNECTED otherwise, so the runner's exit code carries the
    verdict and the output carries the kernel's own error text.
    """
    script = (
        'if { exec 3<>/dev/tcp/' + str(target_host) + "/" + str(target_port) + '; } 2>&1; then '
        "echo CONNECTED; exit 1; else echo BLOCKED; exit 0; fi"
    )
    return ["bash", "-c", script]


class OSNetworkBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.netns = _linux_netns_supported()
        self.bash = shutil.which("bash")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name)

    def _require_netns(self) -> None:
        if not self.netns:
            self.skipTest(
                "unshare network namespace unavailable on this host; "
                "OS-level boundary NOT_RUN here, fallback backend reported honestly"
            )
        if self.bash is None:
            self.skipTest("bash not available for native-child probe")

    def test_netns_backend_detected_and_reported(self) -> None:
        result = IsolatedSandboxRunner().run_command(
            [sys.executable, "-c", "print('alive')"], cwd=self.cwd, timeout_seconds=10
        )
        if self.netns:
            self.assertEqual(result["isolation_backend"], NETNS_BACKEND)
            self.assertEqual(result["network_scope"], "OS namespace")
        else:
            self.assertNotEqual(result["isolation_backend"], NETNS_BACKEND)
            self.assertEqual(result["network_scope"], FALLBACK_SCOPE)

    def test_native_bash_child_public_egress_refused_by_kernel(self) -> None:
        self._require_netns()
        runner = IsolatedSandboxRunner()
        result = runner.run_command(
            [self.bash, "-c",
             "if { exec 3<>/dev/tcp/1.1.1.1/53; } 2>&1; then "
             "echo CONNECTED; exit 1; else echo BLOCKED; exit 0; fi"],
            cwd=self.cwd, timeout_seconds=10,
        )
        combined = (result["stdout"] + result["stderr"]).lower()
        self.assertEqual(result["exit_code"], 0, combined)
        self.assertIn("blocked", result["stdout"].lower())
        # Kernel evidence, not an app-level message:
        self.assertTrue(
            "network is unreachable" in combined or "enetunreach" in combined,
            f"expected kernel-level refusal, got: {combined!r}",
        )
        self.assertEqual(result["isolation_backend"], NETNS_BACKEND)
        self.assertNotIn("CONNECTED", result["stdout"])

    def test_native_bash_child_loopback_unreachable_in_fresh_namespace(self) -> None:
        self._require_netns()
        # A fresh network namespace has no working loopback interface, so
        # even 127.0.0.1 is kernel-unroutable for the child.
        result = IsolatedSandboxRunner().run_command(
            _bash_probe("127.0.0.1", 9), cwd=self.cwd, timeout_seconds=10,
        )
        combined = (result["stdout"] + result["stderr"]).lower()
        self.assertEqual(result["exit_code"], 0, combined)
        self.assertIn("blocked", result["stdout"].lower())
        self.assertTrue(
            "network is unreachable" in combined or "enetunreach" in combined,
            f"expected kernel-level refusal of loopback, got: {combined!r}",
        )

    def test_python_probe_reports_hard_os_unroutable(self) -> None:
        self._require_netns()
        report = IsolatedSandboxRunner().verify_network_blocked(self.cwd)
        self.assertTrue(report["blocked"], report)
        self.assertTrue(
            report["hard_os_unroutable"],
            f"expected kernel-level (hard) unroutability, got: {report}",
        )
        self.assertEqual(report["isolation_backend"], NETNS_BACKEND)

    def test_fallback_backend_reports_native_egress_not_guaranteed(self) -> None:
        # Regression test for the honest fallback: when the host cannot
        # demonstrate the OS namespace, the runner must say the native egress
        # is NOT guaranteed instead of implying isolation.
        with patch("hinata.automation.workspace._linux_netns_supported", return_value=False):
            runner = IsolatedSandboxRunner()
        result = runner.run_command(
            [sys.executable, "-c", "print('alive')"], cwd=self.cwd, timeout_seconds=10
        )
        self.assertEqual(result["network_scope"], FALLBACK_SCOPE)
        self.assertNotEqual(result["isolation_backend"], NETNS_BACKEND)


if __name__ == "__main__":
    unittest.main()
