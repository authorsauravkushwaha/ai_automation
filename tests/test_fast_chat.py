"""Fast chat reduces inference work, not permission checks or personalization."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.config import OllamaConfig
from hinata.core.llm_manager import LLMManager
from hinata.main import build_parser
from tests.helpers import make_assistant


class FastChatTests(unittest.TestCase):
    def test_default_conversation_uses_one_call_and_keeps_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            assistant = make_assistant(directory, ultron_enabled=None)
            try:
                assistant.set_runtime_llm_enabled(True)
                self.assertFalse(assistant.ultron_status()["enabled"])
                self.assertFalse(assistant.orchestrator.thinking_active)
                with patch.object(assistant.llm, "complete", return_value=json.dumps(
                    {"type": "chat", "content": "Hello!"}
                )) as complete, patch.object(assistant.thinking, "think") as think:
                    response = assistant.process_text("Hello, how are you doing today?")
                self.assertTrue(response.success, response.text)
                complete.assert_called_once()
                think.assert_not_called()
                self.assertEqual(complete.call_args.args[2], assistant.memory.preferences())
                self.assertIn("Hello", response.text)
                self.assertEqual(assistant.orchestrator.autonomy_mode, "APPROVED_PLAN")
            finally:
                assistant.close()

    def test_structured_command_still_avoids_model(self):
        with tempfile.TemporaryDirectory() as directory:
            assistant = make_assistant(directory, ultron_enabled=None)
            try:
                assistant.set_runtime_llm_enabled(True)
                with patch.object(assistant.llm, "complete") as complete:
                    response = assistant.process_text("system info")
                self.assertTrue(response.success, response.text)
                complete.assert_not_called()
            finally:
                assistant.close()

    def test_fast_flag_overrides_saved_slow_settings_without_rewriting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.toml"
            original = '[thinking]\nmode = "ultra"\n[agentic]\nultron_enabled = true\n'
            config.write_text(original, encoding="utf-8")
            environment = {**os.environ, "HINATA_DATA_DIR": str(root / "data")}
            result = subprocess.run(
                [sys.executable, "-m", "hinata", "--config", str(config), "--fast",
                 "--no-llm", "--no-speak", "status", "--no-model-check"],
                capture_output=True, text=True, env=environment, timeout=30, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            status = json.loads(result.stdout)["ultron"]
            self.assertFalse(status["enabled"])
            self.assertEqual(status["thinking_mode"], "off")
            self.assertEqual(config.read_text(encoding="utf-8"), original)

    def test_fast_flag_is_exclusive_with_ultron(self):
        parser = build_parser()
        self.assertTrue(parser.parse_args(["--fast", "gui"]).fast)
        with self.assertRaises(SystemExit):
            parser.parse_args(["--fast", "--ultron"])

    def test_small_talk_has_smaller_budget_but_plans_and_code_do_not(self):
        manager = LLMManager(OllamaConfig(hardware_profile="conservative_cpu"))
        self.assertEqual(manager._completion_budget("Hello", "chat"), 256)
        self.assertGreaterEqual(manager._completion_budget("Set things up", "planner"), 384)
        self.assertGreaterEqual(manager._completion_budget("Write code", "coder"), 1536)
        self.assertGreaterEqual(manager._completion_budget("Explain a hard topic", "chat"), 900)

    def test_explicit_unload_still_supported(self):
        manager = LLMManager(OllamaConfig(keep_alive="5m"))
        with patch.object(manager, "_prepare_model", return_value=("local", {})), patch.object(
            manager, "_request", return_value={"message": {"content": "ok"}}
        ) as request:
            manager.chat([], "system", keep_alive=0)
        self.assertEqual(request.call_args.args[1]["keep_alive"], 0)
