"""Graph-validated planner, objective contracts, and autonomy policies."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from hinata.core.tool_registry import DEFAULT_MANIFESTS, ToolManifest
from hinata.core.types import ActionRequest
from hinata.security.action_validator import ActionValidator, ValidationError
from hinata.security.redaction import redact_text, redact_value


class PlanningError(ValueError):
    """Raised when a proposed plan is malformed, cyclic, conflicting, or outside policy."""


# Safe low-impact tools permitted inside batch approved plans and low-risk autonomy.
# Confirmation/PIN-gated actions remain individually authorized unless explicitly
# approved via step-level approval mode.
PLAN_SAFE_TOOLS = frozenset(
    {
        "web_search",
        "browser_search",
        "scroll_window",
        "fetch_webpage",
        "list_installed_apps",
        "write_code",
        "business_break_even",
        "set_owner_name",
        "owner_name",
        "code_inspect",
        "inspect_repository_imports",
        "open_application",
        "open_folder",
        "list_directory",
        "search_files",
        "search_file_content",
        "create_folder",
        "read_text_file",
        "compare_files",
        "volume",
        "system_info",
        "help",
        "hardware_profile",
        "ai_fleet_profile",
        "memory_search",
        "list_preferences",
        "set_personality_mode",
        "knowledge_list",
        "knowledge_search",
        "knowledge_semantic_search",
        "knowledge_hybrid_search",
        "knowledge_answer",
        "workspace_list",
        "workspace_read",
        "workspace_search",
        "workspace_diff",
        "workspace_propose_patch",
        "workspace_symbol_index",
        "run_linter",
        "run_type_checker",
        "executive_briefing",
        "list_windows",
        "list_processes",
        "open_website",
        "inspect_forms",
        "list_identities",
        "get_identity",
        "scrape_tables",
        "scrape_lists",
        "monitor_price",
        "crawl_pages",
        "analyze_storage",
        "find_duplicates",
        "list_drafts",
        "email_template_info",
        "create_reminder",
        "list_reminders",
        "health_check",
        "network_diag",
        "process_search",
        "deep_research",
        "compare_topics",
        "summarize_url",
        "git_status",
        "git_diff",
        "code_review",
        "dependency_audit",
        "polyglot_verify",
        "verify_release",
    }
)
MAX_PLAN_STEPS = 5  # Default cap for standard single-shot plans; configurable up to 32 in Planner.
AUTONOMY_MODES = frozenset(
    {
        "SUGGEST_ONLY",
        "APPROVAL_EACH_STEP",
        "APPROVED_PLAN",
        "LOW_RISK_AUTONOMY",
        "OFFLINE_AUTONOMY",
    }
)

_MANIFEST_MAP: dict[str, ToolManifest] = {m.name: m for m in DEFAULT_MANIFESTS}


@dataclass(frozen=True, slots=True)
class AcceptanceCriterion:
    """Machine-evaluatable completion criterion attached to an ObjectiveContract."""

    criterion_id: str
    kind: str  # folder_exists, file_exists, file_sha256, archive_valid, patch_verified, tests_passed, linter_clean, polyglot_valid, project_verified, release_signed, observation_nonempty
    target: str = ""
    expected: Any = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ObjectiveContract:
    """Owner-visible contract separating facts, constraints, hypotheses, and proof."""

    user_request: str
    objective: str
    desired_outcome: str = ""
    acceptance_criteria: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()
    permitted_workspaces: tuple[str, ...] = ()
    data_sources: tuple[str, ...] = ()
    deadline: str | None = None
    budget_limits: dict[str, Any] = field(default_factory=dict)
    requires_specialist: tuple[str, ...] = ()
    required_model_capabilities: tuple[str, ...] = ()
    risk_classification: str = "low"
    online_offline_requirement: str = "offline_only"
    approval_requirements: tuple[str, ...] = ()
    verification_strategy: tuple[str, ...] = ()
    completion_definition: str = ""
    assumptions: tuple[str, ...] = ()
    confirmed_facts: tuple[str, ...] = ()
    inferred_facts: tuple[str, ...] = ()
    observed_facts: tuple[str, ...] = ()
    estimated_complexity: str = "low"  # low, medium, high
    autonomy_mode: str = "APPROVED_PLAN"
    typed_criteria: tuple[dict[str, Any], ...] = ()
    numeric_constraints: tuple[dict[str, Any], ...] = ()
    ambiguities: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_request_constraints(user_request: str) -> dict[str, Any]:
    """Extract numeric/unit/date constraints, exclusions, and contradiction/ambiguity signals."""
    text = " ".join(user_request.strip().split())[:4000]
    lowered = text.casefold()
    numeric_items: list[dict[str, Any]] = []

    # Numeric + unit bounds (e.g., "under 500 kb", "at least 3 tests", "<= 10 files", "within 30 seconds")
    comp_re = re.compile(
        r"\b(at\s+least|minimum|min|more\s+than|at\s+most|maximum|max|under|below|less\s+than|within|exactly|<=|>=|<|>)\s*"
        r"(\d+(?:\.\d+)?)\s*([a-zA-Z%]+)?\b",
        re.IGNORECASE,
    )
    for m in comp_re.finditer(text):
        op_raw = " ".join(m.group(1).lower().split())
        op_map = {
            "at least": ">=", "minimum": ">=", "min": ">=", "more than": ">", ">=": ">=", ">": ">",
            "at most": "<=", "maximum": "<=", "max": "<=", "under": "<", "below": "<",
            "less than": "<", "within": "<=", "<=": "<=", "<": "<", "exactly": "==",
        }
        numeric_items.append(
            {
                "operator": op_map.get(op_raw, op_raw),
                "value": float(m.group(2)) if "." in m.group(2) else int(m.group(2)),
                "unit": (m.group(3) or "").lower(),
                "raw": m.group(0)[:80],
            }
        )

    # ISO dates (e.g., 2026-12-31)
    for dm in re.finditer(r"\b(20\d{2}-\d{2}-\d{2})\b", text):
        numeric_items.append({"operator": "date", "value": dm.group(1), "unit": "iso_date", "raw": dm.group(1)})

    exclusions: list[str] = []
    for neg in re.finditer(
        r"\b(?:do\s+not|don't|never|without|exclude|avoid)\s+([^.,;\n]{3,80})",
        text,
        re.IGNORECASE,
    ):
        exclusions.append(neg.group(0).strip())

    # Detect explicit contradictions (including common multilingual offline/online & create/delete negations)
    contradictions: list[str] = []
    wants_live_web = bool(re.search(r"\b(live\s+web|search\s+the\s+internet|fetch\s+https?://|scrape\s+https?://)\b", lowered))
    forbids_network = bool(
        re.search(
            r"\b(strictly\s+offline|without\s+internet|no\s+network|offline\s+only|बिना\s+इंटरनेट|ইন্টারনেট\s+ছাড়া|sin\s+internet|sans\s+internet)\b",
            lowered,
        )
    )
    if wants_live_web and forbids_network:
        contradictions.append("Request asks for live internet retrieval while simultaneously requiring offline-only operation.")

    if re.search(r"\bcreate\s+file\s+(\S+)", lowered) and re.search(r"\b(do\s+not\s+write|never\s+create|लिखना\s+मत|লিখবেন\s+না|no\s+escribir)\b", lowered):
        contradictions.append("Request asks to create a file while forbidding file creation/writing.")

    # Detect underspecified high-consequence targets
    ambiguities: list[str] = list(contradictions)
    has_path_hint = bool(
        re.search(r"([A-Za-z]:\\|/|Documents|Downloads|Desktop|\.[a-z0-9]{1,5}\b|workspace)", text, re.IGNORECASE)
    )
    if re.search(r"\b(delete|quarantine|remove\s+file|move\s+file|deploy\s+project)\b", lowered) and not has_path_hint:
        ambiguities.append("Target file, folder, or deployment path is missing for a mutating operation.")
    if re.search(r"^(build|create|generate)\s+(a\s+)?(project|app|website|software)\s*$", lowered):
        ambiguities.append("Project destination directory and core functional specification are missing.")

    return {
        "numeric_constraints": numeric_items[:16],
        "exclusions": exclusions[:10],
        "contradictions": contradictions,
        "ambiguities": ambiguities,
    }


def derive_typed_criteria_for_steps(steps: tuple[ActionRequest, ...]) -> tuple[dict[str, Any], ...]:
    """Derive machine-checkable AcceptanceCriterion dicts for each planned action."""
    criteria: list[dict[str, Any]] = []
    for idx, step in enumerate(steps, 1):
        cid = f"crit_{idx}_{step.tool}"
        if step.tool == "create_folder":
            path = str(step.arguments.get("path", ""))
            criteria.append(
                AcceptanceCriterion(cid, "folder_exists", target=path, expected=True, description=f"Folder '{path}' exists").to_dict()
            )
        elif step.tool == "write_text_file":
            path = str(step.arguments.get("path", ""))
            digest = hashlib.sha256(str(step.arguments.get("content", "")).encode("utf-8")).hexdigest()
            criteria.append(
                AcceptanceCriterion(cid, "file_sha256", target=path, expected=digest, description=f"File '{path}' matches expected SHA-256").to_dict()
            )
        elif step.tool in {"copy_file", "move_file"}:
            dst = str(step.arguments.get("destination", ""))
            criteria.append(
                AcceptanceCriterion(cid, "file_exists", target=dst, expected=True, description=f"Destination '{dst}' verified").to_dict()
            )
        elif step.tool == "archive_files":
            arc = str(step.arguments.get("archive_path", ""))
            criteria.append(
                AcceptanceCriterion(cid, "archive_valid", target=arc, expected=True, description=f"Archive '{arc}' verified").to_dict()
            )
        elif step.tool == "workspace_apply_patch":
            pid = str(step.arguments.get("patch_id", ""))
            criteria.append(
                AcceptanceCriterion(cid, "patch_verified", target=pid, expected="APPLIED", description=f"Patch '{pid}' applied cleanly").to_dict()
            )
        elif step.tool in {"run_project_tests", "dev_run_tests"}:
            ws = str(step.arguments.get("workspace", ""))
            criteria.append(
                AcceptanceCriterion(cid, "tests_passed", target=ws, expected=True, description="Test suite executed and passed").to_dict()
            )
        elif step.tool in {"run_linter", "run_type_checker"}:
            ws = str(step.arguments.get("workspace", ""))
            criteria.append(
                AcceptanceCriterion(cid, "linter_clean", target=ws, expected=True, description=f"{step.tool} passed with zero errors").to_dict()
            )
        elif step.tool == "polyglot_verify":
            target = str(step.arguments.get("path") or step.arguments.get("workspace", ""))
            criteria.append(
                AcceptanceCriterion(cid, "polyglot_valid", target=target, expected=True, description=f"Polyglot structural check passed for '{target}'").to_dict()
            )
        elif step.tool in {"build_project", "iterate_project"}:
            pdir = str(step.arguments.get("project_dir", ""))
            criteria.append(
                AcceptanceCriterion(cid, "project_verified", target=pdir, expected="SUCCESS", description=f"Project '{pdir}' built and verified").to_dict()
            )
        elif step.tool in {"package_project", "verify_release"}:
            target = str(step.arguments.get("project_dir") or step.arguments.get("release_id", ""))
            criteria.append(
                AcceptanceCriterion(cid, "release_signed", target=target, expected=True, description="Release package and provenance signature verified").to_dict()
            )
        elif step.tool == "write_code" and str(step.arguments.get("output_path", "")).strip():
            out_p = str(step.arguments.get("output_path", "")).strip()
            criteria.append(
                AcceptanceCriterion(cid, "file_exists", target=out_p, expected=True, description=f"Generated code saved to '{out_p}'").to_dict()
            )
        else:
            criteria.append(
                AcceptanceCriterion(cid, "observation_nonempty", target=step.tool, expected=True, description=f"Step '{step.tool}' produced a valid observation").to_dict()
            )
    return tuple(criteria)


@dataclass(frozen=True, slots=True)
class PlanNode:
    step_id: str
    action: ActionRequest
    agent_id: str = "execution"
    depends_on: tuple[str, ...] = ()
    preconditions: tuple[str, ...] = ()
    postconditions: tuple[str, ...] = ()
    side_effect: str = "read_only"
    risk_tier: str = "low"
    idempotency: str = "idempotent"
    timeout_seconds: float = 30.0
    max_retries: int = 0
    compensation_tool: str = ""
    approval_required: bool = True
    explanation: str = ""
    condition: str = ""  # Typed verified-observation condition (e.g. "step_1.succeeded")


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    objective: str
    steps: tuple[ActionRequest, ...]
    nodes: tuple[PlanNode, ...] = ()
    contract: ObjectiveContract | None = None

    def plan_hash(self) -> str:
        canonical = {
            "steps": [
                {
                    "step_id": n.step_id,
                    "tool": n.action.tool,
                    "arguments": n.action.arguments,
                    "depends_on": list(n.depends_on),
                    "condition": n.condition,
                }
                for n in (
                    self.nodes
                    if self.nodes
                    else tuple(
                        PlanNode(step_id=f"step_{i}", action=s)
                        for i, s in enumerate(self.steps, 1)
                    )
                )
            ],
        }
        encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def topological_batches(self) -> list[list[PlanNode]]:
        """Return dependency-ordered execution waves; mutating steps stay serialized."""
        effective_nodes = (
            list(self.nodes)
            if self.nodes
            else [PlanNode(step_id=f"step_{i}", action=s) for i, s in enumerate(self.steps, 1)]
        )
        remaining = {n.step_id: n for n in effective_nodes}
        completed: set[str] = set()
        waves: list[list[PlanNode]] = []
        while remaining:
            ready = [
                n for n in effective_nodes
                if n.step_id in remaining and all(dep in completed for dep in n.depends_on)
            ]
            if not ready:
                raise PlanningError("Plan dependency graph contains an unresolvable cycle")
            # Parallelize only independent read_only steps; serialize any mutating step.
            readonly_ready = [n for n in ready if n.side_effect == "read_only"]
            if len(readonly_ready) > 1:
                batch = readonly_ready
            else:
                batch = [ready[0]]
            waves.append(batch)
            for node in batch:
                completed.add(node.step_id)
                remaining.pop(node.step_id, None)
        return waves

    def preview(self) -> str:
        rows = [f"Proposed plan: {self.objective} [hash:{self.plan_hash()[:12]}]"]
        if self.nodes:
            for index, node in enumerate(self.nodes, 1):
                deps = f" (after {', '.join(node.depends_on)})" if node.depends_on else ""
                meta = f"[{node.risk_tier}/{node.side_effect}]"
                rows.append(
                    f"{index}. ({node.step_id}) {node.action.tool.replace('_', ' ')} {meta}{deps} — {self._safe_summary(node.action)}"
                )
        else:
            rows.extend(
                f"{index}. {step.tool.replace('_', ' ')} — {self._safe_summary(step)}"
                for index, step in enumerate(self.steps, 1)
            )
        rows.append("No steps have run. Approving authorizes only these listed safe tools.")
        return "\n".join(rows)

    @staticmethod
    def _safe_summary(step: ActionRequest) -> str:
        # Show every exact argument; otherwise approval can hide a root or volume value.
        return json.dumps(step.arguments, ensure_ascii=True, sort_keys=True)


class Planner:
    """Validates model-produced step lists and DAG plans before showing an approval preview."""

    ALLOWED_STEP_KEYS = frozenset(
        {"tool", "arguments", "step_id", "depends_on", "agent_id", "explanation", "condition"}
    )
    ALLOWED_CONDITION_RE = r"^step_[A-Za-z0-9_]{1,24}\.(succeeded|verified)$"

    def __init__(
        self,
        validator: ActionValidator,
        *,
        max_steps: int = MAX_PLAN_STEPS,
    ) -> None:
        self.validator = validator
        self.max_steps = max(1, min(max_steps, 32))

    @staticmethod
    def understand_request(
        user_request: str,
        *,
        autonomy_mode: str = "APPROVED_PLAN",
        permitted_workspaces: tuple[str, ...] = (),
    ) -> ObjectiveContract:
        """Create a conservative first-pass contract before a plan exists.

        This method intentionally records hypotheses and asks the caller to
        resolve missing target details rather than inventing paths, credentials,
        deployment destinations, or user preferences.
        """
        normalized = " ".join(user_request.strip().split())[:4000]
        if not normalized:
            raise PlanningError("A task contract requires the original user request")
        lowered = normalized.casefold()
        high_risk_terms = ("delete", "destroy", "send", "publish", "purchase", "deploy", "credential")
        medium_risk_terms = ("write", "modify", "install", "change", "build", "patch", "create")
        risk = "high" if any(term in lowered for term in high_risk_terms) else (
            "medium" if any(term in lowered for term in medium_risk_terms) else "low"
        )
        complexity = "high" if len(normalized) > 800 or "project" in lowered else (
            "medium" if len(normalized) > 240 else "low"
        )
        criteria = ("The requested outcome is produced and directly verified.",)
        assumptions = (
            "The request is interpreted only as a goal; target resources and irreversible details require confirmation.",
        )
        extracted = extract_request_constraints(normalized)
        base_exclusions = ["No invented credentials, external destinations, or unapproved network access"]
        base_exclusions.extend(extracted["exclusions"])
        return ObjectiveContract(
            user_request=normalized,
            objective=normalized,
            desired_outcome=normalized,
            acceptance_criteria=criteria,
            constraints=("Offline-first local execution", "Owner remains the final authority"),
            exclusions=tuple(base_exclusions[:10]),
            permitted_workspaces=tuple(p[:512] for p in permitted_workspaces[:10]),
            data_sources=(),
            budget_limits={"max_steps": 1 if complexity == "low" else 12},
            requires_specialist=(),
            required_model_capabilities=("structured_json",) if complexity != "low" else (),
            risk_classification=risk,
            online_offline_requirement="offline_only",
            approval_requirements=("Clarify materially missing parameters before side effects.",),
            verification_strategy=("Use fresh observations and label skipped checks NOT_RUN.",),
            completion_definition="The owner-visible acceptance criteria have evidence-backed results.",
            assumptions=assumptions,
            confirmed_facts=("The owner supplied the original request.",),
            inferred_facts=(normalized,),
            observed_facts=(),
            estimated_complexity=complexity,
            autonomy_mode=autonomy_mode if autonomy_mode in AUTONOMY_MODES else "APPROVED_PLAN",
            numeric_constraints=tuple(extracted["numeric_constraints"]),
            ambiguities=tuple(extracted["ambiguities"]),
        )

    @staticmethod
    def build_contract(user_request: str, objective: str, steps: tuple[ActionRequest, ...], autonomy_mode: str = "APPROVED_PLAN") -> ObjectiveContract:
        specialists: list[str] = []
        criteria: list[str] = []
        for step in steps:
            if step.tool == "create_folder":
                criteria.append(f"Folder '{step.arguments.get('path', '')}' exists inside permitted root")
            elif step.tool.startswith("workspace_") or step.tool in {"code_inspect", "run_project_tests", "run_linter"}:
                if "coding" not in specialists:
                    specialists.append("coding")
                criteria.append(f"Coding operation '{step.tool}' verified")
            elif step.tool.startswith("knowledge_") or step.tool in {"search_files", "search_file_content"}:
                if "research" not in specialists:
                    specialists.append("research")
        complexity = "low" if len(steps) <= 2 else ("medium" if len(steps) <= 5 else "high")
        if not criteria:
            criteria.append("All approved steps succeed and independent postconditions are reviewed")
        workspaces = sorted(
            {
                str(step.arguments.get("workspace", "")).strip()
                for step in steps
                if str(step.arguments.get("workspace", "")).strip()
            }
        )
        data_sources = sorted(
            {
                str(step.arguments.get(key, "")).strip()
                for step in steps
                for key in ("path", "root", "workspace")
                if str(step.arguments.get(key, "")).strip()
            }
        )
        required_capabilities: list[str] = []
        if "coding" in specialists:
            required_capabilities.extend(["structured_json", "local_code_reasoning"])
        if "research" in specialists:
            required_capabilities.append("local_retrieval")
        if any(step.tool.startswith("capture_") for step in steps):
            required_capabilities.append("screen_capture")
        risk_order = {"low": 0, "medium": 1, "high": 2}
        risk = max(
            ("high" if step.tool in {"quarantine_delete_file", "clear_memory", "power_control"}
             else "medium" if step.tool in {"write_text_file", "workspace_apply_patch", "build_project"}
             else "low") for step in steps
        ) if steps else "low"
        approvals = (
            ("owner approval before every side effect",)
            if risk_order[risk] >= risk_order["medium"]
            else ("owner approval is bound to the displayed plan hash",)
        )
        verification = tuple(
            [
                "Revalidate every tool argument at dispatch",
                "Persist typed tool observations and effect state",
                "Run independent postcondition checks; unknown evidence remains unverified",
            ]
        )
        extracted = extract_request_constraints(user_request or objective)
        typed_criteria = derive_typed_criteria_for_steps(steps)
        base_exclusions = ["No credentials, network access, or external communication unless separately approved"]
        base_exclusions.extend(extracted["exclusions"])
        return ObjectiveContract(
            user_request=user_request[:4000],
            objective=objective,
            desired_outcome=objective,
            acceptance_criteria=tuple(criteria[:10]),
            constraints=("Offline-first local execution", "Only declared approved roots and tools may be used"),
            exclusions=tuple(base_exclusions[:10]),
            permitted_workspaces=tuple(workspaces[:10]),
            data_sources=tuple(data_sources[:20]),
            budget_limits={"max_steps": len(steps), "max_model_calls": max(1, len(specialists))},
            requires_specialist=tuple(specialists),
            required_model_capabilities=tuple(dict.fromkeys(required_capabilities)),
            risk_classification=risk,
            online_offline_requirement="offline_only",
            approval_requirements=approvals,
            verification_strategy=verification,
            completion_definition="All acceptance criteria have fresh evidence; skipped checks are not passed.",
            assumptions=("Natural-language inferences remain hypotheses until confirmed or observed.",),
            confirmed_facts=(),
            inferred_facts=(objective,),
            observed_facts=(),
            estimated_complexity=complexity,
            autonomy_mode=autonomy_mode if autonomy_mode in AUTONOMY_MODES else "APPROVED_PLAN",
            typed_criteria=typed_criteria,
            numeric_constraints=tuple(extracted["numeric_constraints"]),
            ambiguities=tuple(extracted["ambiguities"]),
        )

    def validate(
        self,
        candidate: dict[str, Any],
        *,
        max_steps_override: int | None = None,
        allow_confirm_tools: bool = False,
        user_request: str = "",
        autonomy_mode: str = "APPROVED_PLAN",
    ) -> ExecutionPlan:
        if not isinstance(candidate, dict):
            raise PlanningError("A plan must be a JSON object")
        allowed_top = {"type", "objective", "steps"}
        if not set(candidate).issubset(allowed_top) or {"type", "objective", "steps"} - set(candidate):
            raise PlanningError("A plan must contain only type, objective, and steps")
        objective = candidate.get("objective")
        raw_steps = candidate.get("steps")
        if candidate.get("type") != "plan":
            raise PlanningError("The model response is not a plan")
        if not isinstance(objective, str) or not objective.strip() or len(objective.strip()) > 240:
            raise PlanningError("Plan objective must be a non-empty string of at most 240 characters")
        step_cap = max_steps_override if max_steps_override is not None else self.max_steps
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= step_cap:
            raise PlanningError(f"A plan must contain between 1 and {step_cap} steps")

        steps: list[ActionRequest] = []
        nodes: list[PlanNode] = []
        seen_ids: set[str] = set()
        raw_deps_map: dict[str, tuple[str, ...]] = {}

        import re

        for index, raw_step in enumerate(raw_steps, 1):
            if not isinstance(raw_step, dict):
                raise PlanningError(f"Plan step {index} must be an object")
            unknown_keys = set(raw_step) - self.ALLOWED_STEP_KEYS
            if unknown_keys or "tool" not in raw_step or "arguments" not in raw_step:
                raise PlanningError(f"Plan step {index} has missing or unsupported keys")
            tool = raw_step["tool"]
            if not isinstance(tool, str):
                raise PlanningError(f"Plan step {index} tool must be a string")
            if not allow_confirm_tools and tool not in PLAN_SAFE_TOOLS:
                raise PlanningError(f"Plan step {index} uses a tool that requires individual approval")
            try:
                validated_action = self.validator.validate(tool, raw_step["arguments"])
            except ValidationError as exc:
                raise PlanningError(f"Plan step {index} is invalid: {exc}") from exc

            raw_id = raw_step.get("step_id", f"step_{index}")
            if not isinstance(raw_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", raw_id):
                raise PlanningError(f"Plan step {index} has an invalid step_id")
            if raw_id in seen_ids:
                raise PlanningError(f"Duplicate step_id '{raw_id}' in plan")
            seen_ids.add(raw_id)

            deps_raw = raw_step.get("depends_on", [] if "step_id" in raw_step else ([f"step_{index - 1}"] if index > 1 else []))
            if not isinstance(deps_raw, list) or any(not isinstance(d, str) for d in deps_raw):
                raise PlanningError(f"Plan step {index} depends_on must be a list of step_ids")
            if len(set(deps_raw)) != len(deps_raw) or raw_id in deps_raw:
                raise PlanningError(f"Plan step {index} has duplicate or self-referential dependencies")
            raw_deps_map[raw_id] = tuple(deps_raw)

            condition = str(raw_step.get("condition", "")).strip()
            if condition and not re.fullmatch(self.ALLOWED_CONDITION_RE, condition):
                raise PlanningError(f"Plan step {index} has an unsupported branch condition '{condition}'")

            manifest = _MANIFEST_MAP.get(tool)
            agent_id = str(raw_step.get("agent_id", "")).strip() or self._default_agent_for_tool(tool)
            explanation = str(raw_step.get("explanation", "")).strip()[:240]

            steps.append(validated_action)
            nodes.append(
                PlanNode(
                    step_id=raw_id,
                    action=validated_action,
                    agent_id=agent_id,
                    depends_on=tuple(deps_raw),
                    postconditions=("folder_exists",) if tool == "create_folder" else (),
                    side_effect=manifest.side_effect if manifest else "unknown",
                    risk_tier=manifest.risk_tier if manifest else "medium",
                    idempotency=manifest.idempotency if manifest else "non_idempotent",
                    timeout_seconds=manifest.timeout_seconds if manifest else 30.0,
                    max_retries=0,  # No automatic replay until effects are independently reconciled.
                    compensation_tool=manifest.compensation_tool if manifest else "",
                    approval_required=autonomy_mode not in {"LOW_RISK_AUTONOMY", "OFFLINE_AUTONOMY"},
                    explanation=explanation,
                    condition=condition,
                )
            )

        # Verify all dependency IDs exist and graph is acyclic (DAG).
        for step_id, deps in raw_deps_map.items():
            for dep in deps:
                if dep not in seen_ids:
                    raise PlanningError(f"Step '{step_id}' depends on unknown step '{dep}'")

        plan = ExecutionPlan(
            objective=objective.strip(),
            steps=tuple(steps),
            nodes=tuple(nodes),
            contract=self.build_contract(user_request or objective.strip(), objective.strip(), tuple(steps), autonomy_mode),
        )
        # Validate DAG acyclicity and detect conflicting parallel writes.
        _ = plan.topological_batches()
        self._check_write_conflicts(nodes)
        self._check_terminal_duplicates(nodes)
        return plan

    @staticmethod
    def _check_write_conflicts(nodes: list[PlanNode]) -> None:
        """Detect independent steps writing to the same target path without a dependency ordering."""
        write_targets: list[tuple[PlanNode, str]] = []
        for node in nodes:
            if node.side_effect in {"local_write", "destructive"}:
                target = str(
                    node.action.arguments.get("path")
                    or node.action.arguments.get("destination")
                    or node.action.arguments.get("archive_path")
                    or ""
                ).strip().casefold()
                if target:
                    write_targets.append((node, target))

        # Transitive reachability helper.
        dep_lookup = {n.step_id: set(n.depends_on) for n in nodes}

        def _reaches(src: str, dst: str, visited: set[str] | None = None) -> bool:
            seen = visited or set()
            if dst in dep_lookup.get(src, set()):
                return True
            for parent in dep_lookup.get(src, set()):
                if parent not in seen:
                    seen.add(parent)
                    if _reaches(parent, dst, seen):
                        return True
            return False

        for i, (n1, t1) in enumerate(write_targets):
            for n2, t2 in write_targets[i + 1 :]:
                if t1 == t2 and not (_reaches(n1.step_id, n2.step_id) or _reaches(n2.step_id, n1.step_id)):
                    raise PlanningError(
                        f"Conflicting unordered writes to '{t1}' between '{n1.step_id}' and '{n2.step_id}'"
                    )

    @staticmethod
    def _check_terminal_duplicates(nodes: list[PlanNode]) -> None:
        """Prevent a plan from opening multiple terminal windows at once."""
        terminal_aliases = {"terminal", "windows terminal", "command prompt", "powershell", "cmd", "wt", "cmd.exe", "powershell.exe", "wt.exe"}
        count = 0
        for node in nodes:
            if node.action.tool == "open_application":
                name = str(node.action.arguments.get("name", "")).strip().casefold()
                if name in terminal_aliases or "terminal" in name or "powershell" in name or name in {"cmd", "wt"}:
                    count += 1
                    if count > 1:
                        raise PlanningError("Plan would open multiple terminal windows; only one terminal open per plan is allowed")

    @staticmethod
    def _default_agent_for_tool(tool: str) -> str:
        if tool in {"polyglot_verify", "verify_release"}:
            return "testing"
        if tool.startswith("workspace_") or tool in {
            "code_inspect",
            "inspect_repository_imports",
            "run_project_tests",
            "run_linter",
            "run_type_checker",
            "build_project",
            "iterate_project",
            "package_project",
            "write_code",
        }:
            return "coding"
        if tool.startswith("knowledge_") or tool in {"search_files", "search_file_content", "list_directory"}:
            return "research"
        if tool in {"memory_search", "remember_preference", "list_preferences", "clear_memory"}:
            return "memory"
        if tool in {"system_info", "help", "hardware_profile"}:
            return "system_monitor"
        return "execution"


@dataclass(frozen=True, slots=True)
class ClarificationAnalysis:
    ambiguous: bool
    ambiguities: tuple[str, ...]
    questions: tuple[dict[str, str], ...]
    contract: ObjectiveContract


class ClarificationEngine:
    """Interactive goal clarification engine that turns ambiguous goals into explicit contracts."""

    def __init__(self, database: Any | None = None) -> None:
        self.database = database
        if database is not None and callable(getattr(database, "ensure_migrated", None)):
            database.ensure_migrated()

    def analyze(
        self,
        user_request: str,
        *,
        autonomy_mode: str = "APPROVED_PLAN",
        permitted_workspaces: tuple[str, ...] = (),
    ) -> ClarificationAnalysis:
        contract = Planner.understand_request(
            user_request,
            autonomy_mode=autonomy_mode,
            permitted_workspaces=permitted_workspaces,
        )
        questions: list[dict[str, str]] = []
        for idx, issue in enumerate(contract.ambiguities, 1):
            low = issue.lower()
            if "internet" in low or "offline" in low:
                questions.append(
                    {
                        "id": f"q_{idx}",
                        "field": "network_policy",
                        "question": "Should this objective run strictly offline using local files/models only, or use live public web search?",
                    }
                )
            elif "destination" in low or "specification" in low:
                questions.append(
                    {
                        "id": f"q_{idx}",
                        "field": "project_target_and_spec",
                        "question": "Which approved folder should hold the project (e.g. Documents/my_app), and what core features should it include?",
                    }
                )
            elif "target file" in low or "path is missing" in low:
                questions.append(
                    {
                        "id": f"q_{idx}",
                        "field": "target_path",
                        "question": "Please specify the exact target path inside an approved root (such as Documents/...).",
                    }
                )
            else:
                questions.append(
                    {
                        "id": f"q_{idx}",
                        "field": f"detail_{idx}",
                        "question": f"Please clarify: {issue}",
                    }
                )
        return ClarificationAnalysis(
            ambiguous=bool(contract.ambiguities),
            ambiguities=contract.ambiguities,
            questions=tuple(questions),
            contract=contract,
        )

    def create_session(self, analysis: ClarificationAnalysis) -> str:
        if self.database is None:
            raise RuntimeError("ClarificationEngine requires a Database to persist sessions")
        session_id = uuid.uuid4().hex[:16]
        self.database.execute(
            """INSERT INTO clarification_sessions(
                session_id, user_request, autonomy_mode, ambiguities_json,
                questions_json, contract_json, state
            ) VALUES(?, ?, ?, ?, ?, ?, 'AWAITING_USER')""",
            (
                session_id,
                redact_text(analysis.contract.user_request)[:4000],
                analysis.contract.autonomy_mode,
                json.dumps(redact_value(list(analysis.ambiguities)), ensure_ascii=False),
                json.dumps(redact_value(list(analysis.questions)), ensure_ascii=False),
                json.dumps(redact_value(analysis.contract.to_dict()), ensure_ascii=False),
            ),
        )
        return session_id

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        if self.database is None:
            return None
        row = self.database.fetch_one(
            "SELECT * FROM clarification_sessions WHERE session_id = ?", (session_id,)
        )
        if row is None:
            return None
        out = dict(row)
        out["ambiguities"] = json.loads(out.get("ambiguities_json") or "[]")
        out["questions"] = json.loads(out.get("questions_json") or "[]")
        out["answers"] = json.loads(out.get("answers_json") or "{}")
        return redact_value(out)

    def resolve_session(
        self, session_id: str, answers: dict[str, str] | str
    ) -> dict[str, Any]:
        """Merge owner clarification answers into a disambiguated request ready for planning."""
        if self.database is None:
            raise RuntimeError("ClarificationEngine requires a Database to resolve sessions")
        row = self.database.fetch_one(
            "SELECT * FROM clarification_sessions WHERE session_id = ?", (session_id,)
        )
        if row is None:
            raise PlanningError(f"Clarification session '{session_id}' not found")
        if str(row["state"]) != "AWAITING_USER":
            raise PlanningError(f"Clarification session '{session_id}' is already {row['state']}")

        if isinstance(answers, str):
            clean_ans = {"owner_clarification": redact_text(answers.strip())[:2000]}
        elif isinstance(answers, dict):
            clean_ans = {
                str(k)[:64]: redact_text(str(v).strip())[:1000]
                for k, v in answers.items()
                if str(v).strip()
            }
        else:
            raise PlanningError("Clarification answers must be a non-empty string or object")
        if not clean_ans:
            raise PlanningError("At least one non-empty clarification answer is required")

        clarification_clause = "; ".join(f"{k}: {v}" for k, v in sorted(clean_ans.items()))
        resolved_request = f"{row['user_request']} [Owner clarification — {clarification_clause}]"[:4000]
        updated_contract = Planner.understand_request(
            resolved_request, autonomy_mode=str(row["autonomy_mode"])
        )
        self.database.execute(
            """UPDATE clarification_sessions
               SET answers_json = ?, resolved_request = ?, contract_json = ?,
                   state = 'RESOLVED', updated_at = datetime('now')
               WHERE session_id = ? AND state = 'AWAITING_USER'""",
            (
                json.dumps(clean_ans, ensure_ascii=False),
                resolved_request,
                json.dumps(redact_value(updated_contract.to_dict()), ensure_ascii=False),
                session_id,
            ),
        )
        return {
            "session_id": session_id,
            "state": "RESOLVED",
            "resolved_request": resolved_request,
            "contract": updated_contract.to_dict(),
        }
