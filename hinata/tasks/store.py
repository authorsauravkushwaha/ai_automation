"""SQLite checkpoints, plan-hash approvals, leases, reconciliation, and task lifecycle.

Safety invariants preserved:
- Interrupted ``RUNNING`` side effects are NEVER automatically replayed or resumed.
- Crash recovery transitions stale ``RUNNING`` steps to ``UNKNOWN_OUTCOME`` and
  runs read-only postcondition reconciliation before asking for human review when
  the outcome cannot be proven.
- Approval binds cryptographically to ``plan_hash``, ``source``, and version so
  neither duplicate claims nor post-preview plan mutations can execute.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from typing import Any

from hinata.core.planner import ExecutionPlan, PlanNode
from hinata.database.database import Database
from hinata.security.redaction import redact_value


class TaskStateError(RuntimeError):
    """A task is missing, changed, already claimed, or no longer runnable."""


STEP_STATES = frozenset(
    {
        "BLOCKED",
        "QUEUED",
        "READY",
        "AWAITING_APPROVAL",
        "RUNNING",
        "OBSERVING",
        "VERIFYING",
        "SUCCEEDED",
        "COMPLETED",  # Retained alias for backward compatibility with existing tests
        "FAILED",
        "UNKNOWN_OUTCOME",
        "CANCELLED",
        "SKIPPED",
    }
)

TASK_STATES = frozenset(
    {
        "CREATED",
        "DISCOVERING",
        "CLARIFYING",
        "PLANNING",
        "AWAITING_APPROVAL",
        "READY",
        "RUNNING",
        "WAITING_FOR_DEPENDENCY",
        "WAITING_FOR_USER",
        "PAUSED",
        "REPLANNING",
        "VERIFYING",
        "REPAIRING",
        "SUCCEEDED",
        "PARTIAL",
        "COMPLETED",  # Retained alias for backward compatibility with existing tests
        "FAILED",
        "BLOCKED",
        "UNKNOWN_OUTCOME",
        "CANCELLED",
    }
)


class TaskStore:
    def __init__(self, database: Database, *, max_revisions: int = 2) -> None:
        self.database = database
        self.max_revisions = max(0, min(max_revisions, 5))
        with database.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS agent_tasks (
                    id TEXT PRIMARY KEY, objective TEXT NOT NULL, source TEXT NOT NULL,
                    state TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                CREATE TABLE IF NOT EXISTS agent_task_steps (
                    task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL, tool TEXT NOT NULL, arguments_json TEXT NOT NULL,
                    state TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(task_id, ordinal)
                );
            """)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(agent_tasks)")}
            if "parent_id" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN parent_id TEXT")
            if "revision" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            if "user_request" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN user_request TEXT NOT NULL DEFAULT ''")
            if "verification_json" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN verification_json TEXT NOT NULL DEFAULT '[]'")
            if "verification_method" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN verification_method TEXT NOT NULL DEFAULT ''")
                if "attestation" in columns:
                    connection.execute("UPDATE agent_tasks SET verification_method='human' WHERE attestation <> ''")
            if "objective_evidence" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN objective_evidence TEXT NOT NULL DEFAULT ''")
            if "attestation" not in columns:
                connection.execute("ALTER TABLE agent_tasks ADD COLUMN attestation TEXT NOT NULL DEFAULT ''")
                # Earlier versions used COMPLETED to mean tool-reported success.
                # Preserve the records, but do not present those as verified tasks.
                connection.execute("UPDATE agent_tasks SET state='VERIFYING' WHERE state='COMPLETED'")
            else:
                # Also migrate legacy rows created before migrations recorded verification_method/attestation.
                connection.execute(
                    "UPDATE agent_tasks SET state='VERIFYING' WHERE state='COMPLETED' AND verification_method='' AND attestation=''"
                )
            # Ensure extended runtime columns exist even if TaskStore is initialized against a bare legacy DB.
            from hinata.database.migrations import apply_migrations
            apply_migrations(connection)

    def create(
        self,
        plan: ExecutionPlan,
        source: str,
        *,
        parent_id: str | None = None,
        revision: int = 0,
        user_request: str = "",
        autonomy_mode: str = "APPROVED_PLAN",
        owner: str = "local_owner",
        model_identity: str = "",
    ) -> str:
        if revision < 0 or revision > self.max_revisions or (revision == 0) != (parent_id is None):
            raise ValueError(f"Invalid plan revision={revision} / parent_id combination")
        task_id = uuid.uuid4().hex
        phash = plan.plan_hash()
        contract_dict = plan.contract.to_dict() if plan.contract else {}
        effective_nodes = (
            plan.nodes
            if plan.nodes
            else tuple(
                PlanNode(step_id=f"step_{i}", action=s)
                for i, s in enumerate(plan.steps, 1)
            )
        )
        with self.database.connect() as connection:
            connection.execute(
                """INSERT INTO agent_tasks(
                    id, objective, source, state, parent_id, revision, user_request,
                    owner, autonomy_mode, plan_hash, contract_json, model_identity
                ) VALUES(?, ?, ?, 'AWAITING_APPROVAL', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    plan.objective,
                    source,
                    parent_id,
                    revision,
                    user_request[:4000],
                    owner[:64],
                    autonomy_mode,
                    phash,
                    json.dumps(contract_dict, ensure_ascii=False),
                    model_identity[:200],
                ),
            )
            connection.executemany(
                """INSERT INTO agent_task_steps(
                    task_id, ordinal, step_id, agent_id, tool, arguments_json,
                    depends_on_json, risk_tier, side_effect, idempotency,
                    timeout_seconds, max_retries, explanation, condition, state
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'QUEUED')""",
                [
                    (
                        task_id,
                        i,
                        node.step_id,
                        node.agent_id,
                        node.action.tool,
                        json.dumps(node.action.arguments, ensure_ascii=True, sort_keys=True),
                        json.dumps(list(node.depends_on)),
                        node.risk_tier,
                        node.side_effect,
                        node.idempotency,
                        node.timeout_seconds,
                        node.max_retries,
                        node.explanation,
                        node.condition,
                    )
                    for i, node in enumerate(effective_nodes, 1)
                ],
            )
        return task_id

    def claim(
        self,
        task_id: str,
        plan: ExecutionPlan,
        source: str,
        *,
        approved_by: str = "owner",
        policy: str = "interactive_plan_approval",
        lease_owner: str = "main_worker",
        lease_seconds: float = 120.0,
    ) -> None:
        """Atomically claim and bind approval to the exact plan hash, steps, and source."""
        approval_record = {
            "approved_by": approved_by,
            "policy": policy,
            "plan_hash": plan.plan_hash(),
            "approved_at_epoch": round(time.time(), 3),
            "expires_at_epoch": round(time.time() + 3600.0, 3),
        }
        lease_exp = str(round(time.time() + max(5.0, lease_seconds), 3))
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                "SELECT source, state, plan_hash, version FROM agent_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            rows = connection.execute(
                "SELECT tool, arguments_json FROM agent_task_steps WHERE task_id = ? ORDER BY ordinal", (task_id,)
            ).fetchall()
            expected = [(step.tool, step.arguments) for step in plan.steps]
            actual = [(row["tool"], json.loads(row["arguments_json"])) for row in rows]
            if task is None or task["state"] != "AWAITING_APPROVAL" or task["source"] != source or actual != expected:
                raise TaskStateError("Plan is missing, changed, already claimed, or no longer awaiting approval")
            if task["plan_hash"] and task["plan_hash"] != plan.plan_hash():
                raise TaskStateError("Plan hash changed since approval preview; approval invalidated")
            res = connection.execute(
                """UPDATE agent_tasks SET state='RUNNING', version = version + 1,
                   approval_json = ?, lease_owner = ?, lease_expires_at = ?,
                   updated_at=datetime('now')
                   WHERE id=? AND version=? AND state='AWAITING_APPROVAL'""",
                (json.dumps(approval_record), lease_owner, lease_exp, task_id, task["version"]),
            )
            if res.rowcount != 1:
                raise TaskStateError("Concurrent task claim conflict")

    def heartbeat(self, task_id: str, lease_owner: str = "main_worker", lease_seconds: float = 120.0) -> bool:
        """Extend a lease, but never revive one that has already lapsed.

        ``lease_expires_at`` is stored as a text float (epoch seconds). Comparing
        it to the text ``datetime('now')`` would cast the column to 0 and let a
        dead worker's lease be silently renewed forever, so the comparison is
        numeric via :func:`sqlite_epoch_compare`.
        """
        lease_exp = str(round(time.time() + max(5.0, lease_seconds), 3))
        now = str(round(time.time(), 3))
        with self.database.connect() as conn:
            res = conn.execute(
                "UPDATE agent_tasks SET lease_expires_at = ?, updated_at=datetime('now')"
                " WHERE id = ? AND state = 'RUNNING' AND lease_owner = ?"
                " AND (lease_expires_at = '' OR CAST(lease_expires_at AS REAL) > CAST(? AS REAL))",
                (lease_exp, task_id, lease_owner, now),
            )
            return res.rowcount == 1

    def lease_expired(self, task_id: str) -> bool:
        """True when the stored lease has passed; an empty lease never expires."""
        row = self.database.fetch_one(
            "SELECT lease_expires_at FROM agent_tasks WHERE id = ?", (task_id,)
        )
        if row is None:
            return False
        raw = str(row["lease_expires_at"] or "")
        if not raw:
            return False
        try:
            expires = float(raw)
        except (TypeError, ValueError):
            return True  # unreadable lease is treated as expired, never as valid
        return expires <= time.time()

    def reclaim_expired_leases(self) -> list[str]:
        """Move RUNNING tasks with a lapsed lease to PAUSED for explicit recovery.

        A worker that dies mid-run leaves its task RUNNING with a lease that is
        never refreshed. Without this sweep the task is stuck forever and
        :meth:`reconcile_interrupted_task` can never be reached, because it needs
        a decision about steps whose outcome is unknown.
        """
        now = str(round(time.time(), 3))
        with self.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id FROM agent_tasks WHERE state = 'RUNNING'"
                " AND lease_expires_at <> '' AND CAST(lease_expires_at AS REAL) <= CAST(? AS REAL)",
                (now,),
            ).fetchall()
            ids = [str(row["id"]) for row in rows]
            for task_id in ids:
                conn.execute(
                    "UPDATE agent_tasks SET state = 'PAUSED', version = version + 1,"
                    " error_code = 'LEASE_EXPIRED', updated_at = datetime('now') WHERE id = ?",
                    (task_id,),
                )
            return ids

    def pause_task(self, task_id: str, reason: str = "User paused at safe boundary") -> bool:
        """Pause a claimed RUNNING task only at a boundary with no in-flight step."""
        with self.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            inflight = conn.execute(
                "SELECT 1 FROM agent_task_steps WHERE task_id = ? AND state = 'RUNNING'",
                (task_id,),
            ).fetchone()
            if inflight is not None:
                return False
            res = conn.execute(
                """UPDATE agent_tasks SET state = 'PAUSED', paused_reason = ?,
                   version = version + 1, updated_at = datetime('now')
                   WHERE id = ? AND state = 'RUNNING'""",
                (reason[:300], task_id),
            )
            return res.rowcount == 1

    def resume_paused_task(self, task_id: str, plan: ExecutionPlan | None = None) -> bool:
        """Resume within the original, unexpired approval and only from known outcomes.

        A reconciled failed action may return to QUEUED only when its effect is
        proven NOT_STARTED and the stored tool contract says it is idempotent or
        deduplicated. Unknown or possibly-applied side effects always block resume.
        """
        with self.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute(
                "SELECT state, plan_hash, approval_json FROM agent_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if task is None or task["state"] != "PAUSED":
                return False
            try:
                approval = json.loads(task["approval_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                return False
            if not isinstance(approval, dict):
                return False
            try:
                expires = float(approval.get("expires_at_epoch", 0))
            except (TypeError, ValueError):
                return False
            if (
                not approval.get("approved_by")
                or not task["plan_hash"]
                or approval.get("plan_hash") != task["plan_hash"]
                or expires <= time.time()
            ):
                return False
            steps = conn.execute(
                """SELECT ordinal, step_id, tool, arguments_json, depends_on_json, condition,
                          state, effect_state, idempotency
                   FROM agent_task_steps WHERE task_id = ? ORDER BY ordinal""",
                (task_id,),
            ).fetchall()
            if not steps:
                return False
            if plan is not None:
                expected_nodes = (
                    list(plan.nodes)
                    if plan.nodes
                    else [PlanNode(step_id=f"step_{i}", action=step) for i, step in enumerate(plan.steps, 1)]
                )
                expected = [
                    (node.step_id, node.action.tool, node.action.arguments,
                     list(node.depends_on), node.condition)
                    for node in expected_nodes
                ]
                actual = [
                    (str(step["step_id"]), str(step["tool"]), json.loads(step["arguments_json"]),
                     json.loads(step["depends_on_json"] or "[]"), str(step["condition"] or ""))
                    for step in steps
                ]
                if plan.plan_hash() != task["plan_hash"] or actual != expected:
                    return False
            retryable: list[int] = []
            for step in steps:
                if step["state"] in {"QUEUED", "COMPLETED", "SKIPPED", "SUCCEEDED"}:
                    continue
                if (
                    step["state"] == "FAILED"
                    and step["effect_state"] == "NOT_STARTED"
                    and step["idempotency"] in {"idempotent", "deduplicated"}
                ):
                    retryable.append(int(step["ordinal"]))
                    continue
                return False
            for ordinal in retryable:
                conn.execute(
                    "UPDATE agent_task_steps SET state='QUEUED', retry_count=retry_count+1 WHERE task_id=? AND ordinal=? AND state='FAILED'",
                    (task_id, ordinal),
                )
            res = conn.execute(
                """UPDATE agent_tasks SET state = 'RUNNING', paused_reason = '',
                   version = version + 1, updated_at = datetime('now')
                   WHERE id = ? AND state = 'PAUSED'""",
                (task_id,),
            )
            return res.rowcount == 1

    def restore_approved_plan(self, task_id: str, planner: Any) -> ExecutionPlan:
        """Rebuild a plan from checkpoints and verify its exact original approval hash."""
        task = self.get(task_id)
        if task is None or task["state"] != "PAUSED":
            raise TaskStateError("Only a PAUSED task can be resumed")
        candidate = {
            "type": "plan",
            "objective": str(task["objective"]),
            "steps": [
                {
                    "step_id": str(step["step_id"]),
                    "tool": str(step["tool"]),
                    "arguments": json.loads(step["arguments_json"]),
                    "depends_on": json.loads(step["depends_on_json"] or "[]"),
                    "agent_id": str(step["agent_id"]),
                    "explanation": str(step["explanation"]),
                    "condition": str(step.get("condition", "")),
                }
                for step in task["steps"]
            ],
        }
        plan = planner.validate(
            candidate,
            allow_confirm_tools=True,
            user_request=str(task["user_request"] or task["objective"]),
            autonomy_mode=str(task["autonomy_mode"] or "APPROVED_PLAN"),
        )
        try:
            approval = json.loads(task["approval_json"] or "{}")
        except (TypeError, json.JSONDecodeError) as exc:
            raise TaskStateError("Stored approval record is malformed") from exc
        if (
            not isinstance(approval, dict)
            or not approval.get("approved_by")
            or not task["plan_hash"]
            or plan.plan_hash() != task["plan_hash"]
            or approval.get("plan_hash") != task["plan_hash"]
        ):
            raise TaskStateError("Stored task no longer matches its approved plan")
        return plan

    def reconcile_interrupted_task(
        self,
        task_id: str,
        reconciler: Callable[[str, dict[str, Any]], tuple[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Explicit owner-triggered crash reconciliation. Never replays actions!

        Marks interrupted ``RUNNING`` steps as ``UNKNOWN_OUTCOME`` unless a read-only
        ``reconciler(tool, args)`` proves ``('verified', detail)`` or ``('not_applied', detail)``.
        """
        task = self.get(task_id)
        if task is None:
            raise TaskStateError("Task does not exist")
        step_reports: list[dict[str, Any]] = []
        any_unknown = False
        with self.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            steps = conn.execute(
                "SELECT ordinal, step_id, tool, arguments_json, state FROM agent_task_steps WHERE task_id = ? ORDER BY ordinal",
                (task_id,),
            ).fetchall()
            for step in steps:
                if step["state"] != "RUNNING":
                    continue
                args = json.loads(step["arguments_json"])
                outcome_state = "UNKNOWN_OUTCOME"
                detail = "Process interrupted while step was RUNNING; side effect uncertain. Never auto-replayed."
                effect_state = "UNKNOWN"
                if reconciler is not None:
                    status_code, recon_detail = reconciler(str(step["tool"]), args)
                    if status_code == "verified":
                        outcome_state = "COMPLETED"
                        effect_state = "SUCCEEDED"
                        detail = f"Reconciled via read-only postcondition: {recon_detail}"
                    elif status_code == "not_applied":
                        outcome_state = "FAILED"
                        effect_state = "NOT_STARTED"
                        detail = f"Reconciled as not applied: {recon_detail}"
                if outcome_state == "UNKNOWN_OUTCOME":
                    any_unknown = True
                conn.execute(
                    "UPDATE agent_task_steps SET state = ?, effect_state = ?, evidence = ? WHERE task_id = ? AND ordinal = ?",
                    (outcome_state, effect_state, detail[:500], task_id, step["ordinal"]),
                )
                step_reports.append(
                    {
                        "ordinal": step["ordinal"],
                        "step_id": step["step_id"],
                        "tool": step["tool"],
                        "reconciled_state": outcome_state,
                        "detail": detail,
                    }
                )
            new_task_state = "UNKNOWN_OUTCOME" if any_unknown else ("PAUSED" if step_reports else task["state"])
            if step_reports:
                conn.execute(
                    "UPDATE agent_tasks SET state = ?, version = version + 1, updated_at = datetime('now') WHERE id = ?",
                    (new_task_state, task_id),
                )
        return {"task_id": task_id, "state": new_task_state, "reconciled_steps": step_reports}

    def update_world_state(self, task_id: str, patch: dict[str, Any]) -> None:
        row = self.database.fetch_one("SELECT world_state_json FROM agent_tasks WHERE id = ?", (task_id,))
        current = json.loads(row["world_state_json"] or "{}") if row else {}
        current.update(redact_value(patch))
        self.database.execute(
            "UPDATE agent_tasks SET world_state_json = ?, updated_at = datetime('now') WHERE id = ?",
            (json.dumps(current, ensure_ascii=False)[:8000], task_id),
        )

    def transition(self, task_id: str, state: str, *, reason: str = "", error_code: str = "") -> bool:
        """Atomically move a durable task through the public lifecycle states.

        This is intentionally explicit rather than a permissive string update so
        UI/scheduler integrations cannot accidentally turn an uncertain effect
        into success.  The legacy ``COMPLETED`` alias remains readable, but new
        code should use ``SUCCEEDED`` or ``PARTIAL`` after verification.
        """
        if state not in TASK_STATES:
            raise TaskStateError(f"Unsupported task state '{state}'")
        transitions = {
            "CREATED": {"DISCOVERING", "PLANNING", "AWAITING_APPROVAL", "CANCELLED"},
            "DISCOVERING": {"PLANNING", "WAITING_FOR_USER", "BLOCKED", "CANCELLED"},
            "CLARIFYING": {"PLANNING", "WAITING_FOR_USER", "CANCELLED"},
            "PLANNING": {"AWAITING_APPROVAL", "READY", "WAITING_FOR_USER", "BLOCKED", "FAILED", "CANCELLED"},
            "AWAITING_APPROVAL": {"READY", "WAITING_FOR_USER", "CANCELLED"},
            "READY": {"RUNNING", "WAITING_FOR_DEPENDENCY", "CANCELLED"},
            "WAITING_FOR_DEPENDENCY": {"READY", "BLOCKED", "CANCELLED"},
            "WAITING_FOR_USER": {"READY", "PLANNING", "CANCELLED"},
            "PAUSED": {"READY", "CANCELLED", "UNKNOWN_OUTCOME"},
            "RUNNING": {"VERIFYING", "REPAIRING", "PAUSED", "PARTIAL", "SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED", "UNKNOWN_OUTCOME"},
            "VERIFYING": {"REPAIRING", "SUCCEEDED", "PARTIAL", "FAILED", "WAITING_FOR_USER", "UNKNOWN_OUTCOME"},
            "REPAIRING": {"READY", "RUNNING", "VERIFYING", "PARTIAL", "FAILED", "BLOCKED", "CANCELLED"},
            "REPLANNING": {"AWAITING_APPROVAL", "READY", "BLOCKED", "FAILED", "CANCELLED"},
            "PARTIAL": {"REPAIRING", "VERIFYING", "SUCCEEDED", "CANCELLED"},
            "SUCCEEDED": set(),
            "COMPLETED": set(),
            "FAILED": {"REPAIRING", "REPLANNING"},
            "BLOCKED": {"PLANNING", "READY", "CANCELLED"},
            "UNKNOWN_OUTCOME": {"WAITING_FOR_USER", "VERIFYING", "CANCELLED"},
            "CANCELLED": set(),
        }
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT state, version FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise TaskStateError("Task not found")
            current = str(row["state"])
            if state != current and state not in transitions.get(current, set()):
                raise TaskStateError(f"Cannot transition task from {current} to {state}")
            result = connection.execute(
                """UPDATE agent_tasks SET state=?, paused_reason=?, error_code=?, version=version+1,
                   updated_at=datetime('now') WHERE id=? AND version=?""",
                (state, reason[:500], error_code[:80], task_id, row["version"]),
            )
            if result.rowcount != 1:
                raise TaskStateError("Concurrent task transition conflict")
            connection.execute(
                """INSERT INTO agent_events(worker, tool, status, task_id, event_type, details_json)
                   VALUES('task_store', '', ?, ?, 'task_state_transition', ?)""",
                (state, task_id, json.dumps(redact_value({"from": current, "to": state, "reason": reason[:500]}), ensure_ascii=False)),
            )
            return True

    def record_step_observation(self, task_id: str, ordinal: int, observation: dict[str, Any], *, effect_state: str = "SUCCEEDED", retry_count: int | None = None) -> None:
        self.database.execute(
            """UPDATE agent_task_steps SET observation_json = ?, effect_state = ?,
               retry_count = COALESCE(?, retry_count) WHERE task_id = ? AND ordinal = ?""",
            (
                json.dumps(redact_value(observation), ensure_ascii=False)[:4000],
                effect_state,
                retry_count,
                task_id,
                ordinal,
            ),
        )

    def export_task(self, task_id: str) -> dict[str, Any]:
        task = self.get(task_id)
        if task is None:
            raise TaskStateError("Task not found")
        return redact_value(task)

    def dashboard_summary(self) -> dict[str, Any]:
        counts_rows = self.database.fetch_all(
            "SELECT state, COUNT(*) AS count FROM agent_tasks GROUP BY state"
        )
        counts = {str(r["state"]): int(r["count"]) for r in counts_rows}
        return {
            "counts_by_state": counts,
            "recent": self.recent(25),
        }

    def cancel_pending(self, task_id: str) -> bool:
        with self.database.connect() as connection:
            result = connection.execute(
                "UPDATE agent_tasks SET state='CANCELLED', updated_at=datetime('now') WHERE id=? AND state='AWAITING_APPROVAL'", (task_id,)
            )
            return result.rowcount == 1

    def start_step(self, task_id: str, ordinal: int) -> None:
        with self.database.connect() as connection:
            result = connection.execute("""UPDATE agent_task_steps SET state='RUNNING'
                WHERE task_id=? AND ordinal=? AND state='QUEUED' AND EXISTS
                (SELECT 1 FROM agent_tasks WHERE id=? AND state='RUNNING')""", (task_id, ordinal, task_id))
            if result.rowcount != 1:
                raise TaskStateError("Cannot checkpoint the next task step")

    def finish_step(self, task_id: str, ordinal: int, success: bool, evidence: str) -> None:
        with self.database.connect() as connection:
            result = connection.execute("""UPDATE agent_task_steps SET state=?, evidence=?
                WHERE task_id=? AND ordinal=? AND state='RUNNING' AND EXISTS
                (SELECT 1 FROM agent_tasks WHERE id=? AND state='RUNNING')""",
                ("COMPLETED" if success else "FAILED", evidence[:500], task_id, ordinal, task_id))
            if result.rowcount != 1:
                raise TaskStateError("Cannot checkpoint task result; outcome may be uncertain")

    def skip_step(self, task_id: str, ordinal: int, reason: str) -> None:
        """Durably record a branch that was not selected; never call it successful."""
        with self.database.connect() as connection:
            result = connection.execute(
                """UPDATE agent_task_steps SET state='SKIPPED', effect_state='NOT_STARTED', evidence=?
                   WHERE task_id=? AND ordinal=? AND state='QUEUED' AND EXISTS
                   (SELECT 1 FROM agent_tasks WHERE id=? AND state='RUNNING')""",
                (reason[:500], task_id, ordinal, task_id),
            )
            if result.rowcount != 1:
                raise TaskStateError("Cannot checkpoint skipped task step")

    def finish(self, task_id: str, state: str) -> None:
        if state not in {"FAILED", "BLOCKED", "PARTIAL", "CANCELLED", "UNKNOWN_OUTCOME"}:
            raise ValueError("Invalid final task state")
        with self.database.connect() as connection:
            result = connection.execute("""UPDATE agent_tasks SET state=?, updated_at=datetime('now')
                WHERE id=? AND state IN ('RUNNING', 'PAUSED', 'REPLANNING')""", (state, task_id))
            if result.rowcount != 1:
                raise TaskStateError("Cannot finalize task")

    def begin_verification(self, task_id: str, checks: list[dict[str, Any]]) -> None:
        """Never claim objective completion from tool return codes alone."""
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute("SELECT state FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            steps = connection.execute("SELECT ordinal, tool, state FROM agent_task_steps WHERE task_id=? ORDER BY ordinal", (task_id,)).fetchall()
            if not task or task["state"] != "RUNNING" or not steps or any(
                step["state"] not in {"COMPLETED", "SKIPPED"} for step in steps
            ):
                raise TaskStateError("Task is not ready for verification")
            if len(checks) != len(steps) or any(
                c.get("step") != step["ordinal"] or c.get("tool") != step["tool"] or c.get("status") not in {"verified", "unknown", "contradicted"}
                for c, step in zip(checks, steps, strict=True)
            ):
                raise TaskStateError("Verification evidence does not match the task")
            state = "FAILED" if any(c["status"] == "contradicted" for c in checks) else "VERIFYING"
            connection.execute("UPDATE agent_tasks SET state=?, verification_json=?, updated_at=datetime('now') WHERE id=?",
                               (state, json.dumps(checks), task_id))

    def complete_folder_objective(self, task_id: str, proof: dict[str, Any]) -> bool:
        """Record a narrowly scoped verifier result only against its exact checkpoint."""
        if set(proof) == {"kind", "path", "requested", "tool_path"} and proof["kind"] == "folder_exists":
            tool_paths = [proof["tool_path"]]
        elif (set(proof) == {"kind", "paths", "requested", "tool_paths"}
              and proof["kind"] == "folders_exist" and isinstance(proof["paths"], list)
              and isinstance(proof["tool_paths"], list)
              and 2 <= len(proof["paths"]) == len(proof["tool_paths"]) <= 5):
            tool_paths = proof["tool_paths"]
        else:
            raise TaskStateError("Unsupported objective proof")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute("SELECT state, user_request, verification_json FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            rows = connection.execute("SELECT tool, arguments_json, state FROM agent_task_steps WHERE task_id=? ORDER BY ordinal", (task_id,)).fetchall()
            if not task or task["state"] != "VERIFYING":
                return False
            checks = json.loads(task["verification_json"])
            if (task["user_request"] != proof["requested"] or len(rows) != len(tool_paths) or
                len(checks) != len(rows) or any(
                    row["tool"] != "create_folder" or row["state"] != "COMPLETED" or
                    json.loads(row["arguments_json"]) != {"path": tool_path} or
                    check.get("status") != "verified" or check.get("tool") != row["tool"] or
                    check.get("step") != ordinal
                    for ordinal, (row, tool_path, check) in enumerate(zip(rows, tool_paths, checks, strict=True), 1)
                )):
                raise TaskStateError("Objective proof does not match task evidence")
            result = connection.execute("""UPDATE agent_tasks SET state='COMPLETED', verification_method='folder_postcondition',
                objective_evidence=?, updated_at=datetime('now') WHERE id=? AND state='VERIFYING'""", (json.dumps(proof), task_id))
            if result.rowcount == 1:
                self._resolve_downstream_waits_in_tx(connection, task_id, upstream_succeeded=True)
            return result.rowcount == 1

    def attest(self, task_id: str, evidence: str, *, satisfied: bool, checks: list[dict[str, Any]]) -> bool:
        if not isinstance(satisfied, bool):
            raise ValueError("Review decision must be a boolean")
        if not isinstance(evidence, str) or not 10 <= len(evidence.strip()) <= 1000:
            raise ValueError("Provide 10..1000 characters of observed evidence")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            steps = connection.execute("SELECT ordinal, tool, state FROM agent_task_steps WHERE task_id=? ORDER BY ordinal", (task_id,)).fetchall()
            if not steps or len(checks) != len(steps) or any(
                c.get("step") != step["ordinal"] or c.get("tool") != step["tool"] or
                c.get("status") not in {"verified", "unknown", "contradicted"} or
                step["state"] not in {"COMPLETED", "SKIPPED"}
                for c, step in zip(checks, steps, strict=True)
            ):
                raise TaskStateError("Verification evidence does not match the task")
            if satisfied and any(c["status"] == "contradicted" for c in checks):
                raise TaskStateError("Contradicted checks cannot be marked complete")
            result = connection.execute("""UPDATE agent_tasks SET state=?, attestation=?, verification_json=?, verification_method='human', updated_at=datetime('now')
                WHERE id=? AND state='VERIFYING'""", ("COMPLETED" if satisfied else "FAILED", evidence.strip(), json.dumps(checks), task_id))
            return result.rowcount == 1

    def complete_verified_objective(
        self,
        task_id: str,
        *,
        method: str = "acceptance_engine",
        evidence: dict[str, Any],
    ) -> bool:
        """Complete a VERIFYING task only when independent acceptance checks succeeded with zero contradictions."""
        if not isinstance(evidence, dict) or not evidence.get("accepted"):
            raise TaskStateError("Objective acceptance evidence is missing or not accepted")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                "SELECT state, verification_json FROM agent_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if not task or task["state"] != "VERIFYING":
                return False
            checks = json.loads(task["verification_json"] or "[]")
            if any(c.get("status") == "contradicted" for c in checks):
                raise TaskStateError("Contradicted postconditions cannot be marked verified")
            res = connection.execute(
                """UPDATE agent_tasks
                   SET state='COMPLETED', verification_method=?, objective_evidence=?,
                       version=version+1, updated_at=datetime('now')
                   WHERE id=? AND state='VERIFYING'""",
                (
                    method.strip()[:64] or "acceptance_engine",
                    json.dumps(redact_value(evidence), ensure_ascii=False)[:12000],
                    task_id,
                ),
            )
            if res.rowcount == 1:
                self._resolve_downstream_waits_in_tx(connection, task_id, upstream_succeeded=True)
            return res.rowcount == 1

    def add_dependency_wait(
        self,
        task_id: str,
        *,
        depends_on_task_id: str,
        depends_on_step_id: str = "",
        condition_type: str = "task_succeeded",
        details: dict[str, Any] | None = None,
    ) -> str:
        """Register an explicit cross-task dependency wait and transition task to WAITING_FOR_DEPENDENCY."""
        if not task_id or not depends_on_task_id or task_id == depends_on_task_id:
            raise TaskStateError("Dependency wait requires distinct task_id and depends_on_task_id")
        wait_id = uuid.uuid4().hex[:16]
        with self.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            target = conn.execute("SELECT state FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            upstream = conn.execute("SELECT state FROM agent_tasks WHERE id=?", (depends_on_task_id,)).fetchone()
            if target is None or upstream is None:
                raise TaskStateError("Both dependent and upstream tasks must exist")
            if str(target["state"]) not in {"READY", "WAITING_FOR_DEPENDENCY", "CREATED", "PLANNING"}:
                raise TaskStateError(f"Task in state '{target['state']}' cannot enter WAITING_FOR_DEPENDENCY")
            already_done = str(upstream["state"]) in {"SUCCEEDED", "COMPLETED"}
            wait_state = "RESOLVED" if already_done else "WAITING"
            conn.execute(
                """INSERT INTO task_dependency_waits(
                    wait_id, task_id, depends_on_task_id, depends_on_step_id,
                    condition_type, state, resolved_at, details_json
                ) VALUES(?, ?, ?, ?, ?, ?, CASE WHEN ?='RESOLVED' THEN datetime('now') ELSE '' END, ?)""",
                (
                    wait_id,
                    task_id,
                    depends_on_task_id,
                    depends_on_step_id[:64],
                    condition_type[:40],
                    wait_state,
                    wait_state,
                    json.dumps(redact_value(details or {}), ensure_ascii=False)[:2000],
                ),
            )
            if not already_done:
                conn.execute(
                    """UPDATE agent_tasks SET state='WAITING_FOR_DEPENDENCY', version=version+1,
                       updated_at=datetime('now') WHERE id=?""",
                    (task_id,),
                )
        return wait_id

    @staticmethod
    def _resolve_downstream_waits_in_tx(
        conn: Any, upstream_task_id: str, *, upstream_succeeded: bool
    ) -> list[str]:
        waiting = conn.execute(
            "SELECT wait_id, task_id FROM task_dependency_waits WHERE depends_on_task_id=? AND state='WAITING'",
            (upstream_task_id,),
        ).fetchall()
        if not waiting:
            return []
        new_wait_state = "RESOLVED" if upstream_succeeded else "BLOCKED"
        affected_tasks: set[str] = set()
        for wrow in waiting:
            conn.execute(
                "UPDATE task_dependency_waits SET state=?, resolved_at=datetime('now') WHERE wait_id=?",
                (new_wait_state, wrow["wait_id"]),
            )
            affected_tasks.add(str(wrow["task_id"]))

        unblocked: list[str] = []
        for tid in sorted(affected_tasks):
            if not upstream_succeeded:
                conn.execute(
                    """UPDATE agent_tasks SET state='BLOCKED', paused_reason=?, version=version+1,
                       updated_at=datetime('now') WHERE id=? AND state='WAITING_FOR_DEPENDENCY'""",
                    (f"Upstream dependency {upstream_task_id} failed", tid),
                )
                continue
            rem = conn.execute(
                "SELECT 1 FROM task_dependency_waits WHERE task_id=? AND state='WAITING'",
                (tid,),
            ).fetchone()
            if rem is None:
                cur = conn.execute(
                    """UPDATE agent_tasks SET state='READY', paused_reason='', version=version+1,
                       updated_at=datetime('now') WHERE id=? AND state='WAITING_FOR_DEPENDENCY'""",
                    (tid,),
                )
                if cur.rowcount == 1:
                    unblocked.append(tid)
        return unblocked

    def resolve_dependency_waits(self, upstream_task_id: str) -> list[str]:
        """Inspect upstream task state and unblock or block any waiting downstream tasks."""
        with self.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            up = conn.execute("SELECT state FROM agent_tasks WHERE id=?", (upstream_task_id,)).fetchone()
            if up is None:
                return []
            st = str(up["state"])
            if st in {"SUCCEEDED", "COMPLETED"}:
                return self._resolve_downstream_waits_in_tx(conn, upstream_task_id, upstream_succeeded=True)
            if st in {"FAILED", "CANCELLED", "UNKNOWN_OUTCOME", "BLOCKED"}:
                return self._resolve_downstream_waits_in_tx(conn, upstream_task_id, upstream_succeeded=False)
            return []

    def list_dependency_waits(self, task_id: str = "") -> list[dict[str, Any]]:
        if task_id:
            return self.database.fetch_all(
                "SELECT * FROM task_dependency_waits WHERE task_id=? ORDER BY created_at ASC",
                (task_id,),
            )
        return self.database.fetch_all(
            "SELECT * FROM task_dependency_waits ORDER BY created_at DESC LIMIT 100"
        )

    def recover_on_startup(
        self,
        reconciler: Callable[[str, dict[str, Any]], tuple[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Sweep expired leases and reconcile stale RUNNING steps without replaying side effects."""
        reclaimed = self.reclaim_expired_leases()
        reconciled: list[dict[str, Any]] = []
        for tid in reclaimed:
            rep = self.reconcile_interrupted_task(tid, reconciler=reconciler)
            reconciled.append(rep)
        return {
            "reclaimed_task_ids": reclaimed,
            "reconciled_reports": reconciled,
        }

    def get(self, task_id: str) -> dict[str, Any] | None:
        task = self.database.fetch_one("SELECT * FROM agent_tasks WHERE id=?", (task_id,))
        if task is None:
            return None
        task["steps"] = self.database.fetch_all(
            "SELECT * FROM agent_task_steps WHERE task_id=? ORDER BY ordinal", (task_id,)
        )
        return task

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.database.fetch_all(
            "SELECT * FROM agent_tasks ORDER BY rowid DESC LIMIT ?", (max(1, min(limit, 100)),)
        )
