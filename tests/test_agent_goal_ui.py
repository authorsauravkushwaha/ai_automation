"""Desktop goal controls: explicit owner intent, no implicit approval or replay."""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hinata.core.errors import TaskBudget
from tests.helpers import make_assistant

GUI_IMPORT_ERROR = ""
try:
    if importlib.util.find_spec("PySide6") is None:
        raise ImportError("PySide6 optional dependency is not installed")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from hinata.interface.goals import GoalDialog
except ImportError as exc:
    QApplication = None
    GoalDialog = None
    GUI_IMPORT_ERROR = str(exc)


@unittest.skipIf(QApplication is None, GUI_IMPORT_ERROR)
class AgentGoalUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.row = {"run_id": "test-goal", "state": "PLANNING", "task_id": "task-1",
                    "user_goal": "Inspect my project", "summary": "Checking", "worker_alive": True,
                    "pending_gate": {}}
        self.orchestrator = SimpleNamespace(
            llm_enabled=True, default_budget=TaskBudget(),
            autonomous_goal_runs=Mock(side_effect=lambda: [self.row]),
            autonomous_goal_status=Mock(side_effect=lambda _: self.row),
            resume_autonomous_goal=Mock(), cancel_autonomous_goal=Mock(),
        )
        self.assistant = SimpleNamespace(
            orchestrator=self.orchestrator, tasks=SimpleNamespace(get=Mock(return_value={"steps": []})),
            start_autonomous_goal=Mock(side_effect=lambda *a, **k: self.row), emergency_stop=Mock(),
        )
        self.dialog = GoalDialog(self.assistant, draft="Inspect my project")
        self.addCleanup(self.dialog.deleteLater)
        self.addCleanup(self.dialog.close)

    def awaiting(self, kind="plan_approval"):
        self.row.update(state="AWAITING_APPROVAL", worker_alive=False, pending_gate={"kind": kind})
        self.dialog.poll()

    def test_open_and_refresh_do_not_start_or_replay(self):
        self.dialog.refresh_runs()
        self.dialog.poll()
        self.assistant.start_autonomous_goal.assert_not_called()
        self.orchestrator.resume_autonomous_goal.assert_not_called()
        self.assertEqual(self.dialog.objective.toPlainText(), "Inspect my project")
        self.assertEqual(self.dialog.policy.currentData(), "APPROVED_PLAN")
        self.assertTrue(self.dialog.details.isReadOnly())

    def test_start_uses_bounded_durable_runtime_not_chat(self):
        self.dialog.start_goal()
        self.assistant.start_autonomous_goal.assert_called_once_with(
            "Inspect my project", autonomy_mode="APPROVED_PLAN", max_cycles=3,
            budget=self.orchestrator.default_budget.to_dict(),
        )
        self.assertEqual(self.dialog.run_id, "test-goal")
        self.assertEqual(self.dialog.objective.toPlainText(), "")

    def test_disabled_model_cannot_start(self):
        self.orchestrator.llm_enabled = False
        with patch("hinata.interface.goals.QMessageBox.warning"):
            self.dialog.start_goal()
        self.assistant.start_autonomous_goal.assert_not_called()

    def test_empty_or_overlong_objective_cannot_start(self):
        for text in (" ", "x" * 4001):
            self.dialog.objective.setPlainText(text)
            with patch("hinata.interface.goals.QMessageBox.warning"):
                self.dialog.start_goal()
        self.assistant.start_autonomous_goal.assert_not_called()

    def test_poll_only_reads_state_and_never_approves(self):
        self.awaiting()
        self.assertTrue(self.dialog.approve_button.isEnabled())
        self.assertFalse(self.dialog.cancel_button.isEnabled())
        self.orchestrator.resume_autonomous_goal.assert_not_called()
        self.assertIn("AWAITING_APPROVAL", self.dialog.details.toPlainText())

    def test_declining_review_does_not_resume(self):
        self.awaiting()
        with patch.object(self.dialog, "_confirm_plan", return_value=False):
            self.dialog.approve_plan()
        self.orchestrator.resume_autonomous_goal.assert_not_called()

    def test_approval_requires_explicit_owner_confirmation(self):
        self.awaiting()
        with patch.object(self.dialog, "_confirm_plan", return_value=True) as review:
            self.dialog.approve_plan()
        review.assert_called_once()
        self.orchestrator.resume_autonomous_goal.assert_called_once_with("test-goal", approved=True)

    def test_pin_gate_is_never_turned_into_plan_approval(self):
        self.awaiting("action_confirmation")
        self.assertFalse(self.dialog.approve_button.isEnabled())
        with patch("hinata.interface.goals.QMessageBox.warning"), patch.object(self.dialog, "_confirm_plan") as review:
            self.dialog.approve_plan()
        review.assert_not_called()
        self.orchestrator.resume_autonomous_goal.assert_not_called()

    def test_deny_is_not_approval(self):
        self.awaiting()
        self.dialog.deny_plan()
        self.orchestrator.resume_autonomous_goal.assert_called_once_with("test-goal", approved=False)

    def test_cancel_targets_only_selected_run(self):
        self.dialog.cancel_goal()
        self.orchestrator.cancel_autonomous_goal.assert_called_once_with("test-goal")
        self.assistant.emergency_stop.assert_not_called()

    def test_close_stops_polling_without_replaying_or_cancelling(self):
        self.dialog.show()
        QApplication.processEvents()
        self.assertTrue(self.dialog.timer.isActive())
        self.dialog.close()
        self.assertFalse(self.dialog.timer.isActive())
        self.assistant.start_autonomous_goal.assert_not_called()
        self.orchestrator.cancel_autonomous_goal.assert_not_called()

    def test_emergency_stop_is_not_reported_as_verified_success(self):
        self.dialog.emergency_stop()
        self.assistant.emergency_stop.assert_called_once()
        self.assertIn("already in progress may finish", self.dialog.state_label.text())


