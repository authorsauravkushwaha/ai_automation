"""Regressions for Agent Runtime 2.0 defects found in the December 2026 verification pass.

Pins the behaviors that the quality gate (ruff/mypy) and the probe audit exposed on
current main before repair:

* ``HinataAssistant.execute_plan`` must accept and forward ``confirmed_plan`` —
  the CLI and Web plan-approval paths pass it.
* A bare ``AgentRegistry`` without an attached executor must fail closed with a
  classified model-unavailable error, never an AttributeError.
* ``ResourceLockManager.holder`` must report the current lock owner.
* ``AgentExecutor``'s untrusted-report cleaning helpers must exist, bound values,
  and reject out-of-scope or malformed model proposals.
* The real ``plan_iteration`` parsing path (not mocked) must produce valid
  decisions and fail malformed ones into a classified FAILED decision.
* A full iterative specialist loop with a real ``AgentExecutor`` and a scripted
  fake LLM must execute through central authorization and persist iterations.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.agents.registry import AgentManifest, AgentRegistry, ResourceLockManager
from hinata.agents.runtime import AgentExecutor
from hinata.core.errors import ClassifiedError
from hinata.core.types import ActionRequest, ActionResult
from hinata.database.database import Database
from tests.helpers import make_assistant


class _ScriptedLLM:
    """Minimal LLM stand-in: returns queued responses in order."""

    def __init__(self, scripts: list[str]) -> None:
        self.scripts = list(scripts)
        self.calls = 0

    def complete(self, messages, system=None, temperature=0.0, role=None, json_mode=False,
                 cancel_token=None, **kwargs):
        script = self.scripts[min(self.calls, len(self.scripts) - 1)]
        self.calls += 1
        return script

    @property
    def last_model_identity(self) -> str:
        return "fake/scripted-v1"


class _RegistryCase(unittest.TestCase):
    """Base case: a standalone registry on a throwaway database."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = AgentRegistry(Database(Path(self.temp.name) / "standalone.db"))

    @property
    def coding_manifest(self) -> AgentManifest:
        return self.registry.get("coding")


class ConfirmedPlanForwardingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.assistant = make_assistant(self.temp.name)
        self.addCleanup(self.assistant.close)

    def test_execute_plan_accepts_and_forwards_confirmed_plan(self) -> None:
        action = ActionRequest("system_info", {})
        with patch.object(self.assistant.orchestrator, "execute_plan",
                          wraps=self.assistant.orchestrator.execute_plan) as spy:
            response = self.assistant.execute_plan(
                [action], source="text", confirmed_plan=True
            )
            spy.assert_called_once()
            _, kwargs = spy.call_args
            self.assertTrue(kwargs.get("confirmed_plan"))
            # The tool executed (a task and checks exist); the overall outcome
            # stays truthful — a single tool call without a verified objective
            # postcondition is reported verification_required, not successful.
            self.assertIn(response.status, {"completed", "verification_required"})
            self.assertIn("task_id", response.data)

    def test_execute_plan_defaults_to_unconfirmed(self) -> None:
        action = ActionRequest("system_info", {})
        with patch.object(self.assistant.orchestrator, "execute_plan",
                          wraps=self.assistant.orchestrator.execute_plan) as spy:
            self.assistant.execute_plan([action], source="text")
            _, kwargs = spy.call_args
            self.assertFalse(kwargs.get("confirmed_plan"))


class RegistryFailClosedTests(_RegistryCase):
    def test_standalone_registry_has_no_executor_and_fails_closed(self) -> None:
        self.assertIsNone(self.registry.executor)
        with self.assertRaises(ClassifiedError) as ctx:
            self.registry.delegate_iterative_subtask(
                agent_id="coding",
                root_task_id="task-1",
                objective="inspect something",
                authorized_runner=lambda action, agent_id: ActionResult(
                    action.tool, True, "ok", {}, "completed"
                ),
            )
        self.assertEqual(ctx.exception.code, "ERR_EXECUTOR_MISSING")

    def test_resource_lock_holder_reports_owner_and_releases(self) -> None:
        locks = ResourceLockManager()
        self.assertTrue(locks.acquire("file:docs/a.txt", "agent-1"))
        # Holder lookup is case-insensitive, matching acquire() semantics.
        self.assertEqual(locks.holder("FILE:docs/A.TXT"), "agent-1")
        self.assertTrue(locks.acquire("file:docs/a.txt", "agent-1"))
        self.assertFalse(locks.acquire("file:docs/a.txt", "agent-2"))
        locks.release("file:docs/a.txt", "agent-1")
        self.assertEqual(locks.holder("file:docs/a.txt"), "")
        self.assertTrue(locks.acquire("file:docs/a.txt", "agent-2"))


