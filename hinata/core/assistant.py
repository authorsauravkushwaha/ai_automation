"""Composition root shared by terminal and PySide6 front ends."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from hinata.agents.registry import AgentRegistry
from hinata.automation.app_control import AppControl
from hinata.automation.file_manager import FileManager
from hinata.automation.jarvis_cockpit import DesktopCockpit, JarvisOverrideController
from hinata.automation.system_info import SystemInfo
from hinata.automation.web_search import WebSearchEngine
from hinata.automation.windows_control import WindowsControl
from hinata.automation.workspace import WorkspaceManager
from hinata.config import HinataConfig, load_config
from hinata.core.assets import OfflineAssetManager
from hinata.core.errors import TaskBudget
from hinata.core.intent_parser import IntentParser
from hinata.core.llm_manager import LLMManager
from hinata.core.memory import Memory
from hinata.core.observability import TraceRecorder
from hinata.core.ollama_service import OllamaService
from hinata.core.orchestrator import Orchestrator
from hinata.core.permissions import PermissionManager
from hinata.core.personality import PersonalityManager
from hinata.core.planner import AUTONOMY_MODES, Planner
from hinata.core.providers import HardwareCapabilityService
from hinata.core.reasoning import ReflectionStore, ThinkingEngine
from hinata.core.tool_registry import ToolRegistry
from hinata.core.types import ActionRequest, AssistantResponse
from hinata.database.database import Database
from hinata.knowledge.embeddings import OllamaEmbeddings
from hinata.knowledge.index import KnowledgeIndex, ThrottledKnowledgeWatcher
from hinata.security.action_validator import ActionValidator
from hinata.security.authentication import Authentication
from hinata.security.local_protection import LocalVault
from hinata.security.offline_guard import OfflineGuard
from hinata.speech.microphone import Microphone
from hinata.speech.speaker_recognition import SpeakerRecognition
from hinata.speech.speech_to_text import SpeechToText
from hinata.speech.text_to_speech import TextToSpeech
from hinata.speech.voice_pipeline import VoicePipeline, VoiceResult
from hinata.speech.wake_word import WakeWordDetector, WakeWordService
from hinata.tasks.playbooks import PlaybookManager
from hinata.tasks.scheduler import TaskScheduler
from hinata.tasks.store import TaskStateError, TaskStore


class HinataAssistant:
    def __init__(
        self, config: HinataConfig | None = None, *,
        llm_enabled: bool | None = None, ultron_enabled: bool | None = None,
    ) -> None:
        self.config = config or load_config()
        self._requested_ultron_override = ultron_enabled
        self._requested_llm_enabled = llm_enabled
        self._requested_thinking_mode = self.config.thinking.mode
        self._requested_thinking_enabled = self.config.thinking.enabled
        self._requested_autonomy_mode = self.config.agentic.autonomy_mode
        self._runtime_resolution_lock = threading.RLock()
        self._runtime_resolution_cache: dict[str, Any] | None = None
        self._runtime_resolution_cached_at = 0.0
        self._persisted_config_snapshot: dict[str, Any] = {}
        self._ultron_previous: tuple[str, bool, str] | None = None
        self._ultron_applied: tuple[str, bool, str] | None = None
        self._log_handler: RotatingFileHandler | None = None
        self.config.ensure_private_directories()
        self._configure_logging()
        self.vault = (
            LocalVault(self.config.data_dir, enabled=True)
            if self.config.security.encrypt_at_rest
            else None
        )
        self.offline_guard = OfflineGuard(
            strict_offline=self.config.security.strict_offline,
            online_mode_enabled=self.config.security.online_mode_enabled,
            allowed_online_domains=self.config.security.allowed_online_domains,
        )
        if self.config.security.strict_offline:
            self.offline_guard.install_socket_guard()

        self.database = Database(
            self.config.database_path,
            vault=self.vault,
            encryption_backend=self.config.security.database_encryption_backend,
        )
        self.ollama = OllamaService(self.config.ollama)

        def resolve_model_secret(name: str) -> str | None:
            row = self.database.get_setting("secret." + name)
            if not row:
                return None
            if self.vault is None:
                return None
            try:
                return self.vault.unprotect_text(row, context="secret:" + name)
            except Exception:
                return None

        self.llm = LLMManager(
            self.config.ollama, self.ollama, secret_resolver=resolve_model_secret,
            online_mode_enabled=self.config.security.online_mode_enabled,
            allowed_online_domains=self.config.security.allowed_online_domains,
        )
        self.embeddings = (
            OllamaEmbeddings(self.llm, self.config.ollama.embedding_model)
            if self.config.ollama.provider == "ollama" and self.config.ollama.enabled else None
        )
        self.memory = Memory(
            self.database,
            self.config.memory.conversation_limit,
            embeddings=self.embeddings if self.config.ollama.enabled else None,
        )
        self.personality = PersonalityManager(
            self.database, self.config.personality.mode,
            default_user_name=self.config.personality.user_name,
        )
        saved_voice_gender = self.database.get_setting("ui.voice_gender")
        if saved_voice_gender in {"female", "male", "any"}:
            self.config.speech.tts_voice_gender = saved_voice_gender
        saved_web_search = self.database.get_setting("ui.web_search_enabled")
        if saved_web_search is not None:
            self.config.security.web_search_enabled = saved_web_search == "true"
        self.authentication = Authentication(self.database)
        self.validator = ActionValidator()
        self.parser = IntentParser(self.validator)
        self.planner = Planner(self.validator)
        self.override_controller = JarvisOverrideController()
        self.permissions = PermissionManager(
            self.authentication, override_controller=self.override_controller
        )
        self.files = FileManager(self.config.security)
        self.cockpit = DesktopCockpit(self.files)
        # Identity vault + web automation (local, no cloud)
        from hinata.automation.communication_center import CommunicationCenter
        from hinata.automation.dev_assistant import DevAssistant
        from hinata.automation.file_wizard import FileWizard
        from hinata.automation.research_synthesizer import ResearchSynthesizer
        from hinata.automation.smart_scraper import SmartScraper
        from hinata.automation.system_tuner import SystemTuner
        from hinata.automation.web_automation import WebAutomation
        from hinata.core.identity_vault import IdentityVault
        self.identity_vault = IdentityVault(self.database)
        self.web_automation = WebAutomation(files=self.files, windows=WindowsControl(), vault=self.vault)
        self.smart_scraper = SmartScraper(files=self.files)
        self.file_wizard = FileWizard(files=self.files)
        self.comm_center = CommunicationCenter(database=self.database, files=self.files, vault=self.vault)
        self.system_tuner = SystemTuner(files=self.files, system=SystemInfo())
        self.researcher = ResearchSynthesizer(web_search=None, llm=self.llm)  # web_search injected later via orchestrator if needed
        # ``workspaces`` is created a few lines below; hand it over afterwards so
        # ``DevAssistant`` can resolve a registered workspace *id*. It used to be
        # constructed with None ("injected via orchestrator" never happened),
        # so every ``git_*``/``code_review`` call failed for workspace ids.
        self.dev_assistant = DevAssistant(files=self.files, workspace_manager=None)
        self.knowledge = KnowledgeIndex(self.database, self.files, self.embeddings)
        self.knowledge_watcher = ThrottledKnowledgeWatcher(self.knowledge)
        self.tasks = TaskStore(self.database, max_revisions=self.config.agentic.max_replans)
        self.playbooks = PlaybookManager(self.database, self.planner, self.tasks)
        self.scheduler = TaskScheduler(self.database)
        self.workspaces = WorkspaceManager(self.database, self.config.security.allowed_roots)
        self.dev_assistant.workspaces = self.workspaces
        self.tool_registry = ToolRegistry(self.database)
        self.agent_registry = AgentRegistry(
            self.database,
            max_delegation_depth=self.config.agentic.max_delegation_depth,
            max_parallel_readonly=self.config.agentic.max_parallel_readonly,
        )
        self.tracer = TraceRecorder(self.database)
        self.assets = OfflineAssetManager(self.database, self.config)
        self.hardware = HardwareCapabilityService()

        budget = TaskBudget(
            max_iterations=self.config.agentic.max_iterations,
            max_steps=self.config.agentic.max_plan_steps,
            max_duration_seconds=self.config.agentic.max_duration_seconds,
            max_model_calls=self.config.agentic.max_model_calls,
            max_tool_calls=self.config.agentic.max_tool_calls,
            max_replans=self.config.agentic.max_replans,
            per_tool_timeout_seconds=self.config.agentic.per_tool_timeout_seconds,
        )
        self.thinking = ThinkingEngine(
            self.llm,
            mode=self.config.thinking.mode,
            reflections=ReflectionStore(self.memory),
            max_seconds=self.config.thinking.max_seconds,
            max_model_calls=self.config.thinking.max_model_calls,
            require_min_confidence=self.config.thinking.require_min_confidence,
        )
        self.orchestrator = Orchestrator(
            validator=self.validator,
            parser=self.parser,
            planner=self.planner,
            llm=self.llm,
            memory=self.memory,
            personality=self.personality,
            permissions=self.permissions,
            apps=AppControl(
                self.config.applications,
                discover_installed=self.config.security.discover_installed_apps,
            ),
            files=self.files,
            web_search=WebSearchEngine(
                enabled=self.config.security.web_search_enabled,
                strict_offline=self.config.security.strict_offline,
                offline_guard=self.offline_guard,
            ),
            knowledge=self.knowledge,
            tasks=self.tasks,
            workspace_manager=self.workspaces,
            tool_registry=self.tool_registry,
            agent_registry=self.agent_registry,
            tracer=self.tracer,
            cockpit=self.cockpit,
            autonomy_mode=self.config.agentic.autonomy_mode,
            default_budget=budget,
            quarantine_dir=self.config.data_dir / "quarantine",
            online_mode_enabled=self.config.security.online_mode_enabled,
            windows=WindowsControl(),
            system=SystemInfo(),
            llm_enabled=(
                (self.config.ollama.enabled or self.config.ollama.provider == "openai_compatible")
                if llm_enabled is None else llm_enabled
            ),
            pull_missing_model=self.config.ollama.auto_pull,
            web_automation=self.web_automation,
            identity_vault=self.identity_vault,
            smart_scraper=self.smart_scraper,
            file_wizard=self.file_wizard,
            comm_center=self.comm_center,
            system_tuner=self.system_tuner,
            researcher=self.researcher,
            dev_assistant=self.dev_assistant,
            thinking=self.thinking,
            thinking_enabled=(
                self.config.thinking.enabled
                and ((self.config.ollama.enabled or self.config.ollama.provider == "openai_compatible")
                     if llm_enabled is None else llm_enabled)
                and self.config.thinking.mode != "off"
            ),
        )
        self.microphone = Microphone(self.config.speech.microphone, self.config.speech.sample_rate)
        self.stt = SpeechToText(self.config.speech)
        self.speaker = SpeakerRecognition(self.config.speech, self.config.speaker_directory)
        self.voice = VoicePipeline(self.microphone, self.stt, self.speaker)
        self.tts = TextToSpeech(self.config.speech)
        self.wake_word = WakeWordDetector(self.config.wake_word)
        self.wake_service = WakeWordService(self.wake_word, self.config.speech.microphone)
        from hinata.speech.multimodal import LocalVisionAdapter, VoiceDiagnostics
        self.voice_diagnostics = VoiceDiagnostics(
            self.config.speech, self.microphone, self.stt, self.tts, self.speaker
        )
        self.vision = LocalVisionAdapter(self.files, self.llm)
        self._persisted_config_snapshot = {
            "known": self.config.source_path is not None,
            "source_path": str(self.config.source_path) if self.config.source_path else "",
            "inference_enabled": self.config.ollama.enabled,
            "thinking_enabled": self.config.thinking.enabled,
            "thinking_mode": self.config.thinking.mode,
            "ultron_enabled": self.config.agentic.ultron_enabled,
            "autonomy_mode": self.config.agentic.autonomy_mode,
            "provider": self.config.ollama.provider,
            "model": (self.config.ollama.api_model if self.config.ollama.provider == "openai_compatible"
                      else self.config.ollama.model),
        }
        # Apply at the shared composition root, including desktop/voice entry points.
        self.set_ultron_mode(
            self.config.agentic.ultron_enabled if ultron_enabled is None else ultron_enabled
        )
        if self.config.agentic.watch_triggers_enabled:
            self.orchestrator.start_watch_background(
                poll_seconds=self.config.agentic.watch_poll_seconds
            )

    def _configure_logging(self) -> None:
        root = logging.getLogger("hinata")
        for existing in list(root.handlers):
            if isinstance(existing, RotatingFileHandler):
                root.removeHandler(existing)
                existing.close()
        root.setLevel(logging.INFO)
        handler = RotatingFileHandler(
            self.config.log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
        root.propagate = False
        self._log_handler = handler

    def process_text(self, text: str, *, autonomy_mode: str | None = None,
                     budget_tracker: Any = None) -> AssistantResponse:
        return self.orchestrator.process(text, source="text", autonomy_mode=autonomy_mode,
                                         budget_tracker=budget_tracker)

    def run_autonomous_goal(self, objective: str, **kwargs: Any) -> Any:
        return self.orchestrator.run_autonomous_goal(objective, **kwargs)

    def start_autonomous_goal(self, objective: str, **kwargs: Any) -> dict[str, Any]:
        return self.orchestrator.start_autonomous_goal(objective, **kwargs)

    def run_specialist_goal(self, *, agent_id: str, objective: str, **kwargs: Any) -> dict[str, Any]:
        return self.orchestrator.run_specialist_goal(agent_id=agent_id, objective=objective, **kwargs)

    def runtime_observability_snapshot(self) -> dict[str, Any]:
        return self.orchestrator.runtime_observability_snapshot()

    def _invalidate_runtime_resolution(self) -> None:
        with self._runtime_resolution_lock:
            self._runtime_resolution_cache = None
            self._runtime_resolution_cached_at = 0.0

    def _hardware_thinking_default(self) -> tuple[str, dict[str, Any]]:
        """Select a conservative default from detected capacity, never over an explicit mode."""
        try:
            detected = self.hardware.detect()
        except Exception as exc:
            return "quick", {"profile_name": "unknown", "probe_error": type(exc).__name__}
        profile = detected.get("recommended_profile", {})
        name = str(profile.get("profile_name", "conservative_cpu"))
        mode = {"accelerated": "deep", "balanced": "balanced"}.get(name, "quick")
        return mode, {"profile_name": name, "notes": str(profile.get("notes", ""))[:240]}

    def resolve_runtime_configuration(
        self, *, refresh: bool = False, probe_model: bool = True,
    ) -> dict[str, Any]:
        """Resolve requested, loaded, effective, hardware, model, and safety state once.

        Model readiness is a live bounded probe for Ollama. The OpenAI-compatible
        provider can only be marked configured here; its endpoint is not probed by
        a status request, so the UI never presents it as verified-ready.
        """
        now = time.monotonic()
        with self._runtime_resolution_lock:
            if (probe_model and not refresh and self._runtime_resolution_cache is not None
                    and now - self._runtime_resolution_cached_at < 3.0):
                return json.loads(json.dumps(self._runtime_resolution_cache))

        provider = self.config.ollama.provider
        llm_enabled = bool(self.orchestrator.llm_enabled)
        if not llm_enabled:
            model = {"provider": provider, "configured": True, "ready": False, "state": "inference_disabled"}
        elif not probe_model:
            model = {"provider": provider, "configured": True, "ready": None, "state": "not_checked"}
        elif provider == "openai_compatible":
            try:
                status = self.llm.status()
                configured = bool(status.get("available") and status.get("installed"))
            except Exception:
                configured = False
            model = {
                "provider": provider, "configured": configured, "ready": None,
                "state": "configured_unverified" if configured else "configuration_unavailable",
                "model": self.config.ollama.api_model,
                "readiness_note": "Remote endpoint health is not probed by status; readiness remains unverified.",
            }
        else:
            try:
                status = self.llm.status()
                ready = bool(status.get("available") and status.get("installed"))
                state = "ready" if ready else ("model_missing" if status.get("available") else "service_unavailable")
                model = {
                    "provider": provider, "configured": True, "ready": ready, "state": state,
                    "model": str(status.get("model", self.config.ollama.model)),
                    "installed": bool(status.get("installed")),
                }
            except Exception as exc:
                model = {"provider": provider, "configured": True, "ready": False,
                         "state": "probe_failed", "probe_error": type(exc).__name__}

        configured_thinking = bool(self.config.thinking.enabled and self.thinking.mode != "off")
        effective_thinking = bool(self.orchestrator.thinking_enabled and self.orchestrator.thinking_active)
        operational = bool(configured_thinking and effective_thinking and model.get("ready") is True)
        try:
            detected = self.hardware.detect()
            hw_profile = detected.get("recommended_profile", {})
            hardware = {
                "profile_name": str(hw_profile.get("profile_name", "unknown")),
                "total_ram_gb": hw_profile.get("total_ram_gb"),
                "recommended_context_tokens": hw_profile.get("recommended_context_tokens"),
                "gpu": detected.get("gpu", {}).get("available", False),
            }
        except Exception as exc:
            hardware = {"profile_name": "unknown", "probe_error": type(exc).__name__}

        requested_ultron = (self.config.agentic.ultron_enabled if self._requested_ultron_override is None
                            else self._requested_ultron_override)
        resolution = {
            "requested": {
                "ultron_enabled": requested_ultron,
                "inference_enabled": (self.config.ollama.enabled if self._requested_llm_enabled is None
                                      else self._requested_llm_enabled),
                "thinking_enabled": self._requested_thinking_enabled,
                "thinking_mode": self._requested_thinking_mode,
                "autonomy_mode": self._requested_autonomy_mode,
            },
            "persisted": dict(self._persisted_config_snapshot),
            "effective": {
                "ultron_enabled": self._ultron_previous is not None,
                "inference_enabled": bool(self.orchestrator.llm_enabled),
                "thinking_enabled": effective_thinking,
                "thinking_operational": operational,
                "thinking_mode": self.thinking.mode,
                "autonomy_mode": self.orchestrator.autonomy_mode,
            },
            "hardware": hardware,
            "model": model,
            "safety": {
                "strict_offline": self.config.security.strict_offline,
                "autonomy_mode": self.orchestrator.autonomy_mode,
                "approval_and_pin_gates": "enforced by central permission manager",
            },
            "temporary_overrides": {
                "ultron_session_preset": self._ultron_previous is not None,
                "cli_ultron_override": self._requested_ultron_override,
            },
        }
        with self._runtime_resolution_lock:
            self._runtime_resolution_cache = resolution
            self._runtime_resolution_cached_at = time.monotonic()
        return json.loads(json.dumps(resolution))

    def set_ultron_mode(self, enabled: bool) -> dict[str, Any]:
        """Owner-only session preset; never grants approvals or raises budgets."""
        if enabled:
            if self._ultron_previous is None:
                self._ultron_previous = (
                    self.thinking.mode, self.orchestrator.thinking_enabled,
                    self.orchestrator.autonomy_mode,
                )
            # An explicitly saved or non-default in-memory choice remains owner-controlled.
            if self.config.explicit_thinking_mode or self.config.thinking.mode not in {"off", "balanced"}:
                mode = self.config.thinking.mode
            else:
                mode, _ = self._hardware_thinking_default()
            self.set_thinking_mode(mode, _record_request=False)
            autonomy = self.config.agentic.autonomy_mode
            if not self.config.explicit_autonomy_mode and autonomy not in {"SUGGEST_ONLY", "APPROVAL_EACH_STEP"}:
                autonomy = "OFFLINE_AUTONOMY" if self.config.security.strict_offline else "LOW_RISK_AUTONOMY"
            self.orchestrator.set_autonomy_mode(autonomy)
            self._ultron_applied = (self.thinking.mode, self.orchestrator.thinking_enabled, autonomy)
        elif self._ultron_previous is not None:
            mode, thinking_enabled, autonomy = self._ultron_previous
            applied = self._ultron_applied
            if applied and (self.thinking.mode, self.orchestrator.thinking_enabled) == applied[:2]:
                self.thinking.set_mode(mode)
                self.orchestrator.thinking_enabled = thinking_enabled
            if applied and self.orchestrator.autonomy_mode == applied[2]:
                self.orchestrator.set_autonomy_mode(autonomy)
            self._ultron_previous = None
            self._ultron_applied = None
        self._invalidate_runtime_resolution()
        return self.ultron_status()

    def ultron_status(self, resolution: dict[str, Any] | None = None) -> dict[str, Any]:
        resolution = resolution or self.resolve_runtime_configuration()
        return {
            "enabled": self._ultron_previous is not None,
            "scope": "session only",
            "model_readiness": resolution["model"]["state"],
            "model_ready": resolution["model"]["ready"],
            "thinking_configured": bool(self.config.thinking.enabled and self.thinking.mode != "off"),
            "thinking_enabled": bool(self.orchestrator.thinking_enabled),
            "modified": self._ultron_applied is not None and self._ultron_applied != (self.thinking.mode, self.orchestrator.thinking_enabled, self.orchestrator.autonomy_mode),
            "thinking_mode": self.thinking.mode,
            "deliberation_available": bool(resolution["effective"]["thinking_operational"]),
            "autonomy_mode": self.orchestrator.autonomy_mode,
            "configuration_resolution": resolution,
            "limits": asdict(self.orchestrator.default_budget),
            "limit_scope": "Request counters and cooperative deadlines; token estimates, not OS memory/thread isolation",
            "approval_policy": "Unchanged: confirmation/PIN gates remain active; revised plans need approval.",
            "scheduler_policy": "Each saved job keeps its own autonomy; Ultron does not upgrade existing jobs.",
        }

    def run_scheduled_task(self, row: dict[str, Any]) -> dict[str, Any]:
        """Run without interactive approval; the scheduler parks requests for review."""
        mode = str(row.get("autonomy_mode") or "SUGGEST_ONLY")
        if mode not in AUTONOMY_MODES:
            return {"status": "invalid", "task_id": ""}
        from hinata.core.errors import BudgetTracker
        from hinata.tasks.scheduler import validated_budget

        overrides = validated_budget(json.loads(str(row.get("budget_json") or "{}")))
        base = self.orchestrator.default_budget
        limits = replace(base, **{key: min(value, getattr(base, key)) for key, value in overrides.items()})
        response = self.process_text(str(row["request_text"]), autonomy_mode=mode,
                                             budget_tracker=BudgetTracker(limits))
        status = response.status if response.success or response.status != "completed" else "failed"
        return {"status": status, "success": response.success, "task_id": str(response.data.get("task_id", "")),
                "review": {"message": response.text[:1000], "tool": response.action.tool if response.action else "",
                           "arguments": response.action.arguments if response.action else {},
                           "requires_fresh_owner_approval": response.needs_confirmation or response.needs_pin}}

    def set_autonomy_mode(self, mode: str) -> str:
        """Set the validated session autonomy policy without changing safety gates."""
        resolved = self.orchestrator.set_autonomy_mode(mode)
        self.config.agentic.autonomy_mode = resolved
        self.config.explicit_autonomy_mode = True
        self._requested_autonomy_mode = resolved
        self._invalidate_runtime_resolution()
        return resolved

    def set_runtime_llm_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("Inference enablement must be a boolean")
        self._requested_llm_enabled = enabled
        self.orchestrator.llm_enabled = enabled
        self.orchestrator.thinking_enabled = bool(
            enabled and self.config.thinking.enabled and self.thinking.mode != "off"
        )
        self._invalidate_runtime_resolution()

    def set_thinking_enabled(self, enabled: bool) -> bool:
        if type(enabled) is not bool:
            raise ValueError("Thinking enablement must be a boolean")
        self.config.thinking.enabled = enabled
        self._requested_thinking_enabled = enabled
        self.orchestrator.thinking_enabled = bool(
            enabled and self.orchestrator.llm_enabled and self.thinking.mode != "off"
        )
        self._invalidate_runtime_resolution()
        return self.orchestrator.thinking_enabled

    def set_thinking_mode(self, mode: str, *, _record_request: bool = True) -> str:
        """Change the session thinking profile; persistence is an explicit separate action."""
        resolved = self.thinking.set_mode(mode)
        if _record_request:
            self._requested_thinking_mode = resolved
        self.orchestrator.thinking_enabled = bool(self.config.thinking.enabled and self.orchestrator.llm_enabled) and resolved != "off"
        self._invalidate_runtime_resolution()
        return resolved

    def thinking_status(self, resolution: dict[str, Any] | None = None) -> dict[str, Any]:
        status = self.thinking.status()
        resolution = resolution or self.resolve_runtime_configuration()
        status.update({
            "enabled": bool(resolution["effective"]["thinking_operational"]),
            "configured_enabled": bool(self.config.thinking.enabled and self.thinking.mode != "off"),
            "runtime_enabled": bool(self.orchestrator.thinking_enabled),
            "model_ready": resolution["model"]["ready"],
            "availability": resolution["model"]["state"],
            "configuration_resolution": resolution,
        })
        status["maximums"] = {
            "max_seconds": self.config.thinking.max_seconds,
            "max_model_calls": self.config.thinking.max_model_calls,
        }
        return status

    def process_voice(self, duration_seconds: float = 5.0) -> tuple[VoiceResult, AssistantResponse]:
        voice = self.voice.listen(duration_seconds)
        response = self.orchestrator.process(
            voice.text,
            source="voice",
            speaker_match=voice.speaker_match,
            speaker_required=voice.speaker_required,
        )
        return voice, response

    def execute_plan(
        self,
        actions: list[ActionRequest],
        *,
        source: str = "text",
        speaker_match: bool | None = None,
        speaker_required: bool = False,
        task_id: str | None = None,
        confirmed_plan: bool = False,
    ) -> AssistantResponse:
        return self.orchestrator.execute_plan(
            actions,
            source=source,
            speaker_match=speaker_match,
            speaker_required=speaker_required,
            task_id=task_id,
            confirmed_plan=confirmed_plan,
        )

    def resume_task(self, task_id: str) -> AssistantResponse:
        """Continue only the verified remainder of the exact, still-approved plan."""
        task = self.tasks.get(task_id)
        if task is None:
            return AssistantResponse("Task not found.", False, "invalid")
        try:
            plan = self.tasks.restore_approved_plan(task_id, self.planner)
        except (TaskStateError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return AssistantResponse(f"Task cannot be resumed safely: {exc}", False, "invalid")
        if not self.tasks.resume_paused_task(task_id, plan):
            return AssistantResponse(
                "Task cannot be resumed: approval may be expired or a step has an uncertain/non-retryable outcome.",
                False,
                "blocked",
                data={"task_id": task_id},
            )
        return self.orchestrator.execute_plan(
            list(plan.steps),
            source=str(task["source"]),
            task_id=task_id,
            plan_override=plan,
            resume_existing=True,
        )

    def reconcile_task(self, task_id: str) -> dict[str, Any]:
        return self.tasks.reconcile_interrupted_task(
            task_id, reconciler=self.orchestrator.reviewer.reconcile_single_effect
        )

    def review_task(self, task_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        task = self.tasks.get(task_id)
        if not task or task["state"] != "VERIFYING":
            raise ValueError("Task is not awaiting verification")
        candidate = {
            "type": "plan",
            "objective": task["objective"],
            "steps": [
                {"tool": step["tool"], "arguments": json.loads(step["arguments_json"])}
                for step in task["steps"]
            ],
        }
        plan = self.planner.validate(candidate)
        return task, [asdict(check) for check in self.orchestrator.reviewer.review(plan.steps)]

    def attest_task(self, task_id: str, evidence: str, *, satisfied: bool) -> bool:
        _, checks = self.review_task(task_id)
        if satisfied and any(check["status"] == "contradicted" for check in checks):
            raise ValueError("A postcondition is contradicted; task cannot be marked complete")
        return self.tasks.attest(task_id, evidence, satisfied=satisfied, checks=checks)

    def resume(
        self,
        action: ActionRequest,
        *,
        source: str = "text",
        speaker_match: bool | None = None,
        speaker_required: bool = False,
        pin: str | None = None,
    ) -> AssistantResponse:
        return self.orchestrator.resume(
            action,
            source=source,
            speaker_match=speaker_match,
            speaker_required=speaker_required,
            confirmed=True,
            pin=pin,
        )

    def enroll_owner(self, samples: list[Any]) -> dict[str, Any]:
        return self.speaker.enroll(samples)

    def engage_lockdown(self, reason: str = "Owner engaged Red Alert Lockdown") -> dict[str, Any]:
        """Immediately halt active operations and engage Red Alert Lockdown."""
        self.emergency_stop()
        state = self.override_controller.engage_lockdown(reason)
        self.tracer.record_event(
            run_id="tactical-override",
            agent_id="security_policy",
            event_type="lockdown_engaged",
            status="LOCKED_DOWN",
            payload={"reason": reason[:200]},
        )
        return state

    def release_lockdown(self, pin: str) -> dict[str, Any]:
        if not self.authentication.is_configured or not self.authentication.verify_pin(pin):
            raise PermissionError("Invalid or unconfigured owner PIN")
        state = self.override_controller.release_lockdown(pin_verified=True)
        self.tracer.record_event(
            run_id="tactical-override",
            agent_id="security_policy",
            event_type="lockdown_released",
            status="OK",
        )
        return state

    def activate_commander_mode(self, pin: str, *, minutes: int = 10, label: str = "Commander Session") -> dict[str, Any]:
        if not self.authentication.is_configured or not self.authentication.verify_pin(pin):
            raise PermissionError("Invalid or unconfigured owner PIN")
        state = self.override_controller.activate_commander_lease(
            pin_verified=True, minutes=minutes, label=label
        )
        self.tracer.record_event(
            run_id="tactical-override",
            agent_id="security_policy",
            event_type="commander_lease_activated",
            status="ACTIVE",
            payload={"minutes": minutes, "label": label[:120]},
        )
        return state

    def stand_down_commander_mode(self) -> dict[str, Any]:
        state = self.override_controller.stand_down()
        self.tracer.record_event(
            run_id="tactical-override",
            agent_id="security_policy",
            event_type="commander_lease_revoked",
            status="STANDARD",
        )
        return state

    def emergency_stop(self) -> None:
        """Stop speech/recording and request cooperative cancellation of the current action."""
        self.orchestrator.request_stop()
        if self.microphone.recording:
            self.microphone.cancel()
        self.tts.stop()
        self.wake_service.stop()
        self.wake_word.close()

    def status(self, *, check_model: bool = True) -> dict[str, Any]:
        import importlib.util

        from hinata.core.jarvis_models import select_optimal_fleet_pack
        from hinata.core.local_image import is_model_ready, model_directory
        from hinata.speech.replies import speaking_enabled
        from hinata.speech.text_to_speech import output_readiness

        hardware = self.hardware.detect()
        resolution = self.resolve_runtime_configuration(refresh=check_model, probe_model=check_model)
        model_status = self.llm.status() if check_model else {"model": self.config.ollama.model, "checked": False}
        return {
            "version": __import__("hinata").__version__,
            "schema_version": self.database.schema_version,
            "data_directory": str(self.config.data_dir),
            "database": str(self.config.database_path),
            "log": str(self.config.log_path),
            "allowed_roots": [str(path) for path in self.config.security.allowed_roots],
            "autonomy_mode": self.orchestrator.autonomy_mode,
            "thinking": self.thinking_status(resolution),
            "ultron": self.ultron_status(resolution),
            "tactical_override": self.override_controller.status(),
            "offline_policy": self.offline_guard.status(),
            "web_search": {
                "enabled": self.config.security.web_search_enabled,
                "strict_offline": self.config.security.strict_offline,
                "behavior": (
                    "blocked"
                    if self.config.security.strict_offline or not self.config.security.web_search_enabled
                    else "try_live_sources_then_use_local_fallback"
                ),
                "sources": ["DuckDuckGo", "Wikipedia", "GitHub", "OpenLibrary (when relevant)"],
            },
            "encryption_at_rest": self.vault is not None,
            "database_encryption": self.database.encryption_status(),
            "knowledge_index": self.knowledge.index_stats(),
            "audit_chain_intact": self.tracer.verify_integrity()["intact"],
            "pin_configured": self.authentication.is_configured,
            "speaker_enrolled": self.speaker.is_enrolled,
            "personality_mode": self.personality.mode.key,
            "speech_backend": self.config.speech.stt_backend,
            "tts_backend": self.config.speech.tts_backend,
            "voice_output": {
                **output_readiness(self.config.speech),
                "replies_enabled": speaking_enabled(self.config.interface, self.database),
                "last_error": self.tts.last_error,
            },
            "optional_packages": {
                name: importlib.util.find_spec(name) is not None
                for name in (
                    "PySide6",
                    "pypdf",
                    "numpy",
                    "faster_whisper",
                    "vosk",
                    "sounddevice",
                    "pyttsx3",
                    "resemblyzer",
                    "openwakeword",
                    "sqlcipher3",
                    "hnswlib",
                )
            },
            "model": model_status,
            "ollama_connection": self.llm.connect_status(),
            "hardware_profile": hardware,
            "recommended_ai_fleet": select_optimal_fleet_pack(hardware).to_dict(),
            "local_image_model_ready": is_model_ready(model_directory(self.config.data_dir)),
            "configured_model_roles": {
                "chat": (self.config.ollama.api_model if self.config.ollama.provider == "openai_compatible"
                         else self.config.ollama.model),
                "planner": self.config.ollama.planner_model,
                "coder": self.config.ollama.coding_model,
                "reviewer": self.config.ollama.reviewer_model,
                "vision": self.config.ollama.vision_model,
                "embedding": self.config.ollama.embedding_model,
            },
            "agents": self.agent_registry.health_snapshot(),
            "metrics": self.tracer.metrics_snapshot(),
            "wake_word_enabled": self.config.wake_word.enabled,
        }

    def fire_due_reminders(self, *, now_epoch: float | None = None) -> list[dict[str, Any]]:
        """Claim reminders whose time has arrived and report them.

        A reminder used to be written to the database and then never looked at
        again: no query selected due rows, so repeating reminders never repeated
        and one-shot reminders never fired. This is the single entry point the
        desktop window and the CLI poll.
        """
        fired = self.comm_center.fire_due_reminders(now_epoch=now_epoch)
        for reminder in fired:
            message = f"Reminder: {reminder['title']}"
            if reminder.get("message"):
                message += f" — {reminder['message']}"
            self.memory.add_message("assistant", message, "reminder")
        return fired

    def close(self) -> None:
        self.scheduler.stop_background()
        agent_workers_stopped = self.orchestrator.agent_runtime.stop(timeout=5.0)
        self.orchestrator.task_scheduler.stop_watch_background()
        self.knowledge_watcher.stop()
        with self.orchestrator._inflight_lock:
            active_tools = any(not future.done() for future in self.orchestrator._inflight_tools)
        if active_tools or not agent_workers_stopped or (self.scheduler._worker is not None and self.scheduler._worker.is_alive()):
            self.emergency_stop()
            logging.getLogger("hinata").warning("Unresolved worker at shutdown; retaining policy guards/resources until worker exits")
            return
        self.offline_guard.uninstall_socket_guard()
        if self.microphone.recording:
            self.microphone.cancel()
        self.tts.stop()
        self.stt.unload()
        self.speaker.unload()
        self.wake_service.stop()
        self.wake_word.close()
        if self._log_handler is not None:
            root = logging.getLogger("hinata")
            if self._log_handler in root.handlers:
                root.removeHandler(self._log_handler)
            self._log_handler.close()
            self._log_handler = None

    @property
    def log_path(self) -> Path:
        return self.config.log_path
