"""Goal execution must retain owner limits, including across approval pauses."""
from __future__ import annotations

import json
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import make_assistant


class AgentGoalLimitTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.assistant = make_assistant(directory.name)
        self.addCleanup(self.assistant.close)
        self.runtime = self.assistant.orchestrator.agent_runtime

    def test_goal_defaults_do_not_raise_configured_budget(self):
        self.assertEqual(self.runtime._goal_budget(None), self.assistant.orchestrator.default_budget)
        raised = self.runtime._goal_budget({"max_model_calls": 1000, "max_tokens": 999999})
        self.assertLessEqual(raised.max_model_calls, self.assistant.orchestrator.default_budget.max_model_calls)
        self.assertLessEqual(raised.max_tokens, self.assistant.orchestrator.default_budget.max_tokens)
        self.assertEqual(self.runtime._goal_budget({"max_tokens": 512}).max_tokens, 512)

    def test_invalid_budgets_are_rejected_before_queueing(self):
        for budget in ({"unknown": 1}, {"max_tokens": True}, {"max_tokens": "100"},
                       {"max_tokens": -1}, {"max_duration_seconds": float("nan")}):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                self.runtime.start_goal("inspect project", budget=budget)
        self.assertEqual(self.runtime.list_goal_runs(), [])

    def test_numeric_inference_quota_is_preserved_but_secret_fields_stay_redacted(self):
        run_id, _ = self.assistant.tracer.start_run(
            user_goal="inspect project", source="test", budget={"max_tokens": 512, "api_token": "private-value"},
        )
        row = self.assistant.database.fetch_one("SELECT budget_json FROM agent_runs WHERE run_id=?", (run_id,))
        budget = json.loads(row["budget_json"])
        self.assertEqual(budget["max_tokens"], 512)
        self.assertNotIn("private-value", row["budget_json"])

    def test_resume_keeps_persisted_caps_and_cycle_limit(self):
        plan = self.assistant.planner.validate(
            {"type": "plan", "objective": "create folder Documents/test-goal",
             "steps": [{"tool": "create_folder", "arguments": {"path": "Documents/test-goal"}}]},
            user_request="create folder Documents/test-goal", autonomy_mode="APPROVED_PLAN",
        )
        task_id = self.assistant.tasks.create(plan, "text", user_request=plan.objective)
        run_id, _ = self.assistant.tracer.start_run(
            user_goal=plan.objective, source="test", budget={"max_tokens": 512, "max_model_calls": 2},
            task_id=task_id, contract={"max_cycles": 1},
        )
        self.assistant.tracer.update_run(
            run_id, state="AWAITING_APPROVAL", final_evidence={"pending_gate": {"kind": "plan_approval"}},
        )
        with patch.object(self.runtime, "run_goal") as resume:
            self.runtime.resume_goal(run_id, approved=True)
            self.runtime.stop(timeout=2)
        resume.assert_called_once()
        self.assertEqual(resume.call_args.kwargs["budget"]["max_tokens"], 512)
        self.assertEqual(resume.call_args.kwargs["budget"]["max_model_calls"], 2)
        self.assertEqual(resume.call_args.kwargs["max_cycles"], 1)
