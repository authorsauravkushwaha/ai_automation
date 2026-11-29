"""Explicit agent-goal entry point preserves planning and authorization."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import make_assistant


class AgentGoalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.assistant = make_assistant(self.tmp.name, llm_enabled=True)
        self.assistant.orchestrator.thinking_enabled = False

    def tearDown(self):
        self.assistant.close()
        self.tmp.cleanup()

    def test_short_chat_skips_unused_context_but_keeps_safe_draft_checks(self):
        self.assistant.set_thinking_mode("quick")
        self.assistant.orchestrator.thinking_enabled = True
        with patch.object(self.assistant.orchestrator, "_thinking_context", side_effect=AssertionError("unneeded retrieval")):
            result = self.assistant.orchestrator._deliberate_answer(
                "Hello", "I have already opened notepad for you.", source="text", token=None, budget=None,
            )
        self.assertFalse(result.trace.engaged)
        self.assertIn("cannot verify", result.text)

    def test_single_write_tool_requires_individual_approval(self):
        self.assistant.llm.complete = lambda *a, **k: json.dumps({
            "type": "tool", "tool": "build_project", "arguments": {
                "project_dir": "Documents/site", "specification": "a website", "template": "web_dashboard"}})
        response = self.assistant.process_text("agent: build a website in Documents/site", autonomy_mode="LOW_RISK_AUTONOMY")
        self.assertTrue(response.needs_confirmation, response.text)
        self.assertEqual(response.action.tool, "build_project")
        self.assertFalse((Path(self.tmp.name) / "Documents/site").exists())

    def test_safe_plan_executes_with_low_risk_mode(self):
        self.assistant.llm.complete = lambda *a, **k: json.dumps({
            "type": "plan", "objective": "inspect system", "steps": [{"tool": "system_info", "arguments": {}}]})
        response = self.assistant.process_text("agent: inspect system info", autonomy_mode="LOW_RISK_AUTONOMY")
        self.assertIn(response.status, {"completed", "verification_required"}, response.text)
        self.assertTrue(response.data.get("task_id"))

    def test_suggest_only_does_not_execute_safe_plan(self):
        self.assistant.llm.complete = lambda *a, **k: '{"type":"tool","tool":"system_info","arguments":{}}'
        response = self.assistant.process_text("agent: inspect system info", autonomy_mode="SUGGEST_ONLY")
        self.assertIn("not executed", response.text)
        self.assertTrue(response.data.get("task_id"))

    def test_chat_never_claims_goal_executed(self):
        self.assistant.llm.complete = lambda *a, **k: '{"type":"chat","content":"Done!"}'
        response = self.assistant.process_text("agent: build a website", autonomy_mode="LOW_RISK_AUTONOMY")
        self.assertEqual(response.status, "clarification")
        self.assertIn("no actions were run", response.text)
        self.assertNotIn("Done!", response.text)

    def test_invalid_plan_and_disabled_model_do_not_execute(self):
        self.assistant.llm.complete = lambda *a, **k: '{"type":"tool","tool":"imaginary_tool","arguments":{}}'
        response = self.assistant.process_text("agent: do something")
        self.assertFalse(response.success)
        self.assistant.orchestrator.llm_enabled = False
        response = self.assistant.process_text("agent: system info")
        self.assertEqual(response.status, "model_unavailable")
        self.assertFalse(response.success)


if __name__ == "__main__":
    unittest.main()
