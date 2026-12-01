"""Owner-configurable data retention.

Deletion and retention are transparent and split by data class:

* **Never deleted automatically** — audit-chain and safety records:
  ``agent_trace_events`` (hash-chained; deletion would break successor links),
  ``agent_runs``, audit checkpoints, ``tool_idempotency`` (replay protection),
  ``agent_subtask_reports`` (evidence contracts), ``coding_workspaces`` /
  ``coding_patches`` (rollback contracts), ``scheduled_tasks`` (owner-managed),
  ``conversations`` / ``preferences`` / ``memory_records`` (bounded by
  ``memory.conversation_limit`` and explicit ``clear memory``).
* **Purgeable after ``agentic.retention_days``** — operational history that
  does not carry effect evidence: ``agent_events`` (inter-agent messages),
  ``reasoning_reflections`` (model self-critique), and ``schedule_attempts``
  *except* rows whose status is audit-significant
  (``unknown_outcome`` / ``reconciled_*``), which are retained until the owner
  deletes the schedule itself.

Retention is a privacy convenience, not a security control: purged operational
rows are gone, and the audit chain is left intact by design.
"""

from __future__ import annotations

import time

from hinata.database.database import Database

#: Attempt statuses that must survive retention purges.
_AUDIT_SIGNIFICANT_ATTEMPT_STATUSES = (
    "unknown_outcome",
    "reconciled_completed",
    "reconciled_not_applied",
)


def purge_expired_records(database: Database, retention_days: int) -> dict[str, int]:
    """Delete operational records older than ``retention_days``.

    Returns the number of rows removed per table. ``retention_days <= 0``
    performs no deletion. The audit chain and safety ledgers are untouched.
    """
    days = max(0, int(retention_days))
    result: dict[str, int] = {"agent_events": 0, "reasoning_reflections": 0, "schedule_attempts": 0}
    if days <= 0:
        return result
    cutoff = time.time() - days * 86400
    cutoff_text = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(cutoff))
    placeholders = ", ".join("?" for _ in _AUDIT_SIGNIFICANT_ATTEMPT_STATUSES)
    with database.connect() as conn:
        def _table_exists(name: str) -> bool:
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone() is not None

        if _table_exists("agent_events"):
            result["agent_events"] = conn.execute(
                "DELETE FROM agent_events WHERE created_at < ?", (cutoff_text,)
            ).rowcount
        if _table_exists("reasoning_reflections"):
            result["reasoning_reflections"] = conn.execute(
                "DELETE FROM reasoning_reflections WHERE created_at < ?", (cutoff_text,)
            ).rowcount
        if _table_exists("schedule_attempts"):
            result["schedule_attempts"] = conn.execute(
                f"DELETE FROM schedule_attempts WHERE finished_epoch < ? AND status NOT IN ({placeholders})",
                (cutoff, *_AUDIT_SIGNIFICANT_ATTEMPT_STATUSES),
            ).rowcount
    return result
