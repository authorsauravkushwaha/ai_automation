"""The kernel OOM gate must not confuse a crash with a kernel kill."""
import json
import subprocess
import unittest
from unittest.mock import patch

from scripts.kernel_oom_acceptance import run


class KernelOomTests(unittest.TestCase):
    def probe(self, killed=True, code=137):
        info = [{"State": {"OOMKilled": killed, "ExitCode": code},
                 "HostConfig": {"Memory": 134217728, "MemorySwap": 134217728},
                 "Image": "sha256:test"}]
        with patch("scripts.kernel_oom_acceptance.subprocess.run", side_effect=[
            subprocess.CompletedProcess([], code, "allocation-started\n", ""),
            subprocess.CompletedProcess([], 0, json.dumps(info), ""),
            subprocess.CompletedProcess([], 0, "", ""),
        ]) as mocked:
            result = run("python:3.11-slim")
        self.assertEqual(mocked.call_args_list[-1].args[0][:3], ["docker", "rm", "-f"])
        return result

    def test_kernel_kill_passes(self):
        self.assertEqual(self.probe()["verdict"], "PASS")

    def test_sigkill_without_oom_fails(self):
        self.assertEqual(self.probe(killed=False)["verdict"], "FAIL")

    def test_normal_failure_fails(self):
        self.assertEqual(self.probe(code=1)["verdict"], "FAIL")

    def test_launch_failure_still_cleans_up(self):
        with patch("scripts.kernel_oom_acceptance.subprocess.run", side_effect=[
            subprocess.TimeoutExpired("docker", 120),
            subprocess.CompletedProcess([], 0, "", ""),
        ]) as mocked:
            with self.assertRaises(subprocess.TimeoutExpired):
                run("python:3.11-slim")
        self.assertEqual(mocked.call_args_list[-1].args[0][:3], ["docker", "rm", "-f"])
