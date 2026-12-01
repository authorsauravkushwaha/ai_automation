"""Regressions for U026 (evidence-gated schedule renewal), U087 (owner
retention policy), and U094 (bounded desktop shutdown with explicit
force-exit), implemented in the December 2026 transformation pass.
"""

from __future__ import annotations

import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.core.retention import purge_expired_records
from hinata.database.database import Database
from hinata.tasks.scheduler import TaskScheduler

_GUI_IMPORT_ERROR = ""
try:
    if importlib.util.find_spec("PySide6") is None:
        raise ImportError("PySide6 optional dependency is not installed")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from hinata.interface.main_window import MainWindow
except ImportError as exc:
    QApplication = None
    QMessageBox = None
    MainWindow = None
    _GUI_IMPORT_ERROR = str(exc)


class _SchedulerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.scheduler = TaskScheduler(Database(Path(self.temp.name) / "scheduler.db"))

    def _add_job(self, *, run_at: float, expires: float, interval: int = 0):
        return self.scheduler.schedule(
            title="probe job",
            request_text="system info",
            run_at_epoch=run_at,
            interval_seconds=interval,
            expires_epoch=expires,
        )

    def test_renew_rearmed_expired_schedule_with_fresh_lifetime(self) -> None:
        now = time.time()
        sid = self._add_job(run_at=now - 3600, expires=now - 3000)
        # Let the tick mark it expired.
        self.scheduler.tick(lambda row: {"status": "completed", "success": True})
        row = self.scheduler.get(sid)
        self.assertEqual(row["last_status"], "expired")
        self.assertEqual(row["enabled"], 0)

        result = self.scheduler.renew(sid)
        self.assertEqual(result["previous_status"], "expired")
        self.assertEqual(result["status"], "renewed")
        self.assertEqual(result["run_count"], 0)
        renewed = self.scheduler.get(sid)
        self.assertEqual(renewed["enabled"], 1)
        self.assertEqual(renewed["last_status"], "renewed")
        self.assertGreaterEqual(renewed["next_run_epoch"], now - 5)
        self.assertGreater(renewed["expires_epoch"], renewed["next_run_epoch"])

    def test_renew_refuses_unknown_outcome_until_reconciled(self) -> None:
        now = time.time()
        sid = self._add_job(run_at=now - 60, expires=now + 3600)

        def runner(row):
            return {"status": "unknown_outcome"}

        self.scheduler.tick(runner)
        with self.assertRaises(ValueError) as ctx:
            self.scheduler.renew(sid)
        self.assertIn("unknown outcome", str(ctx.exception))

        # Owner reconciliation with evidence opens the renewal path.
        self.scheduler.reconcile_unknown_attempt(
            sid, outcome="not_applied", evidence="Inspected the target manually; nothing was applied."
        )
        result = self.scheduler.renew(sid)
        self.assertEqual(result["previous_status"], "reconciled_not_applied")
        self.assertEqual(self.scheduler.get(sid)["enabled"], 1)

    def test_renew_allows_parked_failed_job(self) -> None:
        now = time.time()
        sid = self._add_job(run_at=now - 60, expires=now + 3600)
        self.scheduler.tick(lambda row: {"status": "error: FakeError", "success": False})
        row = self.scheduler.get(sid)
        self.assertEqual(row["enabled"], 0)
        self.assertTrue(row["last_status"].startswith("error:"))

        result = self.scheduler.renew(sid)
        self.assertEqual(result["previous_status"], row["last_status"])
        self.assertEqual(self.scheduler.get(sid)["enabled"], 1)

    def test_renew_refuses_active_and_missing_schedules(self) -> None:
        now = time.time()
        sid = self._add_job(run_at=now + 3600, expires=now + 7200)
        with self.assertRaises(ValueError):
            self.scheduler.renew(sid)  # still active
        with self.assertRaises(ValueError):
            self.scheduler.renew("does-not-exist")

    def test_renew_validates_finite_window(self) -> None:
        now = time.time()
        sid = self._add_job(run_at=now - 60, expires=now - 30)
        self.scheduler.tick(lambda row: {"status": "completed", "success": True})
        with self.assertRaises(ValueError):
            self.scheduler.renew(sid, next_run_epoch=float("nan"))
        with self.assertRaises(ValueError):
            self.scheduler.renew(sid, next_run_epoch=now, expires_epoch=now - 1)


class RetentionPurgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "retention.db")
        self.database.ensure_migrated()

    def test_zero_retention_is_noop(self) -> None:
        self.database.execute("INSERT INTO agent_events (worker, tool, status) VALUES ('w', 't', 'ok')")
        self.assertEqual(sum(purge_expired_records(self.database, 0).values()), 0)
        self.assertEqual(
            self.database.fetch_one("SELECT COUNT(*) AS n FROM agent_events")["n"], 1
        )

    def test_purge_removes_old_operational_records_only(self) -> None:
        old_days_ago = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 90 * 86400)
        )
        self.database.execute(
            "INSERT INTO agent_events (created_at, worker, tool, status) VALUES (?, 'w', 't', 'ok')",
            (old_days_ago,),
        )
        # reasoning_reflections may not exist until first use; create it as the
        # store would.
        self.database.execute(
            """CREATE TABLE IF NOT EXISTS reasoning_reflections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                objective TEXT NOT NULL,
                lesson TEXT NOT NULL
            )"""
        )
        self.database.execute(
            "INSERT INTO reasoning_reflections (created_at, objective, lesson) VALUES (?, 'o', 'l')",
            (old_days_ago,),
        )
        # Real schedules (satisfying the FK), each with an old attempt row.
        scheduler = TaskScheduler(self.database)
        s_old = scheduler.schedule(title="old job", request_text="system info")
        s_unknown = scheduler.schedule(title="unknown job", request_text="system info")
        old_epoch = time.time() - 90 * 86400
        self.database.execute(
            "INSERT INTO schedule_attempts (schedule_id, attempt, started_epoch, finished_epoch, status) "
            "VALUES (?, 1, ?, ?, 'failed')",
            (s_old, old_epoch, old_epoch),
        )
        self.database.execute(
            "INSERT INTO schedule_attempts (schedule_id, attempt, started_epoch, finished_epoch, status) "
            "VALUES (?, 1, ?, ?, 'unknown_outcome')",
            (s_unknown, old_epoch, old_epoch),
        )

        summary = purge_expired_records(self.database, 30)
        self.assertEqual(summary["agent_events"], 1)
        self.assertEqual(summary["reasoning_reflections"], 1)
        self.assertEqual(summary["schedule_attempts"], 1)
        # The audit-significant attempt survives the purge.
        kept = self.database.fetch_one(
            "SELECT status FROM schedule_attempts WHERE schedule_id = ?", (s_unknown,)
        )
        self.assertEqual(kept["status"], "unknown_outcome")
        self.assertIsNone(self.database.fetch_one(
            "SELECT status FROM schedule_attempts WHERE schedule_id = ?", (s_old,)
        ))

    def test_purge_never_touches_audit_chain_or_ledgers(self) -> None:
        # Insert a row into the hash-chained trace table and an idempotency
        # ledger entry; the purge must leave both alone.
        self.database.execute(
            """INSERT INTO agent_trace_events (run_id, sequence, agent_id, tool_id, event_type,
               payload_json, event_hash)
               VALUES ('r1', 1, 'orchestrator', 't', 'run_start', '{}', 'v1:abc')"""
        )
        self.database.execute(
            "INSERT INTO tool_idempotency (idempotency_key, task_id, step_id, tool, effect_state) "
            "VALUES ('k1', 'task1', 's1', 't', 'SUCCEEDED')"
        )
        purge_expired_records(self.database, 1)
        self.assertEqual(
            self.database.fetch_one("SELECT COUNT(*) AS n FROM agent_trace_events")["n"], 1
        )
        self.assertEqual(
            self.database.fetch_one("SELECT COUNT(*) AS n FROM tool_idempotency")["n"], 1
        )


class _FakeCloseEvent:
    def __init__(self) -> None:
        self.ignored = False
        self.accepted = False

    def ignore(self) -> None:
        self.ignored = True

    def accept(self) -> None:
        self.accepted = True


@unittest.skipIf(QApplication is None, _GUI_IMPORT_ERROR)
class BoundedShutdownTests(unittest.TestCase):
    """U094: close is refused while tasks are pending, drains cooperatively,
    and then offers an explicit force-exit choice instead of trapping the
    owner in a permanently open window."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from tests.helpers import make_assistant

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.assistant = make_assistant(self.temp.name)
        self.window = MainWindow(self.assistant)
        self.window._shutdown_drain_seconds = 0.1

    def tearDown(self) -> None:
        self.window.pending_tasks = 0
        self.window.close()
        self.window.deleteLater()
        self.application.processEvents()
        self.assistant.close()
        self.temp.cleanup()

    @classmethod
    def tearDownClass(cls) -> None:
        QApplication.closeAllWindows()
        cls.application.processEvents()
        cls.application.quit()
        cls.application = None

    def test_drained_worker_closes_without_prompt(self) -> None:
        self.window.pending_tasks = 1
        stop = patch.object(
            self.assistant, "emergency_stop",
            side_effect=lambda: setattr(self.window, "pending_tasks", 0),
        )
        with stop, patch.object(
            QMessageBox, "question",
            side_effect=AssertionError("no prompt should appear once the worker drained"),
        ):
            event = _FakeCloseEvent()
            self.window.closeEvent(event)
        self.assertTrue(event.accepted)

    def test_stuck_worker_offers_force_exit_and_owner_can_quit(self) -> None:
        self.window.pending_tasks = 1
        with patch.object(self.assistant, "emergency_stop"), patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            event = _FakeCloseEvent()
            self.window.closeEvent(event)
        self.assertTrue(event.accepted, "owner chose force-exit; the window must close")

    def test_stuck_worker_owner_declines_force_exit(self) -> None:
        self.window.pending_tasks = 1
        with patch.object(self.assistant, "emergency_stop"), patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.No,
        ):
            event = _FakeCloseEvent()
            self.window.closeEvent(event)
        self.assertTrue(event.ignored, "owner declined; the window must stay open")
        self.assertFalse(event.accepted)
        self.assertEqual(self.window.pending_tasks, 1)


if __name__ == "__main__":
    unittest.main()
