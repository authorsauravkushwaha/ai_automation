"""Validated, offline-only configuration for HINATA.

Configuration is read from ``config.toml`` in the checkout, or from the path in
``HINATA_CONFIG``. Local Ollama remains loopback-only; a compatible remote chat endpoint
is allowed only with explicit online mode, HTTPS, domain allowlisting, and encrypted credentials.
"""

from __future__ import annotations

import math
import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from hinata.security.offline_guard import validate_public_domain

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """Raised when configuration is invalid or unsafe."""


def _require_bool(value: Any, label: str) -> None:
    if not isinstance(value, bool):
        raise ConfigError(f"{label} must be a boolean")


def _require_finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ConfigError(f"{label} must be a finite number")
    return number


def _require_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} must be an integer")
    return int(value)


def _require_loopback_http_url(value: Any, label: str, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or len(value) > 300 or "\x00" in value:
        raise ConfigError(f"{label} must be a plain HTTP loopback URL")
    if allow_empty and not value:
        return
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ConfigError(f"{label} must be a plain HTTP loopback URL with a valid port") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ConfigError(f"{label} must be a plain HTTP loopback URL")


@dataclass(slots=True)
class OllamaConfig:
    enabled: bool = True
    provider: str = "ollama"  # ollama or openai_compatible
    api_base_url: str = ""
    api_model: str = ""
    api_key_secret_name: str = "openai_compatible_api_key"
    host: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:0.5b-instruct-q4_K_M"
    embedding_model: str = "nomic-embed-text"
    planner_model: str = ""
    coding_model: str = ""
    reviewer_model: str = ""
    vision_model: str = ""
    image_backend_url: str = "http://127.0.0.1:7860"
    allow_model_fallback: bool = True
    strict_model_pin: bool = False
    hardware_profile: str = "auto"  # auto, conservative_cpu, balanced, accelerated, lenovo_loq_i5
    timeout_seconds: int = 90
    max_tokens: int = 256
    context_tokens: int = 2048
    threads: int = 2
    temperature: float = 0.2
    keep_alive: str | int = "5m"
    # Start the loopback Ollama service automatically when it is not running.
    auto_start: bool = True
    # Download the configured model once if it is genuinely missing.
    auto_pull: bool = False

    def validate(self) -> None:
        if self.provider not in {"ollama", "openai_compatible"}:
            raise ConfigError("ollama.provider must be 'ollama' or 'openai_compatible'")
        if not isinstance(self.api_base_url, str) or len(self.api_base_url) > 500 or "\x00" in self.api_base_url or self.api_base_url != self.api_base_url.strip():
            raise ConfigError("ollama.api_base_url must be a valid bounded URL")
        if not isinstance(self.api_model, str) or len(self.api_model) > 150 or "\x00" in self.api_model or self.api_model != self.api_model.strip():
            raise ConfigError("ollama.api_model must be a bounded model name")
        if self.provider == "openai_compatible" and not self.api_model:
            raise ConfigError("ollama.api_model must name a remote model when using openai_compatible")
        if not isinstance(self.api_key_secret_name, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,80}", self.api_key_secret_name):
            raise ConfigError("ollama.api_key_secret_name must be a short secret identifier")
        _require_loopback_http_url(self.host, "ollama.host")
        _require_loopback_http_url(
            self.image_backend_url,
            "ollama.image_backend_url",
            allow_empty=True,
        )
        for label, value in (
            ("ollama.enabled", self.enabled),
            ("ollama.allow_model_fallback", self.allow_model_fallback),
            ("ollama.strict_model_pin", self.strict_model_pin),
            ("ollama.auto_start", self.auto_start),
            ("ollama.auto_pull", self.auto_pull),
        ):
            _require_bool(value, label)
        _model_pat = re.compile(r"[A-Za-z0-9._:/@+\-]{1,150}")
        for label, model_val in (
            ("ollama.model", self.model),
            ("ollama.planner_model", self.planner_model),
            ("ollama.coding_model", self.coding_model),
            ("ollama.reviewer_model", self.reviewer_model),
            ("ollama.vision_model", self.vision_model),
        ):
            if not isinstance(model_val, str) or len(model_val) > 150 or "\x00" in model_val or model_val != model_val.strip():
                raise ConfigError(f"{label} must be a local model name of at most 150 characters")
            if model_val and not _model_pat.fullmatch(model_val):
                raise ConfigError(f"{label} must be a local Ollama model tag (alphanum, ., _, :, -, /, @, +)")
        if not isinstance(self.embedding_model, str) or not self.embedding_model or len(self.embedding_model) > 150 or self.embedding_model != self.embedding_model.strip() or "\x00" in self.embedding_model:
            raise ConfigError("ollama.embedding_model must be a local model name of at most 150 characters")
        if not isinstance(self.hardware_profile, str) or self.hardware_profile not in {"auto", "conservative_cpu", "balanced", "accelerated", "lenovo_loq_i5", "low_memory"}:
            raise ConfigError("ollama.hardware_profile must be auto, conservative_cpu, balanced, accelerated, lenovo_loq_i5, or low_memory")
        for numeric_label, raw_value, low, high in (
            ("ollama.timeout_seconds", self.timeout_seconds, 1, 600),
            ("ollama.max_tokens", self.max_tokens, 16, 4096),
            ("ollama.context_tokens", self.context_tokens, 512, 8192),
            ("ollama.threads", self.threads, 1, 16),
        ):
            number = _require_int(raw_value, numeric_label)
            if not low <= number <= high:
                raise ConfigError(f"{numeric_label} must be between {low} and {high}")
        temperature = _require_finite_number(self.temperature, "ollama.temperature")
        if not 0.0 <= temperature <= 2.0:
            raise ConfigError("ollama.temperature must be between 0 and 2")
        if isinstance(self.keep_alive, bool) or not isinstance(self.keep_alive, (int, str)):
            raise ConfigError("ollama.keep_alive must be a duration string (e.g. '5m') or integer seconds")
        if isinstance(self.keep_alive, str) and (len(self.keep_alive) > 20 or "\x00" in self.keep_alive):
            raise ConfigError("ollama.keep_alive string must be at most 20 characters")
        if isinstance(self.keep_alive, int) and self.keep_alive < -1:
            raise ConfigError("ollama.keep_alive integer must be -1 or non-negative")


@dataclass(slots=True)
class SpeechConfig:
    microphone: str | int | None = None
    sample_rate: int = 16000
    stt_backend: str = "faster-whisper"
    language: str = "en"
    whisper_model: str = "tiny"
    whisper_compute_type: str = "int8"
    vosk_model_path: str = ""
    tts_backend: str = "pyttsx3"
    tts_voice: str = ""
    tts_voice_gender: str = "female"
    tts_rate: int = 165
    tts_volume: float = 0.92
    edge_tts_voice: str = "en-US-AriaNeural"
    piper_executable: str = ""
    piper_model: str = ""
    piper_config: str = ""
    speaker_profile: str = "owner"
    speaker_threshold: float = 0.75

    def validate(self) -> None:
        if self.stt_backend not in {"faster-whisper", "vosk"}:
            raise ConfigError("speech.stt_backend must be 'faster-whisper' or 'vosk'")
        if self.language not in {"en", "hi", "fr", "de"}:
            raise ConfigError("speech.language must be en, hi, fr, or de")
        if self.tts_backend not in {"pyttsx3", "edge-tts", "piper"}:
            raise ConfigError("speech.tts_backend must be 'pyttsx3', 'edge-tts', or 'piper'")
        if self.tts_voice_gender not in {"female", "male", "any"}:
            raise ConfigError("speech.tts_voice_gender must be 'female', 'male', or 'any'")
        tts_rate = _require_int(self.tts_rate, "speech.tts_rate")
        if not 100 <= tts_rate <= 250:
            raise ConfigError("speech.tts_rate must be between 100 and 250")
        if isinstance(self.tts_volume, bool) or not isinstance(self.tts_volume, (int, float)) or not 0.1 <= float(self.tts_volume) <= 1.0:
            raise ConfigError("speech.tts_volume must be between 0.1 and 1.0")
        if not isinstance(self.edge_tts_voice, str) or len(self.edge_tts_voice) > 100 or "\x00" in self.edge_tts_voice:
            raise ConfigError("speech.edge_tts_voice must be a valid voice name")
        if self.sample_rate != 16000:
            raise ConfigError("Only a 16000 Hz microphone stream is supported by this build")
        speaker_threshold = _require_finite_number(self.speaker_threshold, "speech.speaker_threshold")
        if not 0.0 <= speaker_threshold <= 1.0:
            raise ConfigError("speech.speaker_threshold must be between 0 and 1")
        for label, value in (
            ("speech.whisper_model", self.whisper_model),
            ("speech.whisper_compute_type", self.whisper_compute_type),
            ("speech.vosk_model_path", self.vosk_model_path),
            ("speech.tts_voice", self.tts_voice),
            ("speech.piper_executable", self.piper_executable),
            ("speech.piper_model", self.piper_model),
            ("speech.piper_config", self.piper_config),
            ("speech.speaker_profile", self.speaker_profile),
        ):
            if not isinstance(value, str) or len(value) > 1024 or "\x00" in value:
                raise ConfigError(f"{label} must be a string of at most 1024 characters")
        if self.microphone is not None and (
            isinstance(self.microphone, bool)
            or not isinstance(self.microphone, (str, int))
        ):
            raise ConfigError("speech.microphone must be a string, integer index, or null")


@dataclass(slots=True)
class SecurityConfig:
    allowed_roots: list[Path] = field(default_factory=list)
    text_extensions: list[str] = field(
        default_factory=lambda: [
            ".txt", ".md", ".log", ".json", ".csv", ".py",
            ".js", ".ts", ".tsx", ".jsx", ".html", ".css",
            ".c", ".cpp", ".h", ".hpp", ".cs", ".java",
            ".rs", ".go", ".kt", ".swift", ".php", ".rb",
            ".sql", ".sh", ".ps1", ".yaml", ".yml", ".toml",
            ".xml", ".dart", ".lua", ".r", ".scala",
        ]
    )
    max_read_bytes: int = 1_000_000
    search_timeout_seconds: float = 5.0
    search_max_directories: int = 10_000
    encrypt_at_rest: bool = False
    database_encryption_backend: str = "envelope"  # envelope, sqlcipher, auto
    strict_offline: bool = False
    online_mode_enabled: bool = False
    web_search_enabled: bool = True
    discover_installed_apps: bool = True
    allowed_online_domains: list[str] = field(default_factory=list)

    def validate(self) -> None:
        if not self.allowed_roots:
            home = Path.home()
            self.allowed_roots = [home / "Desktop", home / "Documents", home / "Downloads"]
        if not isinstance(self.allowed_roots, list) or not all(
            isinstance(root, (str, Path)) and str(root) and "\x00" not in str(root)
            for root in self.allowed_roots
        ):
            raise ConfigError("security.allowed_roots must be a list of paths")
        try:
            self.allowed_roots = [Path(p).expanduser().resolve() for p in self.allowed_roots]
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise ConfigError(f"security.allowed_roots contains an invalid path: {exc}") from exc
        if not isinstance(self.text_extensions, list) or not all(
            isinstance(suffix, str) for suffix in self.text_extensions
        ):
            raise ConfigError("security.text_extensions must be a list of file suffixes")
        self.text_extensions = [
            suffix.lower() if suffix.startswith(".") else f".{suffix.lower()}"
            for suffix in self.text_extensions
        ]
        for suffix in self.text_extensions:
            if not re.fullmatch(r"\.[a-z0-9]{1,15}", suffix):
                raise ConfigError(f"security.text_extensions contains an invalid suffix: {suffix!r}")
        max_read_bytes = _require_int(self.max_read_bytes, "security.max_read_bytes")
        if not 1 <= max_read_bytes <= 10_000_000:
            raise ConfigError("security.max_read_bytes must be between 1 and 10000000")
        if not 0.1 <= _require_finite_number(self.search_timeout_seconds, "security.search_timeout_seconds") <= 30:
            raise ConfigError("security.search_timeout_seconds must be between 0.1 and 30")
        max_directories = _require_int(self.search_max_directories, "security.search_max_directories")
        if not 1 <= max_directories <= 100_000:
            raise ConfigError("security.search_max_directories must be between 1 and 100000")
        for label, value in (
            ("security.encrypt_at_rest", self.encrypt_at_rest),
            ("security.strict_offline", self.strict_offline),
            ("security.online_mode_enabled", self.online_mode_enabled),
            ("security.web_search_enabled", self.web_search_enabled),
            ("security.discover_installed_apps", self.discover_installed_apps),
        ):
            _require_bool(value, label)
        if not isinstance(self.allowed_online_domains, list) or not all(
            isinstance(domain, str) for domain in self.allowed_online_domains
        ):
            raise ConfigError("security.allowed_online_domains must be a list of domain names")
        try:
            self.allowed_online_domains = [
                validate_public_domain(domain) for domain in self.allowed_online_domains
            ]
        except ValueError as exc:
            raise ConfigError(f"security.allowed_online_domains: {exc}") from exc
        if self.database_encryption_backend not in {"envelope", "sqlcipher", "auto"}:
            raise ConfigError(
                "security.database_encryption_backend must be 'envelope', 'sqlcipher', or 'auto'"
            )
        if self.strict_offline and self.online_mode_enabled:
            raise ConfigError("security.strict_offline and security.online_mode_enabled cannot both be true")


@dataclass(slots=True)
class ThinkingConfig:
    """Owner-facing controls for HINATA's deliberate reasoning layer.

    Thinking only ever adds review passes around an answer or a proposed plan.
    It never grants tool authority: every action still passes the permission
    manager and the normal approval flow.
    """

    enabled: bool = True
    mode: str = "off"
    max_seconds: float = 150.0
    max_model_calls: int = 7
    memory_budget_chars: int = 1400
    knowledge_budget_chars: int = 1200
    require_min_confidence: bool = False

    def validate(self) -> None:
        _require_bool(self.enabled, "thinking.enabled")
        _require_bool(self.require_min_confidence, "thinking.require_min_confidence")
        if self.mode not in {"off", "quick", "balanced", "deep", "ultra"}:
            raise ConfigError(
                "thinking.mode must be one of: off, quick, balanced, deep, ultra"
            )
        seconds = _require_finite_number(self.max_seconds, "thinking.max_seconds")
        if not 10.0 <= seconds <= 900.0:
            raise ConfigError("thinking.max_seconds must be between 10 and 900")
        calls = _require_int(self.max_model_calls, "thinking.max_model_calls")
        if not 1 <= calls <= 20:
            raise ConfigError("thinking.max_model_calls must be between 1 and 20")
        memory_chars = _require_int(self.memory_budget_chars, "thinking.memory_budget_chars")
        if not 0 <= memory_chars <= 8000:
            raise ConfigError("thinking.memory_budget_chars must be between 0 and 8000")
        knowledge_chars = _require_int(self.knowledge_budget_chars, "thinking.knowledge_budget_chars")
        if not 0 <= knowledge_chars <= 8000:
            raise ConfigError("thinking.knowledge_budget_chars must be between 0 and 8000")


@dataclass(slots=True)
class AgenticConfig:
    ultron_enabled: bool = False
    autonomy_mode: str = "APPROVED_PLAN"
    max_plan_steps: int = 12
    max_iterations: int = 8
    max_duration_seconds: float = 180.0
    max_model_calls: int = 10
    max_tool_calls: int = 16
    max_replans: int = 2
    per_tool_timeout_seconds: float = 30.0
    max_delegation_depth: int = 3
    max_parallel_readonly: int = 2
    watch_triggers_enabled: bool = False
    watch_poll_seconds: float = 5.0
    # Automatic retention for operational history (0 = keep forever).
    # Never touches the audit chain, safety ledgers, conversations, or
    # audit-significant schedule attempts. See hinata/core/retention.py.
    retention_days: int = 0

    def validate(self) -> None:
        _require_bool(self.ultron_enabled, "agentic.ultron_enabled")
        _require_bool(self.watch_triggers_enabled, "agentic.watch_triggers_enabled")
        watch_poll = _require_finite_number(self.watch_poll_seconds, "agentic.watch_poll_seconds")
        if not 1.0 <= watch_poll <= 300.0:
            raise ConfigError("agentic.watch_poll_seconds must be between 1 and 300")
        valid_modes = {
            "SUGGEST_ONLY",
            "APPROVAL_EACH_STEP",
            "APPROVED_PLAN",
            "LOW_RISK_AUTONOMY",
            "OFFLINE_AUTONOMY",
        }
        if self.autonomy_mode not in valid_modes:
            raise ConfigError(f"agentic.autonomy_mode must be one of: {', '.join(sorted(valid_modes))}")
        for label, value, low, high in (
            ("agentic.max_plan_steps", self.max_plan_steps, 1, 32),
            ("agentic.max_iterations", self.max_iterations, 1, 32),
            ("agentic.max_model_calls", self.max_model_calls, 1, 50),
            ("agentic.max_tool_calls", self.max_tool_calls, 1, 64),
            ("agentic.max_replans", self.max_replans, 0, 5),
            ("agentic.max_delegation_depth", self.max_delegation_depth, 1, 5),
            ("agentic.max_parallel_readonly", self.max_parallel_readonly, 1, 4),
        ):
            number = _require_int(value, label)
            if not low <= number <= high:
                raise ConfigError(f"{label} must be between {low} and {high}")
        duration = _require_finite_number(self.max_duration_seconds, "agentic.max_duration_seconds")
        tool_timeout = _require_finite_number(self.per_tool_timeout_seconds, "agentic.per_tool_timeout_seconds")
        if not 1.0 <= duration <= 3600.0:
            raise ConfigError("agentic.max_duration_seconds must be between 1 and 3600")
        if not 1.0 <= tool_timeout <= 300.0:
            raise ConfigError("agentic.per_tool_timeout_seconds must be between 1 and 300")
        retention = _require_int(self.retention_days, "agentic.retention_days")
        if not 0 <= retention <= 3650:
            raise ConfigError("agentic.retention_days must be between 0 (off) and 3650")


@dataclass(slots=True)
class WakeWordConfig:
    enabled: bool = False
    model_path: str = ""
    threshold: float = 0.5
    cooldown_seconds: float = 2.0

    def validate(self) -> None:
        _require_bool(self.enabled, "wake_word.enabled")
        if not isinstance(self.model_path, str) or len(self.model_path) > 1024 or "\x00" in self.model_path:
            raise ConfigError("wake_word.model_path must be a path of at most 1024 characters")
        threshold = _require_finite_number(self.threshold, "wake_word.threshold")
        cooldown = _require_finite_number(self.cooldown_seconds, "wake_word.cooldown_seconds")
        if not 0.0 <= threshold <= 1.0:
            raise ConfigError("wake_word.threshold must be between 0 and 1")
        if not 0.0 <= cooldown <= 60.0:
            raise ConfigError("wake_word.cooldown_seconds must be between 0 and 60")


@dataclass(slots=True)
class InterfaceConfig:
    dark_theme: bool = True
    start_minimized: bool = False
    speak_responses: bool = True

    def validate(self) -> None:
        _require_bool(self.dark_theme, "interface.dark_theme")
        _require_bool(self.start_minimized, "interface.start_minimized")
        _require_bool(self.speak_responses, "interface.speak_responses")


@dataclass(slots=True)
class MemoryConfig:
    # Applies to conversation messages, not commands, results or preferences.
    conversation_limit: int = 1000

    def validate(self) -> None:
        limit = _require_int(self.conversation_limit, "memory.conversation_limit")
        if not 1 <= limit <= 100000:
            raise ConfigError("memory.conversation_limit must be between 1 and 100000")


@dataclass(slots=True)
class PersonalityConfig:
    mode: str = "friend"
    user_name: str = ""

    def validate(self) -> None:
        if not isinstance(self.mode, str) or self.mode not in {"friend", "advisor", "technical", "strategist", "professional", "jarvis"}:
            raise ConfigError(
                "personality.mode must be friend, advisor, technical, strategist, professional, or jarvis"
            )
        if not isinstance(self.user_name, str) or len(self.user_name) > 160 or "\x00" in self.user_name:
            raise ConfigError("personality.user_name must be a string of at most 160 characters")
        self.user_name = self.user_name.strip()


@dataclass(slots=True)
class Application:
    command: list[str]
    process_names: list[str]


@dataclass(slots=True)
class HinataConfig:
    data_dir: Path
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    speech: SpeechConfig = field(default_factory=SpeechConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    agentic: AgenticConfig = field(default_factory=AgenticConfig)
    wake_word: WakeWordConfig = field(default_factory=WakeWordConfig)
    interface: InterfaceConfig = field(default_factory=InterfaceConfig)
    personality: PersonalityConfig = field(default_factory=PersonalityConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    thinking: ThinkingConfig = field(default_factory=ThinkingConfig)
    applications: dict[str, Application] = field(default_factory=dict)
    source_path: Path | None = field(default=None, repr=False)
    explicit_thinking_mode: bool = field(default=False, repr=False)
    explicit_autonomy_mode: bool = field(default=False, repr=False)

    def validate(self) -> None:
        raw_dir = str(self.data_dir)
        if len(raw_dir) > 1024 or "\x00" in raw_dir:
            raise ConfigError("data_dir path too long or contains null byte")
        self.data_dir = self.data_dir.expanduser().resolve()
        self.ollama.validate()
        self.speech.validate()
        self.security.validate()
        if self.ollama.provider == "openai_compatible":
            try:
                parsed_api = urlsplit(self.ollama.api_base_url)
                api_host = (parsed_api.hostname or "").lower().rstrip(".")
                api_port = parsed_api.port
                loopback = api_host in {"127.0.0.1", "localhost", "::1"}
                if (parsed_api.scheme != "https" and not (parsed_api.scheme == "http" and loopback)):
                    raise ValueError("remote model endpoint must use HTTPS (HTTP is allowed only for loopback)")
                if not api_host or parsed_api.username or parsed_api.password or parsed_api.query or parsed_api.fragment:
                    raise ValueError("model endpoint must not contain credentials, query, or fragment")
                if api_port is not None and not 1 <= api_port <= 65535:
                    raise ValueError("invalid model endpoint port")
                if not loopback:
                    validate_public_domain(api_host)
                    if api_host not in self.security.allowed_online_domains:
                        raise ValueError("model endpoint host must be listed in security.allowed_online_domains")
            except (ValueError, TypeError) as exc:
                raise ConfigError(f"ollama.api_base_url: {exc}") from exc
            if self.security.strict_offline or not self.security.online_mode_enabled:
                raise ConfigError("OpenAI-compatible inference requires explicit online mode and cannot run in strict offline mode")
            if not self.security.encrypt_at_rest:
                raise ConfigError("OpenAI-compatible API keys require security.encrypt_at_rest = true")
        self.agentic.validate()
        self.wake_word.validate()
        self.interface.validate()
        self.personality.validate()
        self.memory.validate()
        self.thinking.validate()
        if not self.applications:
            self.applications = default_applications()
        normalized: dict[str, Application] = {}
        for name, app in self.applications.items():
            key = name.strip().lower()
            parts = app.command + app.process_names
            if (
                not key
                or not app.command
                or not all(isinstance(part, str) and part for part in parts)
            ):
                raise ConfigError(f"Application {name!r} needs a non-empty string command")
            if any("\x00" in part for part in parts):
                raise ConfigError(f"Application {name!r} contains an invalid null byte")
            normalized[key] = app
        self.applications = normalized

    @property
    def database_path(self) -> Path:
        preferred, legacy = self.data_dir / "hinata.db", self.data_dir / "friday.db"
        return legacy if not preferred.exists() and legacy.exists() else preferred

    @property
    def speaker_directory(self) -> Path:
        return self.data_dir / "speaker_profiles"

    @property
    def log_path(self) -> Path:
        preferred = self.data_dir / "logs" / "hinata.log"
        legacy = self.data_dir / "logs" / "friday.log"
        return legacy if not preferred.exists() and legacy.exists() else preferred

    def ensure_private_directories(self) -> None:
        for directory in (self.data_dir, self.speaker_directory, self.log_path.parent):
            directory.mkdir(parents=True, exist_ok=True)
            restrict_private_path(directory)


def default_applications() -> dict[str, Application]:
    return {
        "notepad": Application(["notepad.exe"], ["notepad.exe"]),
        "calculator": Application(["calc.exe"], ["Calculator.exe", "calc.exe"]),
        # Closing the Windows shell is intentionally disabled; use open_folder instead.
        "explorer": Application(["explorer.exe"], []),
    }


def default_data_dir() -> Path:
    # Honor the new variable first; retain the old variable for existing installs.
    if override := os.environ.get("HINATA_DATA_DIR") or os.environ.get("FRIDAY_DATA_DIR"):
        return Path(override)
    if os.name == "nt" and (local := os.environ.get("LOCALAPPDATA")):
        preferred, legacy = Path(local) / "HINATA", Path(local) / "FRIDAY"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
        preferred, legacy = base / "hinata", base / "friday"
    # Reuse existing owner data in place rather than risk a lossy DB/WAL copy.
    return legacy if not preferred.exists() and legacy.exists() else preferred


T = TypeVar("T")


def _section(cls: type[T], values: dict[str, Any], name: str) -> T:
    allowed = {item.name for item in fields(cls)}  # type: ignore[arg-type]
    unknown = set(values) - allowed
    if unknown:
        raise ConfigError(f"Unknown setting(s) in [{name}]: {', '.join(sorted(unknown))}")
    return cls(**values)


def restrict_private_path(path: Path) -> None:
    """Best-effort owner-only ACLs; embeddings are never uploaded by HINATA."""
    if len(str(path)) > 1024 or "\x00" in str(path):
        return
    try:
        if os.name == "nt":
            import subprocess

            user = os.environ.get("USERNAME")
            if user:
                domain = os.environ.get("USERDOMAIN")
                account = f"{domain}\\{user}" if domain else user
                permission = "(OI)(CI)F" if path.is_dir() else "F"
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:{permission}"],
                    check=False,
                    capture_output=True,
                    timeout=10,
                    shell=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        else:
            path.chmod(0o700 if path.is_dir() else 0o600)
    except OSError:
        # A clear warning remains in the UI status if ACL inspection is needed.
        pass


def load_config(path: str | Path | None = None) -> HinataConfig:
    config_path = (
        Path(path)
        if path is not None
        else Path(
            os.environ.get("HINATA_CONFIG", os.environ.get("FRIDAY_CONFIG", str(PROJECT_ROOT / "config.toml")))
        )
    )
    raw: dict[str, Any] = {}
    if config_path.exists():
        if config_path.is_symlink():
            raise ConfigError(f"Refusing to load config via symlink: {config_path}")
        try:
            if config_path.stat().st_size > 1_000_000:
                raise ConfigError(f"Config file too large: {config_path}")
            with config_path.open("rb") as handle:
                raw = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Cannot read {config_path}: {exc}") from exc

    known = {
        "data_dir", "ollama", "speech", "security", "agentic", "wake_word", "interface",
        "personality", "memory", "thinking", "applications",
    }
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"Unknown configuration section(s): {', '.join(sorted(unknown))}")

    security_values = dict(raw.get("security", {}))
    if "allowed_roots" in security_values:
        security_values["allowed_roots"] = [Path(p) for p in security_values["allowed_roots"]]
    apps: dict[str, Application] = {}
    for name, values in raw.get("applications", {}).items():
        if not isinstance(values, dict) or set(values) - {"command", "process_names"}:
            raise ConfigError(f"Invalid [applications.{name}] definition")
        apps[name] = Application(
            command=list(values.get("command", [])),
            process_names=list(values.get("process_names", [])),
        )

    config = HinataConfig(
        data_dir=Path(raw.get("data_dir", default_data_dir())),
        ollama=_section(OllamaConfig, raw.get("ollama", {}), "ollama"),
        speech=_section(SpeechConfig, raw.get("speech", {}), "speech"),
        security=_section(SecurityConfig, security_values, "security"),
        agentic=_section(AgenticConfig, raw.get("agentic", {}), "agentic"),
        wake_word=_section(WakeWordConfig, raw.get("wake_word", {}), "wake_word"),
        interface=_section(InterfaceConfig, raw.get("interface", {}), "interface"),
        personality=_section(PersonalityConfig, raw.get("personality", {}), "personality"),
        memory=_section(MemoryConfig, raw.get("memory", {}), "memory"),
        thinking=_section(ThinkingConfig, raw.get("thinking", {}), "thinking"),
        applications=apps,
        source_path=config_path.resolve(),
        explicit_thinking_mode="mode" in raw.get("thinking", {}),
        explicit_autonomy_mode="autonomy_mode" in raw.get("agentic", {}),
    )
    try:
        config.validate()
    except ConfigError:
        raise
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid value in {config_path}: {exc}") from exc
    return config
