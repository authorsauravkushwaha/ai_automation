"""Owner-started desktop goals using the existing durable agent runtime.

Inference runs on the runtime's cancellable workers, not the Qt event thread.
Opening this dialog, refreshing it, or closing it never starts/replays a goal.
"""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from hinata.core.assistant import HinataAssistant
from hinata.security.redaction import redact_value

ACTIVE_STATES = {"QUEUED", "PLANNING", "EXECUTING", "VERIFYING", "REPLANNING"}


class GoalDialog(QDialog):
    """Start, inspect, approve or stop explicit bounded agent goals."""

    def __init__(self, assistant: HinataAssistant, parent: QWidget | None = None, *, draft: str = "") -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.setWindowTitle("HINATA — Run an agent goal")
        self.resize(760, 650)
        layout = QVBoxLayout(self)
        explanation = QLabel(
            "Give HINATA an outcome: she plans, uses permitted tools, checks results, and repairs "
            "within a bounded budget. Approval and PIN gates remain active. Closing this window "
            "does not cancel background work; use Cancel selected or Emergency stop."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.objective = QPlainTextEdit()
        self.objective.setPlaceholderText("Example: create folder Documents/project-notes and check that it exists")
        self.objective.setPlainText(draft)
        self.objective.setMaximumHeight(100)
        layout.addWidget(self.objective)
        options = QHBoxLayout()
        self.policy = QComboBox()
        for label, mode in (
            ("Approve plans first", "APPROVED_PLAN"),
            ("Automatic low-risk steps only", "LOW_RISK_AUTONOMY"),
            ("Automatic low-risk offline steps only", "OFFLINE_AUTONOMY"),
        ):
            self.policy.addItem(label, mode)
        options.addWidget(self.policy, 1)
        options.addWidget(QLabel("Maximum repair cycles:"))
        self.cycles = QSpinBox()
        self.cycles.setRange(1, 5)
        self.cycles.setValue(3)
        options.addWidget(self.cycles)
        self.start_button = QPushButton("Start goal")
        self.start_button.clicked.connect(self.start_goal)
        options.addWidget(self.start_button)
        layout.addLayout(options)
        selection = QHBoxLayout()
        self.runs = QComboBox()
        self.runs.currentIndexChanged.connect(self.poll)
        selection.addWidget(self.runs, 1)
        refresh = QPushButton("Refresh runs")
        refresh.clicked.connect(self.refresh_runs)
        selection.addWidget(refresh)
        layout.addLayout(selection)
        self.state_label = QLabel("No goal selected. Ordinary chat remains single-pass.")
        self.state_label.setWordWrap(True)
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.state_label)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        actions = QHBoxLayout()
        self.approve_button = QPushButton("Review and approve plan")
        self.approve_button.clicked.connect(self.approve_plan)
        self.deny_button = QPushButton("Deny plan")
        self.deny_button.clicked.connect(self.deny_plan)
        self.cancel_button = QPushButton("Cancel selected")
        self.cancel_button.clicked.connect(self.cancel_goal)
        stop = QPushButton("Emergency stop")
        stop.clicked.connect(self.emergency_stop)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for button in (self.approve_button, self.deny_button, self.cancel_button, stop, close):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.poll)
        self.refresh_runs()

    @property
    def run_id(self) -> str:
        return str(self.runs.currentData() or "")

    def refresh_runs(self, selected: str = "") -> None:
        # clicked(bool) supplies False rather than a run ID.
        selected = selected if isinstance(selected, str) and selected else self.run_id
        rows = self.assistant.orchestrator.autonomous_goal_runs()
        self.runs.blockSignals(True)
        try:
            self.runs.clear()
            for row in rows:
                self.runs.addItem(f"{row['state']} — {str(row['user_goal'])[:70]}", row["run_id"])
            index = self.runs.findData(selected)
            if index >= 0:
                self.runs.setCurrentIndex(index)
        finally:
            self.runs.blockSignals(False)
        self.poll()

    def _snapshot(self) -> dict[str, Any] | None:
        row = self.assistant.orchestrator.autonomous_goal_status(self.run_id) if self.run_id else None
        if row is None:
            return None
        task = self.assistant.tasks.get(str(row.get("task_id") or "")) if row.get("task_id") else None
        return redact_value({"run": row, "task": task})

    def poll(self, *_args: Any) -> None:
        for button in (self.approve_button, self.deny_button, self.cancel_button):
            button.setEnabled(False)
        try:
            snapshot = self._snapshot()
            if snapshot is None:
                self.state_label.setText("No goal selected.")
                self.details.clear()
                return
            row = snapshot["run"]
            self.state_label.setText(f"{row['state']}: {row.get('summary') or 'Waiting for worker progress.'}")
            self.details.setPlainText(json.dumps(snapshot, indent=2, ensure_ascii=False))
            resumable = (row["state"] == "AWAITING_APPROVAL"
                         and row.get("pending_gate", {}).get("kind") == "plan_approval"
                         and bool(snapshot["task"]) and not row.get("worker_alive"))
            self.approve_button.setEnabled(resumable)
            self.deny_button.setEnabled(resumable)
            self.cancel_button.setEnabled(row["state"] in ACTIVE_STATES)
        except (ValueError, RuntimeError) as exc:
            self.state_label.setText(f"Status unavailable: {exc}")

    def start_goal(self) -> None:
        objective = self.objective.toPlainText().strip()
        if not 1 <= len(objective) <= 4000:
            QMessageBox.warning(self, "Goal", "Enter an explicit goal of 1–4000 characters.")
            return
        if not self.assistant.orchestrator.llm_enabled:
            QMessageBox.warning(self, "Goal", "Enable and connect your local model first. No goal was started.")
            return
        try:
            row = self.assistant.start_autonomous_goal(
                objective, autonomy_mode=str(self.policy.currentData()), max_cycles=self.cycles.value(),
                budget=self.assistant.orchestrator.default_budget.to_dict(),
            )
            self.objective.clear()
            self.refresh_runs(str(row["run_id"]))
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Cannot start goal", str(exc))

    def _confirm_plan(self, snapshot: dict[str, Any]) -> bool:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Approve this persisted plan?")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText("Review the exact plan in Show Details before approving. Normal tool and PIN checks still apply.")
        dialog.setDetailedText(json.dumps(snapshot, indent=2, ensure_ascii=False))
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def approve_plan(self) -> None:
        self._decide_plan(approved=True)

    def deny_plan(self) -> None:
        self._decide_plan(approved=False)

    def _decide_plan(self, *, approved: bool) -> None:
        try:
            run_id = self.run_id
            snapshot = self._snapshot()
            if not snapshot or snapshot["run"]["state"] != "AWAITING_APPROVAL":
                raise ValueError("Selected goal is not awaiting approval")
            if snapshot["run"].get("pending_gate", {}).get("kind") != "plan_approval":
                raise ValueError("This gate needs the normal action/PIN approval flow; it cannot be bypassed here")
            if approved and not self._confirm_plan(snapshot):
                return
            self.assistant.orchestrator.resume_autonomous_goal(run_id, approved=approved)
            self.poll()
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Goal approval", str(exc))

    def cancel_goal(self) -> None:
        try:
            self.assistant.orchestrator.cancel_autonomous_goal(self.run_id)
            self.poll()
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Goal cancellation", str(exc))

    def emergency_stop(self) -> None:
        self.assistant.emergency_stop()
        self.state_label.setText("Stop requested. An action already in progress may finish; inspect its evidence.")

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self.refresh_runs()
        self.timer.start()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API
        self.timer.stop()
        super().hideEvent(event)
