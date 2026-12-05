"""Complex-task efficiency without dropping evidence, permissions or quotas."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hinata.automation.research_synthesizer import ResearchSynthesizer
from hinata.core.errors import BudgetTracker, TaskBudget
from hinata.core.planner import PlanNode
from hinata.core.runtime_limits import CURRENT_BUDGET
from hinata.core.types import ActionRequest, ActionResult, AssistantResponse
from tests.helpers import make_assistant


class ResearchEfficiencyTests(unittest.TestCase):
    def setUp(self):
        self.seen_budgets = []
        self.guard = threading.Lock()

        def search(query, **kwargs):
            with self.guard:
                self.seen_budgets.append(CURRENT_BUDGET.get())
            return {"results": [
                {"title": query, "url": f"https://example.com/{query}/{i}", "snippet": f"Evidence {i}"}
                for i in range(2)
            ]}

        self.web = SimpleNamespace(search=Mock(side_effect=search))
        self.llm = SimpleNamespace(config=SimpleNamespace(enabled=True, keep_alive="5m"),
                                   chat=Mock(return_value="Comparison based on [A1] and [B1]."))
        self.research = ResearchSynthesizer(self.web, self.llm)

    def test_comparison_uses_one_synthesis_and_retains_all_collected_sources(self):
        result = self.research.compare_topics("Alpha", "Beta")
        self.llm.chat.assert_called_once()
        self.assertEqual(self.web.search.call_count, 8)
        self.assertEqual(result["topic_a"]["results_count"], 8)
        self.assertEqual(result["topic_b"]["results_count"], 8)
        self.assertEqual(result["topic_a"]["synthesis_mode"], "extractive")
        prompt = self.llm.chat.call_args.args[0][0]["content"]
        for side, prefix in (("topic_a", "A"), ("topic_b", "B")):
            for i, source in enumerate(result[side]["raw_results"], 1):
                self.assertIn(source["url"], prompt)
                self.assertIn(f"[{prefix}{i}]", prompt)
        self.assertEqual(self.llm.chat.call_args.kwargs["num_predict"], 1200)

    def test_standalone_deep_research_still_synthesizes(self):
        result = self.research.deep_research("Alpha")
        self.llm.chat.assert_called_once()
        self.assertEqual(result["synthesis_mode"], "model")

    def test_no_sources_does_not_waste_a_model_call(self):
        self.web.search.side_effect = lambda *args, **kwargs: {"results": []}
        result = self.research.compare_topics("Alpha", "Beta")
        self.llm.chat.assert_not_called()
        self.assertIn("fallback", result["comparison"])

    def test_failed_synthesis_keeps_source_evidence(self):
        self.llm.chat.side_effect = RuntimeError("synthesis unavailable")
        result = self.research.compare_topics("Alpha", "Beta")
        self.llm.chat.assert_called_once()
        self.assertIn("comparison_error", result)
        self.assertEqual(len(result["topic_a"]["raw_results"]), 8)
        self.assertEqual(len(result["topic_b"]["raw_results"]), 8)

    def test_nested_retrieval_workers_inherit_request_budget(self):
        tracker = BudgetTracker(TaskBudget())
        context = CURRENT_BUDGET.set(tracker)
        try:
            self.research.compare_topics("Alpha", "Beta")
        finally:
            CURRENT_BUDGET.reset(context)
        self.assertEqual(len(self.seen_budgets), 8)
        self.assertTrue(all(budget is tracker for budget in self.seen_budgets))


class ReadonlySchedulingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.assistant = make_assistant(directory.name)
        self.addCleanup(self.assistant.close)
        self.orch = self.assistant.orchestrator

    def node(self, step, agent="system_monitor", tool="system_info", effect="read_only"):
        return PlanNode(step_id=step, agent_id=agent, action=ActionRequest(tool, {}), side_effect=effect)

    def execute(self, nodes):
        return self.orch._execute_readonly_wave(
            nodes, ordinals={n.step_id: i for i, n in enumerate(nodes, 1)}, task_id="",
            source="text", speaker_match=None, speaker_required=False, pin=None, run_id="test",
        )

    def test_same_monitor_can_overlap_reads_and_results_remain_in_plan_order(self):
        barrier = threading.Barrier(2, timeout=3)

        def read(node, **kwargs):
            barrier.wait()
            return AssistantResponse(node.step_id, True, "completed")

        nodes = [self.node("first"), self.node("second", tool="hardware_profile")]
        with patch.object(self.orch, "_execute_node", side_effect=read):
            result = self.execute(nodes)
        self.assertEqual([response.text for _, response in result], ["first", "second"])

    def test_repeated_single_slot_agent_does_not_serialize_unrelated_agent(self):
        barrier = threading.Barrier(2, timeout=3)
        guard = threading.Lock()
        active_research = 0
        peak_research = 0

        def read(node, **kwargs):
            nonlocal active_research, peak_research
            if node.agent_id == "execution":
                with guard:
                    active_research += 1
                    peak_research = max(peak_research, active_research)
            if node.step_id in {"first", "other"}:
                barrier.wait()
            if node.agent_id == "execution":
                with guard:
                    active_research -= 1
            return AssistantResponse(node.step_id, True, "completed")

        nodes = [self.node("first", "execution"), self.node("second", "execution"), self.node("other")]
        with patch.object(self.orch, "_execute_node", side_effect=read):
            self.execute(nodes)
        self.assertEqual(peak_research, 1)

    def test_worker_cap_and_shared_resource_locks_are_respected(self):
        for shared_resource in (False, True):
            active = 0
            peak = 0
            lock = threading.Lock()
            self.orch.agent_registry.max_parallel_readonly = 2 if shared_resource else 1

            def read(node, lock=lock, **kwargs):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.01)
                with lock:
                    active -= 1
                return AssistantResponse("ok", True, "completed")

            resource = "same-workspace" if shared_resource else ""
            with patch.object(self.orch, "_execute_node", side_effect=read), patch.object(
                self.orch, "_agent_resource_key", return_value=resource,
            ):
                self.execute([self.node("first"), self.node("second")])
            self.assertEqual(peak, 1)

    def test_model_and_tool_budget_context_reaches_workers(self):
        tracker = BudgetTracker(TaskBudget())
        seen = []

        def read(node, **kwargs):
            seen.append(CURRENT_BUDGET.get())
            return AssistantResponse("ok", True, "completed")

        context = CURRENT_BUDGET.set(tracker)
        try:
            with patch.object(self.orch, "_execute_node", side_effect=read):
                self.execute([self.node("first"), self.node("second")])
        finally:
            CURRENT_BUDGET.reset(context)
        self.assertEqual(seen, [tracker, tracker])

    def test_mutating_or_unknown_effect_nodes_cannot_enter_scheduler(self):
        for effect in ("local_write", "ui_focus", "destructive", "unknown"):
            with self.subTest(effect=effect), self.assertRaises(ValueError):
                self.execute([self.node("first", effect=effect)])

    def test_parallel_reads_still_use_central_executor_and_write_waits_for_dependencies(self):
        barrier = threading.Barrier(2, timeout=3)
        finished = []
        original = self.orch._run_tool

        def tool(action):
            if action.tool in {"system_info", "hardware_profile"}:
                barrier.wait()
                finished.append(action.tool)
                return ActionResult(action.tool, True, "Read complete", {})
            self.assertEqual(len(finished), 2)
            return original(action)

        plan = self.assistant.planner.validate({
            "type": "plan", "objective": "Inspect then create a folder", "steps": [
                {"step_id": "read1", "tool": "system_info", "arguments": {}},
                {"step_id": "read2", "tool": "hardware_profile", "arguments": {}},
                {"step_id": "write", "tool": "create_folder", "arguments": {"path": "Documents/after"},
                 "depends_on": ["read1", "read2"]},
            ],
        })
        with patch.object(self.orch, "_run_tool", side_effect=tool):
            result = self.orch.execute_plan(list(plan.steps), plan_override=plan, confirmed_plan=True)
        self.assertTrue(all(step["success"] for step in result.data["steps"]), result.text)
        self.assertTrue(self.assistant.files.resolve("Documents/after").is_dir())