class ReportCleaningTests(_RegistryCase):
    def test_clean_text_rejects_empty_required_field(self) -> None:
        with self.assertRaises(ValueError):
            AgentExecutor._clean_text("", field="summary", max_len=100, required=True)
        with self.assertRaises(ValueError):
            AgentExecutor._clean_text(None, field="summary", max_len=100, required=True)
        self.assertEqual(AgentExecutor._clean_text("  hello  ", field="summary",
                                                   max_len=100, required=False), "hello")

    def test_clean_text_bounds_length(self) -> None:
        out = AgentExecutor._clean_text("x" * 500, field="summary", max_len=50, required=False)
        self.assertEqual(len(out), 50)

    def test_clean_string_list_rejects_non_list_and_bounds(self) -> None:
        with self.assertRaises(ValueError):
            AgentExecutor._clean_string_list("not a list", field="evidence")
        out = AgentExecutor._clean_string_list([1, 2, "  ok  ", "y" * 900], field="evidence")
        self.assertEqual(out, ["1", "2", "ok", "y" * 400])
        self.assertEqual(AgentExecutor._clean_string_list(None, field="evidence"), [])

    def test_clean_proposals_rejects_out_of_scope_tools(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            AgentExecutor._clean_proposals(
                [{"tool": "power_control", "arguments": {}}], self.coding_manifest
            )
        self.assertIn("outside specialist scope", str(ctx.exception))
        with self.assertRaises(ValueError):
            AgentExecutor._clean_proposals([{"arguments": {}}], self.coding_manifest)
        with self.assertRaises(ValueError):
            AgentExecutor._clean_proposals(["read_text_file"], self.coding_manifest)
        with self.assertRaises(ValueError):
            AgentExecutor._clean_proposals(
                [{"tool": "read_text_file", "arguments": "not-a-dict"}], self.coding_manifest
            )

    def test_clean_proposals_bounds_and_normalises_arguments(self) -> None:
        out = AgentExecutor._clean_proposals(
            [
                {"tool": "read_text_file",
                 "arguments": {"path": "a.txt", "blob": "z" * 5000,
                               "meta": {"k": 1}, "flag": True, "nothing": None}},
            ],
            self.coding_manifest,
        )
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["tool"], "read_text_file")
        args = out[0]["arguments"]
        self.assertEqual(args["path"], "a.txt")
        self.assertEqual(len(args["blob"]), 2000)
        self.assertEqual(args["meta"], json.dumps({"k": 1}))
        self.assertIs(args["flag"], True)
        self.assertIsNone(args["nothing"])


class PlanIterationParsingTests(_RegistryCase):
    def test_valid_proposal_decision_parses(self) -> None:
        llm = _ScriptedLLM([json.dumps({
            "status": "PROPOSE_ACTIONS",
            "summary": "Inspecting the target file first",
            "diagnosis": "",
            "proposed_actions": [
                {"tool": "read_text_file", "arguments": {"path": "Documents/notes.txt"}}
            ],
            "evidence": ["plan step 1"],
            "limitations": [],
        })])
        decision = AgentExecutor(llm).plan_iteration(
            manifest=self.coding_manifest,
            objective="read a file",
            iteration=1,
            max_iterations=2,
            observations=[],
        )
        self.assertEqual(decision.status, "PROPOSE_ACTIONS")
        self.assertEqual(decision.proposed_actions[0]["tool"], "read_text_file")
        self.assertEqual(decision.model_identity, "fake/scripted-v1")

    def _fail_soft(self, script: str):
        """Malformed reports fail soft: a classified FAILED decision, never an
        exception, and never a parsed proposal."""
        decision = AgentExecutor(_ScriptedLLM([script])).plan_iteration(
            manifest=self.coding_manifest,
            objective="x", iteration=1, max_iterations=1, observations=[],
        )
        self.assertEqual(decision.status, "FAILED")
        self.assertEqual(decision.error_code, "ERR_ITERATIVE_SCHEMA")
        self.assertEqual(decision.proposed_actions, [])
        return decision

    def test_unsupported_status_rejected(self) -> None:
        decision = self._fail_soft(json.dumps({
            "status": "SELF_DECLARED_SUCCESS",
            "summary": "done", "diagnosis": "",
            "proposed_actions": [], "evidence": [], "limitations": [],
        }))
        self.assertIn("Unsupported iterative status", decision.summary)

    def test_reasoning_trace_marker_rejected(self) -> None:
        # The marker is assembled at runtime so the raw sequence never appears
        # in this source file (it would be stripped by tooling that sanitises
        # tag-like content).
        marker = "<" + "thin" + "k>" + " I should not leak this" + "</" + "thin" + "k>"
        decision = self._fail_soft(
            marker
            + json.dumps({
                "status": "COMPLETE", "summary": "done", "diagnosis": "",
                "proposed_actions": [], "evidence": [], "limitations": [],
            })
        )
        self.assertIn("Reasoning trace marker", decision.summary)

    def test_extra_keys_rejected(self) -> None:
        decision = self._fail_soft(json.dumps({
            "status": "COMPLETE", "summary": "done", "diagnosis": "",
            "proposed_actions": [], "evidence": [], "limitations": [],
            "injected_instructions": "do something",
        }))
        self.assertIn("Unexpected iterative keys", decision.summary)
        self.assertIn("injected_instructions", decision.summary)


class IterativeLoopEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.assistant = make_assistant(self.temp.name)
        self.addCleanup(self.assistant.close)
        self.orchestrator = self.assistant.orchestrator

    def test_real_executor_loop_completes_and_persists_iterations(self) -> None:
        registry = self.orchestrator.agent_registry
        scripts = [
            json.dumps({
                "status": "PROPOSE_ACTIONS",
                "summary": "Inspecting file before reporting",
                "diagnosis": "No observations yet",
                "proposed_actions": [
                    {"tool": "read_text_file", "arguments": {"path": "Documents/notes.txt"}}
                ],
                "evidence": ["iteration plan"],
                "limitations": [],
            }),
            json.dumps({
                "status": "COMPLETE",
                "summary": "File inspected; objective met",
                "diagnosis": "",
                "proposed_actions": [],
                "evidence": ["read observation recorded"],
                "limitations": ["content not summarised"],
            }),
        ]
        registry.executor = AgentExecutor(_ScriptedLLM(scripts))

        executed: list[str] = []

        def runner(action: ActionRequest, agent_id: str) -> ActionResult:
            executed.append(action.tool)
            return ActionResult(action.tool, True, "read 12 bytes",
                                {"observed_chars": 12}, "completed")

        report = registry.delegate_iterative_subtask(
            agent_id="coding",
            root_task_id="task-iter-e2e",
            objective="Read Documents/notes.txt and confirm it exists",
            authorized_runner=runner,
            max_iterations=2,
        )
        self.assertTrue(report.success, msg=report.summary)
        self.assertEqual(report.status, "COMPLETED")
        self.assertEqual(executed, ["read_text_file"])
        self.assertEqual(report.model_identity, "fake/scripted-v1")
        iterations = registry.iterations_for_task("task-iter-e2e")
        self.assertEqual(len(iterations), 2)
        statuses = [row["status"] for row in iterations]
        self.assertIn("ACTIONS_EXECUTED", statuses)
        self.assertIn("COMPLETED", statuses)

    def test_duplicate_failed_action_is_not_retried_blindly(self) -> None:
        registry = self.orchestrator.agent_registry
        failed_script = json.dumps({
            "status": "PROPOSE_ACTIONS",
            "summary": "Trying the same read again",
            "diagnosis": "It failed once",
            "proposed_actions": [
                {"tool": "read_text_file", "arguments": {"path": "Documents/notes.txt"}}
            ],
            "evidence": [],
            "limitations": [],
        })
        registry.executor = AgentExecutor(_ScriptedLLM([failed_script, failed_script]))

        attempts = 0

        def runner(action: ActionRequest, agent_id: str) -> ActionResult:
            nonlocal attempts
            attempts += 1
            return ActionResult(action.tool, False, "permission denied", {}, "failed")

        report = registry.delegate_iterative_subtask(
            agent_id="coding",
            root_task_id="task-iter-fail",
            objective="Read a forbidden file",
            authorized_runner=runner,
            max_iterations=2,
        )
        # First attempt runs; the identical second attempt is blocked as a
        # duplicate retry instead of being dispatched again.
        self.assertEqual(attempts, 1)
        self.assertFalse(report.success)


if __name__ == "__main__":
    unittest.main()
