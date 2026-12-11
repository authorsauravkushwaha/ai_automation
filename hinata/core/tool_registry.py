"""Versioned tool manifest registry, idempotency deduplication, and timeout enforcement."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from hinata.core.errors import ClassifiedError, ErrorCategory
from hinata.core.types import ActionRequest, ActionResult
from hinata.database.database import Database
from hinata.security.action_validator import SCHEMAS


@dataclass(frozen=True, slots=True)
class ToolManifest:
    name: str
    version: str
    description: str
    side_effect: str  # read_only, local_write, ui_focus, process_control, destructive
    risk_tier: str  # low, medium, high
    idempotency: str  # idempotent, deduplicated, non_idempotent
    retryable: bool
    timeout_seconds: float
    offline_capable: bool = True
    requires_online: bool = False
    compensation_tool: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "input_schema": SCHEMAS.get(self.name, {}),
        }


DEFAULT_MANIFESTS: tuple[ToolManifest, ...] = (
    ToolManifest("web_search", "1.0", "Search public web sources and return cited excerpts", "read_only", "low", "idempotent", True, 18.0),
    ToolManifest("browser_search", "1.0", "Open a results page in the default or named registered browser", "process_control", "low", "non_idempotent", False, 10.0, offline_capable=False, requires_online=True),
    ToolManifest("scroll_window", "1.0", "Scroll within the active Windows app under the pointer", "ui_focus", "low", "non_idempotent", False, 5.0),
    ToolManifest("fetch_webpage", "1.0", "Fetch a public webpage with SSRF protection and extract readable text", "read_only", "low", "idempotent", True, 12.0),
    ToolManifest("list_installed_apps", "1.0", "Discover installed Windows desktop and Store apps", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("business_break_even", "1.0", "Calculate break-even units from price, variable cost per unit and fixed costs per period", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("write_code", "1.0", "Generate complete polyglot source code; optionally save in permitted roots", "local_write", "low", "idempotent", True, 30.0),
    ToolManifest("set_owner_name", "1.0", "Persist the preferred user name(s)", "local_write", "low", "idempotent", True, 5.0),
    ToolManifest("owner_name", "1.0", "Retrieve configured owner name(s)", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("code_inspect", "1.1", "Read-only static Python AST analysis", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("inspect_repository_imports", "1.0", "Build Python module import graph across workspace", "read_only", "low", "idempotent", True, 20.0),
    ToolManifest("knowledge_list", "1.0", "List indexed local knowledge documents", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("knowledge_sync", "1.1", "Synchronize local folder into knowledge index", "local_write", "medium", "idempotent", False, 30.0),
    ToolManifest("knowledge_index_semantic", "1.1", "Import and semantically embed local document", "local_write", "medium", "idempotent", False, 60.0),
    ToolManifest("knowledge_semantic_search", "1.1", "Semantic cosine search over indexed chunks", "read_only", "low", "idempotent", True, 30.0),
    ToolManifest("knowledge_hybrid_search", "1.0", "Calibrated hybrid lexical + semantic search", "read_only", "low", "idempotent", True, 30.0),
    ToolManifest("knowledge_answer", "1.1", "Grounded display-only RAG answer with claim verification", "read_only", "low", "idempotent", True, 60.0),
    ToolManifest("knowledge_index", "1.1", "Import local document into lexical knowledge index", "local_write", "medium", "idempotent", False, 30.0),
    ToolManifest("knowledge_remove", "1.0", "Remove document copy from local index", "local_write", "medium", "idempotent", False, 10.0),
    ToolManifest("knowledge_search", "1.1", "Lexical search over indexed local chunks", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("open_application", "1.0", "Launch allow-listed desktop application", "process_control", "low", "non_idempotent", False, 10.0),
    ToolManifest("close_application", "1.0", "Close allow-listed desktop application", "process_control", "medium", "idempotent", False, 15.0),
    ToolManifest("open_folder", "1.0", "Open permitted folder in Windows Explorer", "ui_focus", "low", "idempotent", False, 10.0),
    ToolManifest("open_file", "1.0", "Open permitted non-executable file", "ui_focus", "medium", "non_idempotent", False, 10.0),
    ToolManifest("list_directory", "1.0", "List files and directories inside permitted root", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("search_files", "1.0", "Search filenames across permitted folders", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("search_file_content", "1.0", "Bounded full-text content search across approved files", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("create_folder", "1.0", "Create new folder inside permitted root", "local_write", "low", "deduplicated", False, 10.0),
    ToolManifest("read_text_file", "1.1", "Race-resistant text file reader inside permitted root", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("write_text_file", "1.0", "Atomic bounded text file write inside permitted root", "local_write", "medium", "deduplicated", False, 10.0),
    ToolManifest("copy_file", "1.0", "Copy regular file within permitted roots", "local_write", "medium", "deduplicated", False, 15.0),
    ToolManifest("move_file", "1.0", "Move or rename file within permitted roots", "local_write", "medium", "non_idempotent", False, 15.0),
    ToolManifest("compare_files", "1.0", "Unified diff comparison between two permitted text files", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("archive_files", "1.0", "Create bounded .zip archive from permitted folder or file", "local_write", "medium", "deduplicated", False, 25.0),
    ToolManifest("quarantine_delete_file", "1.0", "PIN-gated reversible quarantine delete of regular file", "destructive", "high", "non_idempotent", False, 15.0),
    ToolManifest("type_text", "1.1", "Focus-verified text typing into active Windows window", "ui_focus", "medium", "non_idempotent", False, 20.0),
    ToolManifest("volume", "1.0", "Adjust or mute Windows audio output", "ui_focus", "low", "idempotent", False, 10.0),
    ToolManifest("system_info", "1.0", "Read OS, CPU, RAM, and disk snapshot", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("help", "1.0", "Show local capabilities, commands, and next steps", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("ai_fleet_profile", "1.0", "Recommend local multi-AI fleet for detected RAM and VRAM", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("generate_image", "1.0", "Create owner-approved image inside permitted folders", "local_write", "medium", "non_idempotent", False, 90.0),
    ToolManifest("build_project", "1.0", "Generate owner-approved project and run resource-bounded verification", "local_write", "medium", "non_idempotent", False, 180.0),
    ToolManifest("hardware_profile", "1.0", "Detect CPU/RAM/GPU/power and recommended local LLM profile", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("memory_search", "1.1", "Search local conversations, preferences, and vetted memories", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("remember_preference", "1.1", "Store secret-checked user preference", "local_write", "medium", "idempotent", False, 10.0),
    ToolManifest("list_preferences", "1.0", "List stored user preferences", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("set_personality_mode", "1.0", "Switch conversational style mode", "local_write", "low", "idempotent", True, 5.0),
    ToolManifest("clear_memory", "1.1", "PIN-gated local memory deletion preserving active task checkpoints", "destructive", "high", "idempotent", False, 15.0),
    ToolManifest("workspace_list", "1.0", "Inventory files and metadata in approved coding workspace", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("workspace_read", "1.0", "Read source file with SHA-256 digest in approved workspace", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("workspace_search", "1.0", "Search source lines across approved workspace", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("workspace_diff", "1.0", "Inspect Git status and working tree diff in workspace", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("workspace_propose_patch", "1.0", "Generate and store validated unified diff patch proposal", "local_write", "low", "deduplicated", True, 15.0),
    ToolManifest("workspace_apply_patch", "1.0", "Apply approved patch with pre-image hash check and backup", "local_write", "medium", "deduplicated", False, 15.0, compensation_tool="workspace_revert_patch"),
    ToolManifest("workspace_revert_patch", "1.0", "Roll back applied patch from stored pre-image backup", "local_write", "medium", "idempotent", False, 15.0),
    ToolManifest("run_project_tests", "1.0", "Run tests with bounded resources; Linux network namespace is used when supported", "read_only", "medium", "idempotent", True, 60.0),
    ToolManifest("run_linter", "1.0", "Run a static linter or compile check with bounded resources", "read_only", "low", "idempotent", True, 35.0),
    ToolManifest("run_type_checker", "1.0", "Run a type checker with bounded resources", "read_only", "low", "idempotent", True, 45.0),
    ToolManifest("workspace_symbol_index", "1.0", "Zero-execution Python AST class/function symbol & call graph index", "read_only", "low", "idempotent", True, 20.0),
    ToolManifest("executive_briefing", "1.0", "J.A.R.V.I.S. tactical situational awareness briefing across hardware, tasks, security, and processes", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("list_windows", "1.0", "Enumerate visible open desktop windows and active focus state", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("focus_window", "1.0", "Bring matching open desktop window to foreground", "ui_focus", "medium", "idempotent", False, 10.0),
    ToolManifest("snap_window", "1.0", "Snap, maximize, minimize, or restore matching desktop window", "ui_focus", "medium", "idempotent", False, 10.0),
    ToolManifest("send_hotkey", "1.0", "Send allow-listed productivity shortcut to active or target window", "ui_focus", "medium", "non_idempotent", False, 10.0),
    ToolManifest("read_clipboard", "1.0", "Read local clipboard text with automatic secret redaction", "read_only", "medium", "idempotent", False, 10.0),
    ToolManifest("write_clipboard", "1.0", "Write text to local system clipboard", "local_write", "medium", "idempotent", False, 10.0),
    ToolManifest("capture_screen", "1.0", "Capture desktop screen to permitted .png file with optional local vision/OCR", "local_write", "medium", "deduplicated", False, 20.0),
    ToolManifest("list_processes", "1.0", "Inspect running local processes sorted by memory footprint", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("power_control", "1.0", "PIN-gated workstation lock, sleep, or hibernate power state control", "destructive", "high", "non_idempotent", False, 10.0),
    ToolManifest("open_website", "1.0", "Open any URL in default or named system browser (SSRF-safe)", "process_control", "low", "non_idempotent", False, 10.0),
    ToolManifest("inspect_forms", "1.0", "Fetch page and enumerate all fillable form fields with selectors", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("save_identity", "1.0", "Save/update local identity profile for autofill (never stores raw passwords)", "local_write", "medium", "idempotent", False, 8.0),
    ToolManifest("list_identities", "1.0", "List all local identity profiles (fields preview redacted)", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("get_identity", "1.0", "Show a single identity profile (sensitive fields masked)", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("delete_identity", "1.0", "Delete a local identity profile", "local_write", "medium", "non_idempotent", False, 5.0),
    ToolManifest("web_autofill", "1.0", "Intelligent web form autofill: open + fill + submit any website with your saved profile", "ui_focus", "medium", "non_idempotent", False, 30.0),
    ToolManifest("web_fill_field", "1.0", "Fill a single web form field via precise CSS selector", "ui_focus", "medium", "non_idempotent", False, 15.0),
    ToolManifest("web_click", "1.0", "Click a web page element via precise CSS selector", "ui_focus", "medium", "non_idempotent", False, 15.0),
    ToolManifest("scrape_tables", "1.0", "Extract structured tables from any webpage", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("scrape_lists", "1.0", "Extract list/card/heading content from a webpage", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("monitor_price", "1.0", "Monitor price and stock status on a product page", "read_only", "low", "idempotent", True, 12.0),
    ToolManifest("crawl_pages", "1.0", "Crawl paginated pages following next links", "read_only", "low", "idempotent", True, 30.0),
    ToolManifest("scrape_export", "1.0", "Export last scraped data to CSV/JSON in allowed roots", "local_write", "medium", "non_idempotent", False, 10.0),
    ToolManifest("analyze_storage", "1.0", "Analyze disk usage by extension and largest files", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("find_duplicates", "1.0", "Find duplicate files by size + hash", "read_only", "low", "idempotent", True, 30.0),
    ToolManifest("organize_folder", "1.0", "Auto-organize folder by type/date/ext (dry-run first)", "local_write", "medium", "non_idempotent", False, 15.0),
    ToolManifest("batch_rename", "1.0", "Batch rename files with numbered/find-replace patterns", "local_write", "medium", "non_idempotent", False, 15.0),
    ToolManifest("convert_file", "1.0", "Convert md↔html, json↔csv, txt cleanup", "local_write", "medium", "non_idempotent", False, 10.0),
    ToolManifest("clean_temp", "1.0", "Clean temp/cache/log files older than N days", "local_write", "medium", "non_idempotent", False, 15.0),
    ToolManifest("draft_email", "1.0", "Draft email from template + identity profile", "local_write", "medium", "non_idempotent", False, 10.0),
    ToolManifest("list_drafts", "1.0", "List saved email drafts", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("email_template_info", "1.0", "Show available email template and variables", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("create_reminder", "1.0", "Create local reminder with natural time parsing", "local_write", "low", "idempotent", False, 5.0),
    ToolManifest("list_reminders", "1.0", "List pending reminders", "read_only", "low", "idempotent", True, 5.0),
    ToolManifest("broadcast_message", "1.0", "Broadcast local notification to clipboard/file", "local_write", "low", "non_idempotent", False, 5.0),
    ToolManifest("health_check", "1.0", "System health check (disk, memory, cpu)", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("network_diag", "1.0", "Network diagnostics (DNS + connectivity)", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("backup_create", "1.0", "Create bounded .zip backup with pruning", "local_write", "medium", "non_idempotent", False, 30.0),
    ToolManifest("quick_cleanup", "1.0", "Find empty dirs / temp files (dry-run)", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("process_search", "1.0", "Search running processes by name", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("deep_research", "1.0", "Deep multi-query research with synthesis and citations", "read_only", "low", "idempotent", True, 30.0),
    ToolManifest("compare_topics", "1.0", "Compare two topics with side-by-side research", "read_only", "low", "idempotent", True, 40.0),
    ToolManifest("summarize_url", "1.0", "Fetch and summarize a webpage", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("git_status", "1.0", "Git status + recent log in workspace", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("git_diff", "1.0", "Git diff (staged or unstaged)", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("git_commit", "1.0", "Git commit with message (optionally add -A)", "local_write", "medium", "non_idempotent", False, 10.0),
    ToolManifest("code_review", "1.0", "Heuristic code review (long lines, bare except, secrets, docstrings)", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("dependency_audit", "1.0", "Audit dependency manifests (requirements, pyproject, package.json)", "read_only", "low", "idempotent", True, 10.0),
    ToolManifest("dev_run_tests", "1.0", "Run pytest in an approved workspace using bounded execution controls", "read_only", "low", "idempotent", True, 30.0),
    ToolManifest("iterate_project", "2.0", "Run bounded iterative patch/test/polyglot-verify/repair in an approved workspace", "local_write", "medium", "non_idempotent", False, 90.0),
    ToolManifest("package_project", "2.1", "Build reproducible .tar.gz archive + CycloneDX SBOM + Ed25519-signed provenance manifest", "local_write", "medium", "idempotent", True, 45.0),
    ToolManifest("verify_release", "2.0", "Verify cryptographic signature, SBOM digest, and archive member SHA-256 digests", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("polyglot_verify", "2.0", "Run polyglot AST/DOM/schema verification across Python, JSON, TOML, HTML, CSS, JS/TS, and SVG", "read_only", "low", "idempotent", True, 15.0),
    ToolManifest("deploy_project", "2.1", "Deploy a verified release into local staging or a pinned-SSH remote staging slot", "local_write", "medium", "non_idempotent", False, 120.0),
)


class ToolRegistry:
    """Central registry of tool manifests, handlers, timeouts, and idempotency keys."""

    def __init__(self, database: Database | None = None) -> None:
        self.database = database
        self._manifests: dict[str, ToolManifest] = {m.name: m for m in DEFAULT_MANIFESTS}
        self._handlers: dict[str, Callable[[ActionRequest], ActionResult]] = {}

    def register(
        self,
        name: str,
        handler: Callable[[ActionRequest], ActionResult],
        manifest: ToolManifest | None = None,
    ) -> None:
        if manifest is not None:
            self._manifests[name] = manifest
        if name not in self._manifests:
            raise ValueError(f"Tool '{name}' requires a ToolManifest")
        self._handlers[name] = handler

    def manifest(self, name: str) -> ToolManifest:
        if name not in self._manifests:
            raise KeyError(f"Unknown tool manifest: {name}")
        return self._manifests[name]

    def manifests(self) -> dict[str, dict[str, Any]]:
        return {name: m.to_dict() for name, m in sorted(self._manifests.items())}

    @staticmethod
    def compute_idempotency_key(task_id: str, step_id: str, action: ActionRequest) -> str:
        payload = json.dumps(
            {"task_id": task_id, "step_id": step_id, "tool": action.tool, "args": action.arguments},
            sort_keys=True,
            ensure_ascii=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]

    def check_idempotency(self, idempotency_key: str) -> dict[str, Any] | None:
        if not idempotency_key or self.database is None:
            return None
        return self.database.fetch_one(
            "SELECT * FROM tool_idempotency WHERE idempotency_key = ?", (idempotency_key,)
        )

    def claim_effect(self, key: str, *, task_id: str, step_id: str, tool: str) -> bool:
        if self.database is None:
            return True
        with self.database.connect() as conn:
            return conn.execute(
                "INSERT OR IGNORE INTO tool_idempotency(idempotency_key, task_id, step_id, tool, effect_state, result_summary_json) VALUES(?, ?, ?, ?, 'IN_FLIGHT', '{}')",
                (key, task_id, step_id, tool),
            ).rowcount == 1

    def mark_effect(
        self,
        idempotency_key: str,
        *,
        task_id: str,
        step_id: str,
        tool: str,
        effect_state: str,
        summary: dict[str, Any] | None = None,
    ) -> None:
        if not idempotency_key or self.database is None:
            return
        self.database.execute(
            """INSERT INTO tool_idempotency(idempotency_key, task_id, step_id, tool, effect_state, result_summary_json)
               VALUES(?, ?, ?, ?, ?, ?)
               ON CONFLICT(idempotency_key) DO UPDATE SET
               effect_state = excluded.effect_state,
               result_summary_json = excluded.result_summary_json,
               updated_at = datetime('now')""",
            (
                idempotency_key,
                task_id,
                step_id,
                tool,
                effect_state,
                json.dumps(summary or {}, ensure_ascii=False, default=str)[:2000],
            ),
        )

    def invoke(
        self,
        action: ActionRequest,
        *,
        fallback_runner: Callable[[ActionRequest], ActionResult] | None = None,
        timeout_override: float | None = None,
        online_mode_enabled: bool = False,
    ) -> ActionResult:
        manifest = self._manifests.get(action.tool)
        if manifest is not None and manifest.requires_online and not online_mode_enabled:
            raise ClassifiedError(
                ErrorCategory.PERMISSION,
                "ERR_OFFLINE_POLICY",
                f"Tool '{action.tool}' requires Online Mode, which is disabled.",
            )
        handler = self._handlers.get(action.tool) or fallback_runner
        if handler is None:
            raise ClassifiedError(
                ErrorCategory.PERMANENT,
                "ERR_NO_EXECUTOR",
                f"No executor is registered for {action.tool}",
            )
        if timeout_override is None:
            timeout = float(manifest.timeout_seconds if manifest else 30.0)
            if not math.isfinite(timeout) or timeout <= 0:
                return handler(action)
        else:
            # ``or`` used to turn an explicit 0 into the manifest timeout, while
            # a negative override bypassed the timeout thread entirely.
            if isinstance(timeout_override, bool):
                raise ClassifiedError(
                    ErrorCategory.PERMANENT,
                    "ERR_INVALID_TIMEOUT_OVERRIDE",
                    "Tool timeout override must be a finite positive number",
                )
            try:
                timeout = float(timeout_override)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ClassifiedError(
                    ErrorCategory.PERMANENT,
                    "ERR_INVALID_TIMEOUT_OVERRIDE",
                    "Tool timeout override must be a finite positive number",
                ) from exc
            if not math.isfinite(timeout) or not 0 < timeout <= 3600:
                raise ClassifiedError(
                    ErrorCategory.PERMANENT,
                    "ERR_INVALID_TIMEOUT_OVERRIDE",
                    "Tool timeout override must be between 0 and 3600 seconds",
                )
        with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="hinata-tool") as pool:
            future = pool.submit(handler, action)
            try:
                return future.result(timeout=timeout)
            except concurrent.futures.TimeoutError as exc:
                raise ClassifiedError(
                    ErrorCategory.TIMEOUT,
                    "ERR_TOOL_TIMEOUT",
                    f"Tool '{action.tool}' timed out after {timeout}s",
                    retryable=bool(manifest and manifest.retryable and manifest.idempotency == "idempotent"),
                ) from exc
