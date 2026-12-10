from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hinata.agents.runtime import IterativeStepDecision
from hinata.core.providers import ModelRouter
from hinata.core.types import ActionRequest, ActionResult, AssistantResponse
from tests.helpers import make_assistant


class AgentRuntimeV2IntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.assistant = make_assistant(self.temp.name)
        self.addCleanup(self.assistant.close)
        self.orchestrator = self.assistant.orchestrator

    def _specialist_runner(self, action: ActionRequest, agent_id: str) -> ActionResult:
        response = self.orchestrator._execute(
            action, source="agent", speaker_match=None, speaker_required=False,
            confirmed=False, pin=None, agent_id=agent_id, delegated=True,
        )
        return ActionResult(action.tool, response.success, response.text, response.data, response.status)

    def test_closed_loop_runs_persisted_safe_goal_and_independently_accepts(self) -> None:
        objective = "create folder Documents/runtime-v2-goal"
        plan = self.orchestrator.planner.validate(
            {
                "type": "plan",
                "objective": objective,
                "steps": [{"tool": "create_folder", "arguments": {"path": "Documents/runtime-v2-goal"}}],
            },
            user_request=objective,
            autonomy_mode="LOW_RISK_AUTONOMY",
        )
        task_id = self.orchestrator.tasks.create(
            plan, "text", user_request=objective, autonomy_mode="LOW_RISK_AUTONOMY"
        )
        with patch.object(
            self.orchestrator,
            "process",
            return_value=AssistantResponse("Plan persisted", True, "completed", data={"task_id": task_id}),
        ):
            result = self.orchestrator.run_autonomous_goal(
                objective, autonomy_mode="LOW_RISK_AUTONOMY", skip_clarification=True
            )
        self.assertEqual(result.status, "VERIFIED_COMPLETE")
        self.assertTrue(result.accepted)
        saved = self.orchestrator.tasks.get(task_id)
        self.assertEqual(saved["state"], "COMPLETED")
        self.assertIn(saved["verification_method"], {"folder_postcondition", "objective_acceptance"})

    def test_background_goal_cancellation_is_cooperative_and_persisted(self) -> None:
        import threading
        started = threading.Event()
        release = threading.Event()

        def slow_process(*_args, **_kwargs):
            started.set()
            release.wait(2.0)
            return AssistantResponse("Cancelled before execution", False, "cancelled")

        with patch.object(self.orchestrator, "process", side_effect=slow_process):
            run = self.orchestrator.start_autonomous_goal("create folder Documents/cancelled-goal")
            run_id = run["run_id"]
            self.assertTrue(started.wait(2.0))
            result = self.orchestrator.cancel_autonomous_goal(run_id)
            self.assertTrue(result["cancel_requested"])
            release.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                status = self.orchestrator.autonomous_goal_status(run_id)
                if status and status["state"] == "CANCELLED":
                    break
                time.sleep(0.01)
        self.assertEqual(status["state"], "CANCELLED")
        self.assertFalse((Path(self.temp.name) / "Documents" / "cancelled-goal").exists())

    def test_background_goal_persists_approval_and_resumes_only_after_owner_approval(self) -> None:
        objective = "create folder Documents/background-approval"
        plan = self.orchestrator.planner.validate(
            {"type": "plan", "objective": objective,
             "steps": [{"tool": "create_folder", "arguments": {"path": "Documents/background-approval"}}]},
            user_request=objective, autonomy_mode="APPROVED_PLAN",
        )
        task_id = self.orchestrator.tasks.create(
            plan, "text", user_request=objective, autonomy_mode="APPROVED_PLAN"
        )
        entered_process = __import__("threading").Event()

        def process(*_args, **_kwargs):
            entered_process.set()
            return AssistantResponse("Plan persisted", True, "completed", data={"task_id": task_id})

        with patch.object(self.orchestrator, "process", side_effect=process):
            run = self.orchestrator.start_autonomous_goal(
                objective, autonomy_mode="APPROVED_PLAN", max_cycles=2
            )
            run_id = run["run_id"]
            self.assertTrue(entered_process.wait(2.0))
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                status = self.orchestrator.autonomous_goal_status(run_id)
                if status and status["state"] == "AWAITING_APPROVAL":
                    break
                time.sleep(0.01)
            self.assertEqual(status["state"], "AWAITING_APPROVAL")
            self.assertEqual(status["pending_gate"]["kind"], "plan_approval")
            self.assertFalse((Path(self.temp.name) / "Documents" / "background-approval").exists())
            self.orchestrator.resume_autonomous_goal(run_id, approved=True)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                status = self.orchestrator.autonomous_goal_status(run_id)
                if status and status["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                    break
                time.sleep(0.01)
        self.assertEqual(status["state"], "SUCCEEDED")
        self.assertTrue((Path(self.temp.name) / "Documents" / "background-approval").is_dir())
        self.assertEqual(self.orchestrator.autonomous_goal_status(run_id)["task_id"], task_id)

    def test_interrupted_background_run_is_marked_and_never_replayed(self) -> None:
        run_id, _ = self.orchestrator.tracer.start_run(
            user_goal="create folder Documents/interrupted", source="test",
        )
        self.orchestrator.tracer.update_run(run_id, state="EXECUTING", summary="worker was active")
        recovered = self.orchestrator.tracer.recover_interrupted_runs()
        self.assertIn(run_id, recovered)
        status = self.orchestrator.autonomous_goal_status(run_id)
        self.assertEqual(status["state"], "INTERRUPTED")
        self.assertEqual(status["error_code"], "ERR_PROCESS_INTERRUPTED")
        self.assertFalse((Path(self.temp.name) / "Documents" / "interrupted").exists())

    def test_closed_loop_diagnoses_failure_replans_and_retries(self) -> None:
        objective = "create folder Documents/runtime-v2-retry"
        failed_plan = self.orchestrator.planner.validate(
            {"type": "plan", "objective": objective,
             "steps": [{"tool": "run_linter", "arguments": {"workspace": ""}}]},
            user_request=objective, autonomy_mode="LOW_RISK_AUTONOMY",
        )
        failed_id = self.orchestrator.tasks.create(
            failed_plan, "agent", user_request=objective, autonomy_mode="LOW_RISK_AUTONOMY"
        )
        self.assistant.database.execute(
            "UPDATE agent_tasks SET state='FAILED' WHERE id=?", (failed_id,)
        )
        self.assistant.database.execute(
            "UPDATE agent_task_steps SET state='FAILED', evidence='linter unavailable' WHERE task_id=?",
            (failed_id,),
        )
        recovery_plan = self.orchestrator.planner.validate(
            {"type": "plan", "objective": objective,
             "steps": [{"tool": "create_folder", "arguments": {"path": "Documents/runtime-v2-retry"}}]},
            user_request=objective, autonomy_mode="LOW_RISK_AUTONOMY",
        )
        with patch.object(self.orchestrator.replanner, "propose", return_value=recovery_plan) as propose:
            result = self.orchestrator.run_autonomous_goal(
                objective, task_id=failed_id, skip_clarification=True,
                autonomy_mode="LOW_RISK_AUTONOMY", max_cycles=2,
            )
        self.assertTrue(propose.called)
        self.assertEqual(result.status, "VERIFIED_COMPLETE")
        self.assertEqual(len(result.cycles), 2)
        self.assertEqual(result.cycles[0].replanned_to_task_id, result.final_task_id)
        self.assertTrue((Path(self.temp.name) / "Documents" / "runtime-v2-retry").is_dir())

    def test_iterative_executor_validates_model_proposals_before_the_registry_sees_them(self) -> None:
        executor = self.orchestrator.agent_executor
        manifest = self.orchestrator.agent_registry.get("testing")
        valid = {
            "status": "PROPOSE_ACTIONS",
            "summary": "Run structural verification",
            "diagnosis": "The requested path is present",
            "proposed_actions": [{
                "tool": "polyglot_verify",
                "arguments": {"path": "Documents/demo.py"},
            }],
            "evidence": ["The user requested a code check"],
            "limitations": [],
        }
        with patch.object(executor.llm, "complete", return_value=json.dumps(valid)):
            decision = executor.plan_iteration(
                manifest=manifest,
                objective="Verify Documents/demo.py",
                iteration=1,
                max_iterations=3,
                observations=[],
            )
        self.assertEqual(decision.status, "PROPOSE_ACTIONS")
        self.assertEqual(decision.proposed_actions, valid["proposed_actions"])

        invalid = {**valid, "proposed_actions": [{"tool": "clear_memory", "arguments": {}}]}
        with patch.object(executor.llm, "complete", return_value=json.dumps(invalid)):
            rejected = executor.plan_iteration(
                manifest=manifest,
                objective="Verify Documents/demo.py",
                iteration=1,
                max_iterations=3,
                observations=[],
            )
        self.assertEqual(rejected.status, "FAILED")
        self.assertIn("outside the specialist allowlist", rejected.summary)

        contradictory = {**valid, "status": "COMPLETE"}
        with patch.object(executor.llm, "complete", return_value=json.dumps(contradictory)):
            rejected_completion = executor.plan_iteration(
                manifest=manifest,
                objective="Verify Documents/demo.py",
                iteration=1,
                max_iterations=3,
                observations=[],
            )
        self.assertEqual(rejected_completion.status, "FAILED")
        self.assertIn("cannot include proposed actions", rejected_completion.summary)

    def test_iterative_completion_is_allowed_without_remaining_tool_calls(self) -> None:
        executor = self.orchestrator.agent_executor
        manifest = self.orchestrator.agent_registry.get("testing")
        response = {
            "status": "COMPLETE",
            "summary": "All requested checks are already evidenced",
            "diagnosis": "No further tool call is needed",
            "proposed_actions": [],
            "evidence": ["Recorded checks are complete"],
            "limitations": [],
        }
        with patch.object(executor.llm, "complete", return_value=json.dumps(response)):
            decision = executor.plan_iteration(
                manifest=manifest,
                objective="Summarize the verified checks",
                iteration=2,
                max_iterations=3,
                observations=[{"tool": "polyglot_verify", "ok": True}],
                remaining_tool_calls=0,
            )
        self.assertEqual(decision.status, "COMPLETE")
        self.assertEqual(decision.proposed_actions, [])

    def test_resource_lock_contention_identifies_current_holder(self) -> None:
        locks = self.orchestrator.agent_registry.locks
        self.assertTrue(locks.acquire("workspace:demo", "agent-1"))
        self.assertFalse(locks.acquire("WORKSPACE:DEMO", "agent-2"))
        self.assertEqual(locks.holder("workspace:demo"), "agent-1")
        locks.release("workspace:demo", "agent-1")
        self.assertEqual(locks.holder("workspace:demo"), "")

    def test_agent_runtime_wrapper_forwards_explicit_plan_approval(self) -> None:
        with patch.object(
            self.orchestrator,
            "execute_plan",
            return_value=AssistantResponse("executed", True, "completed"),
        ) as execute:
            result = self.assistant.execute_plan([], confirmed_plan=True)
        self.assertTrue(result.success)
        self.assertTrue(execute.call_args.kwargs["confirmed_plan"])

    def test_specialist_iterations_persist_and_reviewer_rejection_requests_repair(self) -> None:
        project = Path(self.temp.name) / "Documents" / "specialist-project"
        project.mkdir()
        (project / "main.py").write_text("print('ok')\n", encoding="utf-8")
        sequence = [
            IterativeStepDecision(
                status="PROPOSE_ACTIONS", summary="Inspect project", diagnosis="Run structural checks",
                proposed_actions=[{"tool": "polyglot_verify", "arguments": {"path": str(project)}}],
                evidence=["project path available"], limitations=[],
            ),
            IterativeStepDecision(
                status="COMPLETE", summary="Review candidate", diagnosis="Await reviewer",
                proposed_actions=[], evidence=["candidate checked"], limitations=[],
            ),
            IterativeStepDecision(
                status="COMPLETE", summary="Repair accepted candidate", diagnosis="Reviewer accepted repaired result",
                proposed_actions=[], evidence=["repair verified"], limitations=[],
            ),
        ]
        review_count = 0

        def plan_iteration(**_kwargs):
            return sequence.pop(0)

        def review(actions, evidence):
            nonlocal review_count
            review_count += 1
            status = "contradicted" if review_count == 1 else "verified"
            return [{"step": 1, "tool": actions[0].tool, "status": status,
                     "detail": "Reviewer requested a repair" if status == "contradicted" else "Independent check passed"}]

        with patch.object(self.orchestrator.agent_executor, "plan_iteration", side_effect=plan_iteration):
            report = self.orchestrator.agent_registry.delegate_iterative_subtask(
                agent_id="testing", root_task_id="integration-root", objective="verify the project",
                authorized_runner=lambda action, agent_id: self._specialist_runner(action, agent_id),
                max_iterations=3, reviewer_callback=review,
            )
        self.assertTrue(report.success, report.summary)
        self.assertTrue(report.evidence)
        self.assertTrue(all(isinstance(item, dict) for item in report.evidence))
        self.assertTrue(any(item.get("trust_label") == "untrusted_content" for item in report.evidence))
        self.assertGreaterEqual(review_count, 2)
        saved_iterations = self.orchestrator.agent_registry.iterations_for_task("integration-root")
        self.assertTrue(saved_iterations)
        self.assertTrue(any("reviewer_rejection" in json.dumps(row) for row in saved_iterations))

    def test_compensation_restores_preimage_and_refuses_drift(self) -> None:
        for suffix, mutate, expected in [("restore", False, "COMPENSATED"), ("drift", True, "DRIFT_DETECTED")]:
            target = f"Documents/{suffix}.txt"
            objective = f"write {suffix} file"
            plan = self.orchestrator.planner.validate(
                {"type": "plan", "objective": objective,
                 "steps": [{"tool": "write_text_file", "arguments": {"path": target, "content": "new"}}]},
                user_request=objective, allow_confirm_tools=True,
            )
            tid = self.orchestrator.tasks.create(plan, "text", user_request=objective)
            action = ActionRequest("write_text_file", {"path": target, "content": "new"})
            self.orchestrator.compensations.capture_preimage(
                task_id=tid, ordinal=1, step_id="step_1", action=action
            )
            path = self.assistant.files.resolve(target, must_exist=False)
            path.write_text("new", encoding="utf-8")
            self.orchestrator.compensations.record_postimage(task_id=tid, ordinal=1, action=action)
            if mutate:
                path.write_text("owner edit", encoding="utf-8")
            self.assistant.database.execute(
                "UPDATE agent_task_steps SET state='COMPLETED' WHERE task_id=? AND ordinal=1", (tid,)
            )
            report = self.orchestrator.compensate_task(tid)
            self.assertEqual(report["steps"][0]["status"], expected)
            if not mutate:
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_text(encoding="utf-8"), "owner edit")

    def test_dependency_wait_resolves_without_replaying_work(self) -> None:
        def make_task(name: str) -> str:
            plan = self.orchestrator.planner.validate(
                {"type": "plan", "objective": name,
                 "steps": [{"tool": "system_info", "arguments": {}}]}, user_request=name
            )
            return self.orchestrator.tasks.create(plan, "text", user_request=name)

        upstream, downstream = make_task("upstream"), make_task("downstream")
        self.assistant.database.execute("UPDATE agent_tasks SET state='READY' WHERE id IN (?, ?)", (upstream, downstream))
        self.orchestrator.tasks.add_dependency_wait(downstream, depends_on_task_id=upstream)
        self.assertEqual(self.orchestrator.tasks.get(downstream)["state"], "WAITING_FOR_DEPENDENCY")
        self.assistant.database.execute("UPDATE agent_tasks SET state='COMPLETED' WHERE id=?", (upstream,))
        self.assertEqual(self.orchestrator.tasks.resolve_dependency_waits(upstream), [downstream])
        self.assertEqual(self.orchestrator.tasks.get(downstream)["state"], "READY")

    def test_watch_trigger_fires_on_change_and_is_bounded(self) -> None:
        watch_dir = Path(self.temp.name) / "Documents" / "watched"
        watch_dir.mkdir()
        trigger_id = self.orchestrator.register_watch_trigger(
            title="Watch project", watch_path=str(watch_dir), request_text="review changed files",
            autonomy_mode="SUGGEST_ONLY", cooldown_seconds=5, max_fires=1,
        )
        (watch_dir / "new.txt").write_text("changed", encoding="utf-8")
        fired = self.orchestrator.task_scheduler.poll_watch_triggers(
            files=self.assistant.files,
            runner=lambda payload: {"status": "AWAITING_APPROVAL", "task_id": "task-watch"},
        )
        self.assertEqual(fired[0]["trigger_id"], trigger_id)
        self.assertEqual(self.orchestrator.task_scheduler.list_watch_triggers(active_only=True), [])

    def test_signed_checkpoint_and_runtime_snapshot_include_operational_surfaces(self) -> None:
        checkpoint = self.orchestrator.create_signed_audit_checkpoint()
        self.assertTrue(self.orchestrator.verify_signed_audit_checkpoint(checkpoint)["valid"])
        snapshot = self.orchestrator.runtime_observability_snapshot()
        self.assertIn("dependency_waits", snapshot)
        self.assertIn("specialist_iterations", snapshot)
        self.assertIn("project_releases", snapshot)
        self.assertIn("benchmarks", snapshot)

    def test_persisted_benchmarks_rank_unpinned_local_models(self) -> None:
        store = self.orchestrator.benchmark_store
        store.record(model_name="model-slow", role="chat", warm_latency_ms=1800, tokens_per_second=2)
        store.record(model_name="model-fast", role="chat", warm_latency_ms=50, tokens_per_second=30)
        router = ModelRouter("", "", benchmark_store=store)
        chosen = router.resolve("chat", ["model-slow", "model-fast"])
        self.assertEqual(chosen.resolved_model, "model-fast")
        self.assertGreater(chosen.benchmark_score, 0)

    def test_opt_in_background_watch_fires_without_manual_poll(self) -> None:
        import threading
        watch_dir = Path(self.temp.name) / "Documents" / "background-watch"
        watch_dir.mkdir()
        self.orchestrator.register_watch_trigger(
            title="Background watcher", watch_path=str(watch_dir), request_text="inspect changed files",
            max_fires=1, cooldown_seconds=5,
        )
        started = threading.Event()
        observed = []

        def runner(payload):
            observed.append(payload["request_text"])
            started.set()
            return {"status": "AWAITING_APPROVAL", "task_id": "background-watch-task"}

        scheduler = self.orchestrator.task_scheduler
        scheduler.start_watch_background(files=self.orchestrator.files, runner=runner, poll_seconds=1)
        self.addCleanup(scheduler.stop_watch_background)
        (watch_dir / "change.txt").write_text("new", encoding="utf-8")
        self.assertTrue(started.wait(3.0))
        scheduler.stop_watch_background()
        self.assertEqual(observed, ["inspect changed files"])

    def test_project_factory_iterate_package_verify_and_staging_deploy(self) -> None:
        project = Path(self.temp.name) / "Documents" / "release-project"
        project.mkdir()
        (project / "main.py").write_text("def main():\n    return 7\n", encoding="utf-8")
        repaired = self.orchestrator.project_factory.iterate_project(
            path=str(project), patches=[{"relative_path": "main.py", "content": "def main():\n    return 7\n"}],
            max_rounds=1,
        )
        self.assertTrue(repaired["verified"])
        package = self.orchestrator.project_factory.package_project(path=str(project), version="1.2.3")
        self.assertEqual(package["signature_scheme"], "ed25519-openssl-v1")
        manifest_path = Path(package["manifest_path"])
        original_manifest_text = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(original_manifest_text)
        self.assertEqual(len(manifest["public_key"]), 44)
        verified = self.orchestrator.project_factory.verify_release(manifest_path=package["manifest_path"])
        self.assertTrue(verified["verified"])
        pinned = self.orchestrator.project_factory.verify_release(
            manifest_path=package["manifest_path"], trusted_public_key=package["public_key"]
        )
        self.assertTrue(pinned["verified"])
        original_public_key = manifest["public_key"]
        replacement_prefix = "A" if not original_public_key.startswith("A") else "B"
        manifest["public_key"] = replacement_prefix + original_public_key[1:]
        self.assertNotEqual(manifest["public_key"], original_public_key)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertFalse(self.orchestrator.project_factory.verify_release(
            manifest_path=package["manifest_path"]
        )["verified"])
        manifest_path.write_text(original_manifest_text, encoding="utf-8")
        deployed = self.orchestrator.project_factory.deploy_project(
            manifest_path=package["manifest_path"],
            staging_dir=str(Path(self.temp.name) / "Documents" / "staging"),
        )
        self.assertTrue(deployed["deployed"])

    def test_pinned_ssh_staging_verifies_digest_and_atomically_activates(self) -> None:
        factory = self.orchestrator.project_factory
        archive = Path(self.temp.name) / "release.tar.gz"
        archive.write_bytes(b"verified archive")
        known_hosts = Path(self.temp.name) / "known_hosts"
        known_hosts.write_text("staging.example.com ssh-ed25519 AAAA-test\n", encoding="utf-8")
        digest = __import__("hashlib").sha256(archive.read_bytes()).hexdigest()
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            output = ""
            if command[0].endswith("ssh"):
                remote_command = command[-1]
                if "sha256sum" in remote_command:
                    output = digest + "  archive.tar.gz\n"
                elif "__HINATA_NO_CURRENT__" in remote_command:
                    output = "__HINATA_NO_CURRENT__\n"
                elif "curl " in remote_command:
                    output = "200"
            return __import__("unittest.mock", fromlist=["Mock"]).Mock(returncode=0, stdout=output)

        with (
            patch.object(factory, "verify_release", return_value={
                "verified": True, "version": "1.2.3", "project_name": "sample",
                "archive_path": str(archive), "archive_sha256": digest,
            }),
            patch("hinata.agents.project_factory.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("hinata.agents.project_factory.subprocess.run", side_effect=run),
        ):
            result = factory.deploy_project_ssh(
                manifest_path="unused.json", ssh_host="staging.example.com", ssh_user="deploy",
                remote_dir="/srv/hinata", known_hosts_path=str(known_hosts), ssh_port=2222,
                health_check_url="https://staging.example.com/health",
            )
        self.assertTrue(result["deployed"])
        self.assertTrue(result["remote_digest_verified"])
        self.assertTrue(result["smoke_verified"])
        self.assertEqual(result["health_check_status"], "200")
        self.assertTrue(any("mv -Tf" in command[-1] for command in calls if command[0].endswith("ssh")))
        self.assertTrue(any("curl " in command[-1] for command in calls if command[0].endswith("ssh")))
        self.assertTrue(any(any("StrictHostKeyChecking=yes" in str(arg) for arg in command) for command in calls))

    def test_pinned_ssh_health_failure_restores_previous_release_pointer(self) -> None:
        factory = self.orchestrator.project_factory
        archive = Path(self.temp.name) / "release.tar.gz"
        archive.write_bytes(b"verified archive")
        known_hosts = Path(self.temp.name) / "known_hosts"
        known_hosts.write_text("staging.example.com ssh-ed25519 AAAA-test\n", encoding="utf-8")
        digest = __import__("hashlib").sha256(archive.read_bytes()).hexdigest()
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            output = ""
            status = 0
            if command[0].endswith("ssh"):
                remote_command = command[-1]
                if "sha256sum" in remote_command:
                    output = digest + "  archive.tar.gz\n"
                elif "readlink -- /srv/hinata/current" in remote_command and "if [ -L" in remote_command:
                    output = "/srv/hinata/slots/previous\n"
                elif "curl " in remote_command:
                    status = 22
            return __import__("unittest.mock", fromlist=["Mock"]).Mock(returncode=status, stdout=output)

        with (
            patch.object(factory, "verify_release", return_value={
                "verified": True, "version": "1.2.3", "project_name": "sample",
                "archive_path": str(archive), "archive_sha256": digest,
            }),
            patch("hinata.agents.project_factory.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("hinata.agents.project_factory.subprocess.run", side_effect=run),
        ):
            with self.assertRaisesRegex(RuntimeError, "previous release pointer was restored"):
                factory.deploy_project_ssh(
                    manifest_path="unused.json", ssh_host="staging.example.com", ssh_user="deploy",
                    remote_dir="/srv/hinata", known_hosts_path=str(known_hosts),
                    health_check_url="https://staging.example.com/health", ssh_port=2222,
                )
        rollback_commands = [command[-1] for command in calls if command[0].endswith("ssh") and "current.rollback" in command[-1]]
        self.assertEqual(len(rollback_commands), 1)
        self.assertIn("/srv/hinata/slots/previous", rollback_commands[0])
        self.assertIn("mv -Tf", rollback_commands[0])

    def test_project_factory_repairs_failure_then_reverifies(self) -> None:
        project = Path(self.temp.name) / "Documents" / "iterative-repair"
        project.mkdir()
        source = project / "app.py"
        source.write_text("def broken(:\n", encoding="utf-8")
        with patch.object(
            self.orchestrator.project_factory,
            "_propose_repair_patches",
            return_value=("Fixed invalid function syntax", [
                {"relative_path": "app.py", "content": "def main():\n    return 3\n"}
            ]),
        ) as repair:
            result = self.orchestrator.project_factory.iterate_project(
                path=str(project), goal="make app.py valid", max_rounds=2
            )
        self.assertTrue(repair.called)
        self.assertTrue(result["verified"])
        self.assertGreaterEqual(len(result["rounds"]), 2)
        self.assertIn("return 3", source.read_text(encoding="utf-8"))

    def test_unverified_project_patch_rolls_back(self) -> None:
        project = Path(self.temp.name) / "Documents" / "rollback-project"
        project.mkdir()
        target = project / "app.py"
        target.write_text("print('original')\n", encoding="utf-8")
        result = self.orchestrator.project_factory.iterate_project(
            path=str(project),
            patches=[{"relative_path": "app.py", "content": "def broken(:\n"}],
            max_rounds=1,
        )
        self.assertFalse(result["verified"])
        self.assertTrue(result["rolled_back_unverified_repairs"])
        self.assertEqual(target.read_text(encoding="utf-8"), "print('original')\n")


if __name__ == "__main__":
    unittest.main()
