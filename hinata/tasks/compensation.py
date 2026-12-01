"""Pre-image capture and drift-checked reversible compensation for durable tasks.

Safety invariants:
- Never rolls back a step whose outcome is ``UNKNOWN_OUTCOME``.
- Never deletes or overwrites a file whose current SHA-256 differs from the
  recorded ``postimage`` (protecting concurrent owner edits after the step ran).
- Executes compensations in strict reverse ordinal order (last applied -> first).
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from hinata.automation.app_control import AutomationError
from hinata.automation.file_manager import FileManager
from hinata.core.types import ActionRequest
from hinata.database.database import Database

MAX_INLINE_BACKUP_BYTES = 262_144  # 256 KiB inline pre-image ceiling


class CompensationManager:
    """Manages pre-image snapshots and drift-safe rollback for reversible local steps."""

    REVERSIBLE_TOOLS = frozenset(
        {"create_folder", "write_text_file", "copy_file", "archive_files", "workspace_apply_patch"}
    )

    def __init__(
        self,
        database: Database,
        files: FileManager,
        workspace_manager: Any | None = None,
    ) -> None:
        self.database = database
        self.files = files
        self.workspaces = workspace_manager
        self.database.ensure_migrated()

    def capture_preimage(
        self,
        *,
        task_id: str,
        ordinal: int,
        step_id: str,
        action: ActionRequest,
    ) -> str | None:
        if action.tool not in self.REVERSIBLE_TOOLS:
            return None

        preimage: dict[str, Any] = {"reversible": False}
        comp_tool = ""
        try:
            if action.tool == "create_folder":
                target = self.files.resolve(action.arguments["path"], must_exist=False)
                preimage = {
                    "reversible": not target.exists(),
                    "target": str(target),
                    "existed": target.exists(),
                }
                comp_tool = "remove_created_empty_folder"
            elif action.tool in {"write_text_file", "copy_file", "archive_files"}:
                key = (
                    "path"
                    if action.tool == "write_text_file"
                    else ("destination" if action.tool == "copy_file" else "archive_path")
                )
                target = self.files.resolve(action.arguments[key], must_exist=False)
                if not target.exists():
                    preimage = {"reversible": True, "target": str(target), "existed": False}
                    comp_tool = "delete_created_file"
                elif target.is_file():
                    raw = self.files._safe_read_bytes(target, MAX_INLINE_BACKUP_BYTES + 1)
                    if len(raw) <= MAX_INLINE_BACKUP_BYTES:
                        preimage = {
                            "reversible": True,
                            "target": str(target),
                            "existed": True,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "backup_b64": base64.b64encode(raw).decode("ascii"),
                        }
                        comp_tool = "restore_file_bytes"
                    else:
                        preimage = {
                            "reversible": False,
                            "target": str(target),
                            "existed": True,
                            "reason": "Existing file exceeds inline backup limit",
                        }
            elif action.tool == "workspace_apply_patch":
                patch_id = str(action.arguments.get("patch_id", ""))
                preimage = {"reversible": bool(patch_id), "patch_id": patch_id}
                comp_tool = "workspace_revert_patch"
        except (AutomationError, OSError) as exc:
            preimage = {"reversible": False, "reason": str(exc)[:200]}

        comp_id = uuid.uuid4().hex[:16]
        self.database.execute(
            """INSERT INTO task_compensations(
                compensation_id, task_id, ordinal, step_id, tool, compensation_tool,
                preimage_json, state
            ) VALUES(?, ?, ?, ?, ?, ?, ?, 'PREIMAGE_CAPTURED')
            ON CONFLICT(task_id, ordinal) DO UPDATE SET
                preimage_json=excluded.preimage_json,
                compensation_tool=excluded.compensation_tool,
                state='PREIMAGE_CAPTURED',
                updated_at=datetime('now')""",
            (
                comp_id,
                task_id,
                ordinal,
                step_id,
                action.tool,
                comp_tool,
                json.dumps(preimage, ensure_ascii=True),
            ),
        )
        return comp_id

    def record_postimage(
        self,
        *,
        task_id: str,
        ordinal: int,
        action: ActionRequest,
    ) -> None:
        if action.tool not in self.REVERSIBLE_TOOLS:
            return
        postimage: dict[str, Any] = {}
        try:
            if action.tool == "create_folder":
                target = self.files.resolve(action.arguments["path"], must_exist=False)
                postimage = {"exists": target.is_dir(), "target": str(target)}
            elif action.tool in {"write_text_file", "copy_file", "archive_files"}:
                key = (
                    "path"
                    if action.tool == "write_text_file"
                    else ("destination" if action.tool == "copy_file" else "archive_path")
                )
                target = self.files.resolve(action.arguments[key], must_exist=False)
                if target.is_file():
                    digest = self.files.file_digest(str(target))["sha256"]
                    postimage = {"exists": True, "target": str(target), "sha256": digest}
            elif action.tool == "workspace_apply_patch":
                postimage = {"patch_id": str(action.arguments.get("patch_id", "")), "applied": True}
        except (AutomationError, OSError) as exc:
            postimage = {"error": str(exc)[:200]}

        self.database.execute(
            """UPDATE task_compensations
               SET postimage_json = ?, state = 'READY_TO_COMPENSATE', updated_at = datetime('now')
               WHERE task_id = ? AND ordinal = ?""",
            (json.dumps(postimage, ensure_ascii=True), task_id, ordinal),
        )

    def list_for_task(self, task_id: str) -> list[dict[str, Any]]:
        return self.database.fetch_all(
            "SELECT * FROM task_compensations WHERE task_id = ? ORDER BY ordinal ASC",
            (task_id,),
        )

    def compensate_task(self, task_id: str) -> dict[str, Any]:
        """Roll back reversible completed steps in reverse order with strict drift verification."""
        task = self.database.fetch_one("SELECT state FROM agent_tasks WHERE id = ?", (task_id,))
        if task is None:
            raise ValueError(f"Task '{task_id}' not found")
        if str(task["state"]) == "UNKNOWN_OUTCOME":
            return {
                "task_id": task_id,
                "compensated": False,
                "status": "REFUSED_UNKNOWN_OUTCOME",
                "steps": [],
                "detail": "Tasks in UNKNOWN_OUTCOME require manual reconciliation before rollback.",
            }

        step_rows = {
            int(r["ordinal"]): str(r["state"])
            for r in self.database.fetch_all(
                "SELECT ordinal, state FROM agent_task_steps WHERE task_id = ?", (task_id,)
            )
        }
        rows = self.database.fetch_all(
            "SELECT * FROM task_compensations WHERE task_id = ? ORDER BY ordinal DESC",
            (task_id,),
        )
        results: list[dict[str, Any]] = []
        all_clean = True

        for row in rows:
            ordinal = int(row["ordinal"])
            step_state = step_rows.get(ordinal, "")
            if step_state == "UNKNOWN_OUTCOME":
                all_clean = False
                results.append({"ordinal": ordinal, "status": "SKIPPED_UNKNOWN_OUTCOME", "detail": "Step outcome uncertain"})
                continue
            if str(row["state"]) != "READY_TO_COMPENSATE":
                continue

            pre = json.loads(row["preimage_json"] or "{}")
            post = json.loads(row["postimage_json"] or "{}")
            if not pre.get("reversible"):
                all_clean = False
                detail = str(pre.get("reason") or "Step was not marked reversible")
                self._mark(row["compensation_id"], "NOT_REVERSIBLE", detail)
                results.append({"ordinal": ordinal, "tool": row["tool"], "status": "NOT_REVERSIBLE", "detail": detail})
                continue

            status, detail = self._execute_single(str(row["compensation_tool"]), pre, post)
            if status != "COMPENSATED":
                all_clean = False
            self._mark(row["compensation_id"], status, detail)
            results.append({"ordinal": ordinal, "tool": row["tool"], "status": status, "detail": detail})

        return {
            "task_id": task_id,
            "compensated": bool(results) and all_clean,
            "status": "COMPENSATED" if (results and all_clean) else ("PARTIAL" if results else "NOTHING_TO_COMPENSATE"),
            "steps": results,
        }

    def _mark(self, comp_id: str, state: str, detail: str) -> None:
        self.database.execute(
            "UPDATE task_compensations SET state = ?, detail = ?, updated_at = datetime('now') WHERE compensation_id = ?",
            (state[:40], detail[:400], comp_id),
        )

    def _execute_single(
        self, comp_tool: str, pre: dict[str, Any], post: dict[str, Any]
    ) -> tuple[str, str]:
        try:
            if comp_tool == "remove_created_empty_folder":
                target = self.files.resolve(str(pre["target"]), must_exist=False)
                if not target.exists():
                    return "COMPENSATED", "Folder already absent"
                if not target.is_dir():
                    return "DRIFT_DETECTED", "Target is no longer a directory"
                if any(target.iterdir()):
                    return "DRIFT_DETECTED", "Folder now contains files; refusing automatic removal"
                target.rmdir()
                return "COMPENSATED", f"Removed newly created empty folder {target.name}"

            if comp_tool == "delete_created_file":
                target = self.files.resolve(str(pre["target"]), must_exist=False)
                if not target.exists():
                    return "COMPENSATED", "Created file already absent"
                expected_sha = str(post.get("sha256", ""))
                actual_sha = self.files.file_digest(str(target))["sha256"]
                if not expected_sha or actual_sha != expected_sha:
                    return "DRIFT_DETECTED", "File was modified after step completed; refusing to delete"
                target.unlink()
                return "COMPENSATED", f"Removed newly created file {target.name}"

            if comp_tool == "restore_file_bytes":
                target = self.files.resolve(str(pre["target"]), must_exist=False)
                expected_sha = str(post.get("sha256", ""))
                if not target.is_file():
                    return "DRIFT_DETECTED", "Target file missing before restore"
                actual_sha = self.files.file_digest(str(target))["sha256"]
                if not expected_sha or actual_sha != expected_sha:
                    return "DRIFT_DETECTED", "File changed after step completed; refusing to clobber"
                raw = base64.b64decode(str(pre["backup_b64"]))
                if hashlib.sha256(raw).hexdigest() != str(pre.get("sha256", "")):
                    return "FAILED", "Stored pre-image backup failed integrity check"
                staged = target.with_name(f".{target.name}.hinata-rollback-{uuid.uuid4().hex[:8]}")
                staged.write_bytes(raw)
                staged.replace(target)
                return "COMPENSATED", f"Restored pre-image bytes for {target.name}"

            if comp_tool == "workspace_revert_patch":
                if self.workspaces is None:
                    return "FAILED", "WorkspaceManager unavailable for patch revert"
                patch_id = str(pre.get("patch_id", ""))
                self.workspaces.revert_patch(patch_id)
                return "COMPENSATED", f"Reverted workspace patch {patch_id}"
        except (AutomationError, OSError, ValueError) as exc:
            return "FAILED", str(exc)[:300]
        return "NOT_REVERSIBLE", f"Unsupported compensation tool '{comp_tool}'"
