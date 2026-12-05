"""Persistent, bounded closed-loop autonomous goal orchestration."""
from __future__ import annotations

import json
import math
import threading
import uuid
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from hinata.core.errors import BudgetTracker, CancellationToken, ClassifiedError, TaskBudget
from hinata.core.planner import PLAN_SAFE_TOOLS
from hinata.core.types import ActionRequest, ActionResult


@dataclass(slots=True)
class CycleRecord:
    cycle: int
    task_id: str
    task_state: str
    diagnosis: str = ""
    accepted: bool = False
    replanned_to_task_id: str = ""
    contradictions: list[dict[str, Any]] = field(default_factory=list)
    unmet_criteria: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class GoalRunResult:
    run_id: str
    status: str
    accepted: bool
    root_task_id: str
    final_task_id: str
    summary: str
    cycles: list[CycleRecord] = field(default_factory=list)
    acceptance: dict[str, Any] = field(default_factory=dict)
    clarification: dict[str, Any] = field(default_factory=dict)
    compensation: dict[str, Any] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    pending_gate: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from hinata.security.redaction import redact_value
        return redact_value({
            "run_id": self.run_id, "status": self.status, "accepted": self.accepted,
            "root_task_id": self.root_task_id, "final_task_id": self.final_task_id,
            "summary": self.summary, "cycles": [cycle.to_dict() for cycle in self.cycles],
            "acceptance": self.acceptance, "clarification": self.clarification,
            "compensation": self.compensation, "budget": self.budget,
            "pending_gate": self.pending_gate,
        })