@unittest.skipIf(QApplication is None, GUI_IMPORT_ERROR)
class AgentGoalDesktopIntegrationTests(unittest.TestCase):
    """Real persistence, authorization and filesystem; only the model draft is scripted."""

    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_desktop_goal_executes_only_after_owner_approval_then_verifies(self):
        with tempfile.TemporaryDirectory() as directory:
            assistant = make_assistant(directory)
            dialog = None
            try:
                assistant.set_runtime_llm_enabled(True)
                objective = "create folder Documents/desktop-goal"
                draft = json.dumps({"type": "plan", "objective": objective, "steps": [
                    {"tool": "create_folder", "arguments": {"path": "Documents/desktop-goal"}}
                ]})
                with patch.object(assistant.orchestrator, "_model_reply", return_value=draft):
                    dialog = GoalDialog(assistant, draft=objective)
                    dialog.start_goal()
                    run_id = dialog.run_id
                    self.assertTrue(run_id)

                    def wait_for(state):
                        deadline = time.monotonic() + 8
                        while time.monotonic() < deadline:
                            QApplication.processEvents()
                            row = assistant.orchestrator.autonomous_goal_status(run_id)
                            if row and row["state"] == state and not row["worker_alive"]:
                                return row
                            time.sleep(0.01)
                        self.fail(f"Goal never reached {state}: {row}")

                    wait_for("AWAITING_APPROVAL")
                    destination = Path(directory) / "Documents" / "desktop-goal"
                    self.assertFalse(destination.exists())
                    dialog.poll()
                    self.assertTrue(dialog.approve_button.isEnabled())
                    with patch.object(dialog, "_confirm_plan", return_value=True):
                        dialog.approve_button.click()
                    wait_for("SUCCEEDED")
                    self.assertTrue(destination.is_dir())
                    dialog.poll()
                    self.assertIn("SUCCEEDED", dialog.details.toPlainText())
            finally:
                if dialog is not None:
                    dialog.close()
                    dialog.deleteLater()
                assistant.close()
