"""Business calculations and honest, multi-language coaching regressions."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.agents.coder import PolyglotCoder, resolve_language
from hinata.automation.file_manager import FileManager
from hinata.config import OllamaConfig, SecurityConfig
from hinata.core.business import unit_economics
from hinata.core.intent_parser import IntentParser
from hinata.core.jarvis_models import classify_task_model_role
from hinata.core.llm_manager import LLMManager
from hinata.security.action_validator import ActionValidator
from tests.helpers import make_assistant


class BusinessCoachTests(unittest.TestCase):
    def test_break_even_precision_and_nonpositive_contribution(self):
        result = unit_economics("10.00", "6.25", "100")
        self.assertEqual(result["contribution_per_unit"], "3.75")
        self.assertEqual(result["break_even_units"], 27)
        self.assertIsNone(unit_economics("5", "5", "100")["break_even_units"])
        self.assertEqual(unit_economics("5", "6", "0")["break_even_units"], 0)
        for amount in ("NaN", "-1", "1e9", "1.001"):
            with self.assertRaises(ValueError):
                unit_economics(amount, "1", "1")

    def test_break_even_command_works_without_model(self):
        with tempfile.TemporaryDirectory() as root:
            assistant = make_assistant(root, llm_enabled=False)
            try:
                result = assistant.process_text("break-even price 10 variable 6.25 fixed 100")
                self.assertTrue(result.success, result.text)
                self.assertIn("27 unit", result.text)
                self.assertIn("not a profit forecast", result.text.lower())
            finally:
                assistant.close()

    def test_vue_language_and_offline_component(self):
        self.assertEqual(resolve_language("vue.js").extension, ".vue")
        self.assertEqual(resolve_language("", "Widget.vue").canonical, "vue")
        self.assertEqual(classify_task_model_role("Build a kotlin component"), "coder")
        with tempfile.TemporaryDirectory() as root:
            coder = PolyglotCoder(FileManager(SecurityConfig(allowed_roots=[Path(root)])))
            result = coder.generate_code(task="Example", language="vue", llm_enabled=False)
            self.assertIn("<template>", result["code"])
            self.assertIn("<script setup>", result["code"])
            self.assertEqual(result["generator"], "offline_polyglot_template")

    def test_business_prompt_and_calculator_schema(self):
        manager = LLMManager(OllamaConfig())
        with patch.object(manager, "chat", return_value='{"type":"chat","content":"Start small."}') as chat:
            manager.complete("Teach me how to make money", [], [], {})
        prompt = chat.call_args.args[1]
        self.assertIn("do not promise income", prompt)
        self.assertIn("customer validation", prompt)
        schemas = {"business_break_even": {"required": ["price", "variable_cost", "fixed_cost"]}}
        self.assertIn("business_break_even", manager._schemas_for_query("calculate break-even", schemas))

    def test_calculator_command_does_not_guess_missing_inputs(self):
        parser = IntentParser(ActionValidator())
        self.assertIsNone(parser.parse("break-even price 10 variable 5"))


if __name__ == "__main__":
    unittest.main()