class AgentRuntimeV2:
    """Drive planning, durable execution, independent acceptance, and bounded repair."""

    def __init__(self, orchestrator: Any) -> None:
        self.orchestrator = orchestrator
        from hinata.agents.reviewer import ObjectiveAcceptanceEngine
        from hinata.core.planner import ClarificationEngine
        self.clarifier = ClarificationEngine(orchestrator.memory.database)
        self.acceptance_engine = ObjectiveAcceptanceEngine(
            orchestrator.reviewer, llm=orchestrator.llm
        )
        self._jobs_lock = threading.RLock()
        self._jobs: dict[str, threading.Thread] = {}
        self._tokens: dict[str, CancellationToken] = {}
        orchestrator.tracer.recover_interrupted_runs()

    def _goal_budget(self, supplied: dict[str, Any] | None) -> TaskBudget:
        """An owner goal may lower configured limits, never silently raise them."""
        base = self.orchestrator.default_budget
        values = {} if supplied is None else supplied
        if not isinstance(values, dict) or set(values) - set(base.to_dict()):
            raise ValueError("Unsupported goal budget fields")
        bounded = {}
        for key, value in values.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("Goal budget values must be finite numbers")
            if not key.endswith("seconds") and type(value) is not int:
                raise ValueError("Goal budget counters must be integers")
            if value < 0 or (value == 0 and key != "max_replans"):
                raise ValueError("Goal budget must be positive (max_replans may be zero)")
            bounded[key] = min(value, getattr(base, key))
        return replace(base, **bounded)

    def start_goal(
        self, request_text: str, *, autonomy_mode: str = "LOW_RISK_AUTONOMY",
        max_cycles: int = 3, budget: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue a durable goal and execute it on a cancellable background worker."""
        if not isinstance(request_text, str) or not request_text.strip() or len(request_text) > 8000:
            raise ValueError("Goal must contain 1..8000 characters")
        if autonomy_mode not in {"SUGGEST_ONLY", "APPROVED_PLAN", "LOW_RISK_AUTONOMY", "OFFLINE_AUTONOMY"}:
            raise ValueError("Unsupported autonomy mode")
        cycles = max(1, min(int(max_cycles), 5))
        budget = self._goal_budget(budget).to_dict()
        with self._jobs_lock:
            if len(self._jobs) >= 16:
                raise RuntimeError("Background goal queue is full; wait for a run to finish or cancel one")
        run_id, _ = self.orchestrator.tracer.start_run(
            user_goal=request_text.strip(), source="background_agent", autonomy_mode=autonomy_mode,
            budget=budget or {}, contract={"max_cycles": cycles},
        )
        self.orchestrator.tracer.update_run(
            run_id, state="QUEUED", summary="Goal accepted into the durable agent queue; execution is starting."
        )
        token = self.orchestrator.cancellations.create_token(run_id)

        def execute() -> None:
            try:
                with self.orchestrator._operation_lock:
                    self.run_goal(
                        request_text.strip(), autonomy_mode=autonomy_mode, max_cycles=cycles,
                        budget=budget, cancel_token=token, existing_run_id=run_id,
                    )
            finally:
                self.orchestrator.cancellations.release_token(token)
                with self._jobs_lock:
                    self._tokens.pop(run_id, None)
                    self._jobs.pop(run_id, None)

        worker = threading.Thread(target=execute, name=f"hinata-goal-{run_id[:8]}", daemon=True)
        with self._jobs_lock:
            self._tokens[run_id] = token
            self._jobs[run_id] = worker
        worker.start()
        return self.goal_status(run_id) or {"run_id": run_id, "state": "QUEUED"}

    def goal_status(self, run_id: str) -> dict[str, Any] | None:
        row = self.orchestrator.memory.database.fetch_one(
            "SELECT run_id, task_id, user_goal, autonomy_mode, state, summary, error_code, final_evidence_json, created_at, updated_at "
            "FROM agent_runs WHERE run_id = ?", (run_id,),
        )
        if row is None:
            return None
        try:
            final_evidence = json.loads(row.pop("final_evidence_json", "{}"))
        except (TypeError, json.JSONDecodeError):
            final_evidence = {}
        row["pending_gate"] = final_evidence.get("pending_gate", {}) if isinstance(final_evidence, dict) else {}
        row["evidence"] = final_evidence
        with self._jobs_lock:
            worker = self._jobs.get(run_id)
            row["worker_alive"] = bool(worker and worker.is_alive())
        return row

    def list_goal_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.orchestrator.memory.database.fetch_all(
            "SELECT run_id, task_id, user_goal, autonomy_mode, state, summary, error_code, final_evidence_json, created_at, updated_at "
            "FROM agent_runs ORDER BY rowid DESC LIMIT ?", (max(1, min(int(limit), 100)),),
        )
        with self._jobs_lock:
            for row in rows:
                try:
                    final_evidence = json.loads(row.pop("final_evidence_json", "{}"))
                except (TypeError, json.JSONDecodeError):
                    final_evidence = {}
                row["pending_gate"] = final_evidence.get("pending_gate", {}) if isinstance(final_evidence, dict) else {}
                worker = self._jobs.get(str(row["run_id"]))
                row["worker_alive"] = bool(worker and worker.is_alive())
        return rows

    def resume_goal(self, run_id: str, *, approved: bool) -> dict[str, Any]:
        if type(approved) is not bool:
            raise ValueError("Approval decision must be a boolean")
        row = self.orchestrator.memory.database.fetch_one(
            "SELECT run_id, task_id, user_goal, autonomy_mode, state, final_evidence_json, budget_json, contract_json "
            "FROM agent_runs WHERE run_id = ?", (run_id,),
        )
        if row is None:
            raise ValueError("Goal run does not exist")
        if row["state"] != "AWAITING_APPROVAL":
            raise ValueError("Only a goal currently awaiting approval can be resumed")
        try:
            evidence = json.loads(row.get("final_evidence_json") or "{}")
        except json.JSONDecodeError:
            evidence = {}
        gate = evidence.get("pending_gate", {}) if isinstance(evidence, dict) else {}
        if gate.get("kind") != "plan_approval" or not row.get("task_id"):
            raise ValueError("This run is not waiting on a resumable plan approval")
        task_id = str(row["task_id"])
        if not approved:
            self.orchestrator.tasks.cancel_pending(task_id)
            self.orchestrator.tracer.update_run(
                run_id, state="CANCELLED", summary="Owner declined the pending plan; no approved plan was executed.",
                final_evidence={"approval": "denied", "pending_gate": gate},
            )
            return {"run_id": run_id, "state": "CANCELLED", "executed": False}
        with self._jobs_lock:
            worker = self._jobs.get(run_id)
            if worker is not None and worker.is_alive():
                raise ValueError("Goal run already has an active worker")
        resume_budget = self._goal_budget(json.loads(row.get("budget_json") or "{}")).to_dict()
        resume_cycles = max(1, min(int(json.loads(row.get("contract_json") or "{}").get("max_cycles", 3)), 5))
        token = self.orchestrator.cancellations.create_token(run_id)
        self.orchestrator.tracer.update_run(
            run_id, state="QUEUED", summary="Owner approved the exact persisted plan; execution is resuming.",
            final_evidence={"approval": "approved", "pending_gate": gate},
        )

        def execute_approved_plan() -> None:
            try:
                with self.orchestrator._operation_lock:
                    self.run_goal(
                        str(row["user_goal"]), autonomy_mode=str(row["autonomy_mode"]),
                        task_id=task_id, cancel_token=token, skip_clarification=True,
                        existing_run_id=run_id, confirmed_plan=True, budget=resume_budget, max_cycles=resume_cycles,
                    )
            finally:
                self.orchestrator.cancellations.release_token(token)
                with self._jobs_lock:
                    self._tokens.pop(run_id, None)
                    self._jobs.pop(run_id, None)

        worker = threading.Thread(target=execute_approved_plan, name=f"hinata-goal-resume-{run_id[:8]}", daemon=True)
        with self._jobs_lock:
            self._tokens[run_id] = token
            self._jobs[run_id] = worker
        worker.start()
        return {"run_id": run_id, "state": "QUEUED", "approved": True, "task_id": task_id}

    def cancel_goal(self, run_id: str) -> dict[str, Any]:
        status = self.goal_status(run_id)
        if status is None:
            raise ValueError("Goal run does not exist")
        if status["state"] not in {"QUEUED", "PLANNING", "EXECUTING", "VERIFYING", "REPLANNING"}:
            raise ValueError("Goal run is not active; completed or approval-gated runs are left unchanged")
        if not self.orchestrator.cancellations.cancel_request(run_id, "Owner cancelled background goal"):
            raise ValueError("Goal worker is no longer active; inspect durable checkpoints before retrying")
        return {"run_id": run_id, "cancel_requested": True, "state": status["state"]}

    def stop(self, timeout: float = 5.0) -> bool:
        with self._jobs_lock:
            tokens = list(self._tokens.values())
            workers = list(self._jobs.values())
        for token in tokens:
            token.cancel("HINATA is shutting down")
        deadline = __import__("time").monotonic() + max(0.0, timeout)
        for worker in workers:
            worker.join(max(0.0, deadline - __import__("time").monotonic()))
        return not any(worker.is_alive() for worker in workers)

    @staticmethod
    def _step_actions(task: dict[str, Any]) -> tuple[ActionRequest, ...]:
        return tuple(
            ActionRequest(str(row["tool"]), json.loads(row.get("arguments_json") or "{}"))
            for row in task.get("steps", [])
        )

    def _restore_plan(self, task_id: str, *, allow_confirm: bool = False) -> Any:
        task = self.orchestrator.tasks.get(task_id)
        if task is None:
            raise ValueError("Persistent task does not exist")
        steps = []
        for row in task.get("steps", []):
            steps.append({
                "step_id": str(row["step_id"]),
                "tool": str(row["tool"]),
                "arguments": json.loads(row.get("arguments_json") or "{}"),
                "depends_on": json.loads(row.get("depends_on_json") or "[]"),
                "agent_id": str(row.get("agent_id") or "execution"),
                "explanation": str(row.get("explanation") or ""),
                "condition": str(row.get("condition") or ""),
            })
        return self.orchestrator.planner.validate(
            {"type": "plan", "objective": str(task["objective"]), "steps": steps},
            allow_confirm_tools=allow_confirm,
            user_request=str(task.get("user_request") or task["objective"]),
            autonomy_mode=str(task.get("autonomy_mode") or self.orchestrator.autonomy_mode),
        )

    def _can_auto_run(self, task: dict[str, Any], autonomy_mode: str) -> bool:
        if autonomy_mode not in {"LOW_RISK_AUTONOMY", "OFFLINE_AUTONOMY"}:
            return False
        for row in task.get("steps", []):
            tool = str(row.get("tool", ""))
            if tool not in PLAN_SAFE_TOOLS or self.orchestrator.permissions.level(tool).value != "safe":
                return False
            manifest = self.orchestrator.tool_registry.manifests().get(tool, {})
            if manifest.get("risk_tier") in {"medium", "high"}:
                return False
            if autonomy_mode == "OFFLINE_AUTONOMY" and manifest.get("requires_online"):
                return False
        return bool(task.get("steps"))

    def run_goal(
        self,
        request_text: str,
        *,
        autonomy_mode: str = "LOW_RISK_AUTONOMY",
        max_cycles: int = 3,
        task_id: str = "",
        budget: dict[str, Any] | None = None,
        cancel_token: CancellationToken | None = None,
        skip_clarification: bool = False,
        auto_compensate_on_failure: bool = False,
        use_model_critique: bool = False,
        existing_run_id: str = "",
        confirmed_plan: bool = False,
    ) -> GoalRunResult:
        run_id = f"goal-{uuid.uuid4().hex[:12]}"
        tracker = BudgetTracker(self._goal_budget(budget))
        token = cancel_token or self.orchestrator.cancellations.create_token(run_id)
        cycles_cap = max(1, min(int(max_cycles), 5))
        task_id_now = task_id
        root_id = task_id
        cycles: list[CycleRecord] = []
        last_acceptance: dict[str, Any] = {}
        if existing_run_id:
            started_run = existing_run_id
            self.orchestrator.tracer.update_run(
                started_run, state="PLANNING", task_id=task_id or None,
                summary="Planning and advancing the queued autonomous goal.",
            )
        else:
            started_run, _ = self.orchestrator.tracer.start_run(
                user_goal=request_text, source="agent", autonomy_mode=autonomy_mode,
                task_id=task_id or None, budget=tracker.budget.to_dict(),
            )

        try:
            if not request_text.strip() and not task_id:
                return GoalRunResult(started_run, "NEEDS_CLARIFICATION", False, "", "", "Goal is empty.", budget=tracker.snapshot())
            if not task_id and not skip_clarification:
                analysis = self.clarifier.analyze(
                    request_text, autonomy_mode=autonomy_mode,
                    permitted_workspaces=tuple(str(root) for root in self.orchestrator.files.roots),
                )
                if analysis.ambiguous:
                    questions = list(analysis.questions)
                    result = GoalRunResult(
                        started_run, "NEEDS_CLARIFICATION", False, "", "",
                        "Clarification is required before planning or executing this goal.",
                        clarification={"ambiguities": list(analysis.ambiguities), "questions": questions},
                        budget=tracker.snapshot(),
                    )
                    self.orchestrator.tracer.update_run(
                        started_run, state="CLARIFYING", summary=result.summary,
                        final_evidence={"clarification": result.clarification},
                    )
                    return result

            for cycle in range(1, cycles_cap + 1):
                token.check()
                tracker.record_iteration()
                self.orchestrator.tracer.update_run(
                    started_run, state="EXECUTING" if task_id_now else "PLANNING",
                    task_id=task_id_now or None,
                    summary=f"Advancing bounded goal cycle {cycle} of {cycles_cap}.",
                    usage=tracker.snapshot(),
                )
                if not task_id_now:
                    response = self.orchestrator.process(
                        "agent: " + request_text, source="text", autonomy_mode=autonomy_mode,
                        cancel_token=token, budget_tracker=tracker,
                    )
                    token.check()
                    task_id_now = str(response.data.get("task_id", ""))
                    root_id = root_id or task_id_now
                    if not task_id_now:
                        gated = response.needs_plan_confirmation or response.needs_confirmation or response.needs_pin
                        status = "AWAITING_APPROVAL" if gated else "FAILED"
                        gate: dict[str, Any] = {}
                        if response.needs_plan_confirmation:
                            gate = {"kind": "plan_approval"}
                        elif response.action is not None and gated:
                            if not response.needs_pin:
                                try:
                                    one_action_plan = self.orchestrator.planner.validate(
                                        {"type": "plan", "objective": request_text,
                                         "steps": [{"tool": response.action.tool,
                                                    "arguments": response.action.arguments}]},
                                        allow_confirm_tools=True, user_request=request_text,
                                        autonomy_mode=autonomy_mode,
                                    )
                                    task_id_now = self.orchestrator.tasks.create(
                                        one_action_plan, "agent", user_request=request_text,
                                        autonomy_mode=autonomy_mode,
                                    )
                                    root_id = root_id or task_id_now
                                    gate = {"kind": "plan_approval", "task_id": task_id_now}
                                except Exception:
                                    gate = {
                                        "kind": "action_confirmation", "tool": response.action.tool,
                                        "arguments": response.action.arguments, "needs_pin": response.needs_pin,
                                    }
                            else:
                                gate = {
                                    "kind": "action_confirmation", "tool": response.action.tool,
                                    "arguments": response.action.arguments, "needs_pin": True,
                                }
                        result = GoalRunResult(started_run, status, False, root_id, task_id_now, response.text,
                                               pending_gate=gate,
                                               budget=tracker.snapshot())
                        self.orchestrator.tracer.update_run(
                            started_run, state=status, task_id=task_id_now or None,
                            summary=response.text, final_evidence={"pending_gate": gate},
                        )
                        return result

                task = self.orchestrator.tasks.get(task_id_now) or {}
                state = str(task.get("state", ""))
                response = None
                # The ordinary assistant path may already have executed a fully read-only plan.
                if state == "AWAITING_APPROVAL":
                    if not self._can_auto_run(task, autonomy_mode) and not confirmed_plan:
                        result = GoalRunResult(
                            started_run, "AWAITING_APPROVAL", False, root_id, task_id_now,
                            "Plan is persisted and requires explicit human approval.", cycles=cycles,
                            budget=tracker.snapshot(), pending_gate={"kind": "plan_approval", "task_id": task_id_now},
                        )
                        self.orchestrator.tracer.update_run(
                            started_run, state="AWAITING_APPROVAL", task_id=task_id_now,
                            summary=result.summary, final_evidence={"pending_gate": result.pending_gate},
                        )
                        return result
                    plan = self._restore_plan(task_id_now, allow_confirm=confirmed_plan)
                    response = self.orchestrator.execute_plan(
                        list(plan.steps), source=str(task.get("source") or "text"),
                        task_id=task_id_now, plan_override=plan, cancel_token=token,
                        budget_tracker=tracker, confirmed_plan=confirmed_plan,
                    )
                    confirmed_plan = False
                    task = self.orchestrator.tasks.get(task_id_now) or {}
                    state = str(task.get("state", ""))

                if not task:
                    return GoalRunResult(started_run, "FAILED", False, root_id, task_id_now, "Task checkpoint disappeared.", budget=tracker.snapshot())

                try:
                    checks = json.loads(task.get("verification_json") or "[]")
                except (TypeError, json.JSONDecodeError):
                    checks = []
                actions = self._step_actions(task)
                if checks and state in {"VERIFYING", "FAILED", "COMPLETED", "SUCCEEDED"}:
                    self.orchestrator.tracer.update_run(
                        started_run, state="VERIFYING", task_id=task_id_now,
                        summary="Independently checking durable task evidence against the goal contract.",
                        usage=tracker.snapshot(),
                    )
                    contract = json.loads(task.get("contract_json") or "{}")
                    obs = {
                        i: json.loads(row.get("observation_json") or "{}")
                        for i, row in enumerate(task.get("steps", []), 1)
                    }
                    last_acceptance = self.acceptance_engine.evaluate(
                        contract=contract, steps=actions, step_checks=checks,
                        observations=obs, run_model_critique=use_model_critique,
                    )
                if state in {"COMPLETED", "SUCCEEDED"} or last_acceptance.get("accepted"):
                    if state == "VERIFYING":
                        self.orchestrator.tasks.complete_verified_objective(
                            task_id_now, method=str(last_acceptance.get("method", "objective_acceptance")),
                            evidence=last_acceptance,
                        )
                    cycles.append(CycleRecord(cycle, task_id_now, "COMPLETED", "Independent acceptance passed.", True))
                    result = GoalRunResult(
                        started_run, "VERIFIED_COMPLETE", True, root_id, task_id_now,
                        f"Goal independently verified in {len(cycles)} execution cycle(s).",
                        cycles=cycles, acceptance=last_acceptance, budget=tracker.snapshot(),
                    )
                    self.orchestrator.tracer.update_run(started_run, state="SUCCEEDED", task_id=task_id_now,
                                                         summary=result.summary, final_evidence=last_acceptance)
                    return result

                contradictions = [c for c in checks if c.get("status") == "contradicted"]
                unmet = list(last_acceptance.get("unmet_criteria", []))
                if state == "VERIFYING" and not contradictions and not unmet:
                    cycles.append(CycleRecord(cycle, task_id_now, "VERIFYING", "Independent checks remain unknown; human attestation required."))
                    result = GoalRunResult(
                        started_run, "VERIFYING_UNCONFIRMED", False, root_id, task_id_now,
                        "Execution finished, but independent evidence is insufficient for automatic completion.",
                        cycles=cycles, acceptance=last_acceptance, budget=tracker.snapshot(),
                        pending_gate={"kind": "human_attestation", "task_id": task_id_now},
                    )
                    self.orchestrator.tracer.update_run(started_run, state="VERIFYING", task_id=task_id_now, summary=result.summary)
                    return result

                diagnosis = response.text[:500] if response is not None else str(task.get("last_error") or state)
                cycles.append(CycleRecord(cycle, task_id_now, state or "UNKNOWN", diagnosis,
                                          contradictions=contradictions, unmet_criteria=unmet))
                if cycle >= cycles_cap or tracker.replans >= tracker.budget.max_replans:
                    break
                tracker.record_replan()
                self.orchestrator.tracer.update_run(
                    started_run, state="REPLANNING", task_id=task_id_now,
                    summary="Reviewer evidence did not meet the contract; preparing a bounded repair plan.",
                    usage=tracker.snapshot(),
                )
                try:
                    prior_attempts = list(actions)
                    failed_tool = next((str(row["tool"]) for row in task.get("steps", []) if row.get("state") == "FAILED"),
                                       actions[-1].tool if actions else "unknown")
                    revised = self.orchestrator.replanner.propose(
                        request_text or str(task.get("objective", "")), failed_tool, prior_attempts,
                        observation={"status": state, "message": diagnosis},
                    )
                    new_id = self.orchestrator.tasks.create(
                        revised, "agent", parent_id=task_id_now,
                        revision=int(task.get("revision", 0)) + 1,
                        user_request=request_text, autonomy_mode=autonomy_mode,
                    )
                    if not self._can_auto_run({"steps": [{"tool": step.tool} for step in revised.steps]}, autonomy_mode):
                        result = GoalRunResult(
                            started_run, "AWAITING_APPROVAL", False, root_id, new_id,
                            "A corrective plan was persisted and requires owner approval before execution.",
                            cycles=cycles, acceptance=last_acceptance,
                            pending_gate={"kind": "plan_approval", "task_id": new_id},
                            budget=tracker.snapshot(),
                        )
                        self.orchestrator.tracer.update_run(
                            started_run, state="AWAITING_APPROVAL", task_id=new_id,
                            summary=result.summary, final_evidence={"pending_gate": result.pending_gate},
                        )
                        return result
                    cycles[-1].replanned_to_task_id = new_id
                    task_id_now = new_id
                except Exception as exc:
                    cycles[-1].diagnosis += f" | Safe replan unavailable: {str(exc)[:180]}"
                    break

            compensation = {}
            if auto_compensate_on_failure and task_id_now:
                compensation = self.orchestrator.compensate_task(task_id_now)
            summary = cycles[-1].diagnosis if cycles else "Goal did not reach verified completion."
            result = GoalRunResult(started_run, "FAILED", False, root_id, task_id_now, summary,
                                   cycles=cycles, acceptance=last_acceptance, compensation=compensation,
                                   budget=tracker.snapshot())
            self.orchestrator.tracer.update_run(started_run, state="FAILED", task_id=task_id_now, summary=summary)
            return result
        except ClassifiedError as exc:
            cancelled = token.is_cancelled or exc.code == "ERR_CANCELLED"
            exhausted = any(marker in exc.code for marker in ("BUDGET", "DURATION_EXCEEDED", "ITERATION_"))
            state = "CANCELLED" if cancelled else "BUDGET_EXHAUSTED" if exhausted else "FAILED"
            summary = f"Autonomous goal stopped safely: {exc.code}: {str(exc)[:300]}"
            self.orchestrator.tracer.update_run(started_run, state="CANCELLED" if cancelled else "FAILED", summary=summary)
            return GoalRunResult(started_run, state, False, root_id, task_id_now, summary,
                                 cycles=cycles, budget=tracker.snapshot())
        except Exception as exc:
            cancelled = token.is_cancelled
            summary = f"Autonomous goal stopped safely: {type(exc).__name__}: {str(exc)[:300]}"
            state = "CANCELLED" if cancelled else "FAILED"
            self.orchestrator.tracer.update_run(started_run, state=state, summary=summary)
            return GoalRunResult(started_run, state, False, root_id, task_id_now, summary,
                                 cycles=cycles, budget=tracker.snapshot())
        finally:
            if cancel_token is None:
                self.orchestrator.cancellations.release_token(token)

    def run_specialist_goal(
        self,
        *,
        agent_id: str,
        objective: str,
        task_id: str = "",
        max_iterations: int = 3,
        cancel_token: CancellationToken | None = None,
    ) -> dict[str, Any]:
        root_id = task_id or f"specialist-{uuid.uuid4().hex[:12]}"
        token = cancel_token or self.orchestrator.cancellations.create_token(root_id)
        evidence_by_actions: list[dict[str, Any]] = []

        def authorized_runner(action: ActionRequest, assigned_agent_id: str) -> ActionResult:
            token.check()
            validated = self.orchestrator.validator.validate(action.tool, action.arguments)
            decision = self.orchestrator.permissions.check(
                validated, source="agent", speaker_match=None, speaker_required=False,
                confirmed=False, pin=None, agent_id=assigned_agent_id,
            )
            if not decision.allowed:
                return ActionResult.failure(validated.tool, decision.message, decision.status)
            response = self.orchestrator._execute(
                validated, source="agent", speaker_match=None, speaker_required=False,
                confirmed=False, pin=None, task_id=root_id, agent_id=assigned_agent_id,
                cancel_token=token, delegated=True,
            )
            evidence_by_actions.append(dict(response.data))
            return ActionResult(validated.tool, response.success, response.text, response.data, response.status)

        def reviewer_handoff(actions: list[ActionRequest], evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
            mapped = {idx: item for idx, item in enumerate(evidence, 1)}
            return [asdict(check) for check in self.orchestrator.reviewer.review(tuple(actions), evidence=mapped)]

        try:
            memories = self.orchestrator.memory.retrieve_experience_for_goal(objective, limit=4)
            report = self.orchestrator.agent_registry.delegate_iterative_subtask(
                agent_id=agent_id, root_task_id=root_id, objective=objective,
                authorized_runner=authorized_runner, memories=memories,
                max_iterations=max_iterations, reviewer_callback=reviewer_handoff,
                parent_budget=BudgetTracker(self.orchestrator.default_budget), cancel_token=token,
            )
            return asdict(report)
        finally:
            if cancel_token is None:
                self.orchestrator.cancellations.release_token(token)
