"""Opt-in 4 GB preset keeps bounds without disabling GPU auto-detection."""
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.config import OllamaConfig, load_config
from hinata.core.llm_manager import LLMManager


class LowMemoryProfileTests(unittest.TestCase):
    def test_preset_loads_and_shares_small_model(self):
        config = load_config(Path(__file__).resolve().parents[1] / "config.4gb.example.toml")
        self.assertEqual(config.ollama.hardware_profile, "low_memory")
        self.assertEqual(config.ollama.planner_model, "")
        self.assertFalse(config.ollama.auto_pull)
        self.assertTrue(config.ollama.strict_model_pin)
        self.assertEqual(config.agentic.max_parallel_readonly, 1)
        self.assertEqual(config.thinking.mode, "off")

    def test_tuning_does_not_expand_context_or_force_cpu(self):
        manager = LLMManager(OllamaConfig(hardware_profile="low_memory", context_tokens=8192,
                                          threads=8, max_tokens=2048))
        with patch("hinata.core.providers.HardwareCapabilityService.detect", side_effect=AssertionError("no auto expansion")):
            options = manager._build_options()
        self.assertEqual(options["num_ctx"], 2048)
        self.assertEqual(options["num_thread"], 2)
        self.assertEqual(options["num_batch"], 64)
        self.assertEqual(options["num_predict"], 256)
        self.assertNotIn("num_gpu", options)  # Ollama chooses supported GPU offload.
        self.assertEqual(manager.context_manager.max_context_tokens, 2048)

    def test_smaller_user_context_is_preserved(self):
        manager = LLMManager(OllamaConfig(hardware_profile="low_memory", context_tokens=1024, threads=1))
        options = manager._build_options()
        self.assertEqual(options["num_ctx"], 1024)
        self.assertEqual(options["num_thread"], 1)


class LowMemoryLauncherTests(unittest.TestCase):
    def test_launcher_uses_its_own_folder_and_preserves_exit_code(self):
        root = Path(__file__).resolve().parents[1]
        raw = (root / "start-4gb.cmd").read_bytes()
        script = raw.decode("ascii")
        self.assertIn(b"\r\n", raw)
        self.assertIn('pushd "%~dp0"', script)
        self.assertIn('call "%~dp0hinata.cmd" --config "%~dp0config.4gb.example.toml" --fast gui', script)
        self.assertIn('set "HINATA_EXIT=%ERRORLEVEL%"', script)
        self.assertIn('exit /b %HINATA_EXIT%', script)
        self.assertNotIn("ollama pull", script)
