"""Local Ollama client plus an explicit, allowlisted OpenAI-compatible chat backend.

Ollama remains loopback-only and auto-connects locally. Remote inference never acts as
an automatic fallback: configuration must opt into online mode, pin an HTTPS host, and
resolve its API key from encrypted local storage.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from hinata.config import OllamaConfig
from hinata.core.errors import CancellationToken, CircuitBreaker
from hinata.core.ollama_service import (
    DISABLED,
    MODEL_MISSING,
    NOT_INSTALLED,
    UNREACHABLE,
    OllamaService,
    find_ollama_executable,
)
from hinata.core.providers import (
    ContextManager,
    ModelBenchmarkStore,
    ModelCapabilities,
    ModelRouter,
    StructuredObservation,
)
from hinata.core.runtime_limits import CURRENT_BUDGET, MODEL_DEADLINE, MODEL_RESERVED
from hinata.security.net_guards import build_loopback_opener

LOGGER = logging.getLogger(__name__)


def _bounded_timeout(value: object, *, low: float, high: float, default: float) -> float:
    try:
        number = float(str(value))
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(number, high))


class OllamaError(RuntimeError):
    pass


class ModelUnavailableError(OllamaError):
    """The runtime is reachable but the configured model is not downloaded."""


class LLMManager:
    def __init__(
        self, config: OllamaConfig, service: OllamaService | None = None, *,
        secret_resolver: Callable[[str], str | None] | None = None,
        online_mode_enabled: bool = False,
        allowed_online_domains: list[str] | None = None,
    ) -> None:
        config.validate()
        self._secret_resolver = secret_resolver
        self._online_mode_enabled = bool(online_mode_enabled)
        self._allowed_online_domains = {str(domain).lower().rstrip(".") for domain in (allowed_online_domains or [])}
        if config.hardware_profile == "lenovo_loq_i5":
            from hinata.core.jarvis_models import select_optimal_fleet_pack
            from hinata.core.providers import HardwareCapabilityService

            pack = select_optimal_fleet_pack(HardwareCapabilityService().detect())
            # Respect explicit owner pins; only fill unconfigured role slots.
            if config.model in {"", "qwen2.5:0.5b-instruct-q4_K_M"}:
                config.model = pack.chat_model
            config.planner_model = config.planner_model or pack.planner_model
            config.coding_model = config.coding_model or pack.coding_model
            config.reviewer_model = config.reviewer_model or pack.reviewer_model
            config.vision_model = config.vision_model or pack.vision_model
        self.config = config
        # Ignore environment proxies and refuse every redirect, including loopback redirects.
        self._opener = build_loopback_opener()
        self.base_url = config.host.rstrip("/")
        self._response_lock = threading.Lock()
        self._active_response: Any = None
        self._active_responses: dict[str, Any] = {}
        self._concurrency_semaphore = threading.Semaphore(1)
        self._service = service or OllamaService(config)
        # Model chosen at runtime when config.toml leaves ollama.model empty.
        self._resolved_model: str | None = None
        self._last_model_identity: str = ""
        self._fallback_events: list[dict[str, Any]] = []
        self._runtime_tuning: dict[str, Any] | None = None
        self._warmup_lock = threading.Lock()
        self._warmed_models: set[str] = set()
        self.circuit_breaker = CircuitBreaker(failure_threshold=4, recovery_seconds=20.0)
        self.router = ModelRouter(
            config.model,
            config.embedding_model,
            role_overrides={
                "planner": config.planner_model,
                "coder": config.coding_model,
                "reviewer": config.reviewer_model,
                "vision": config.vision_model,
            },
            allow_fallback=bool(config.allow_model_fallback and not config.strict_model_pin),
        )
        self.context_manager = ContextManager(config.context_tokens, config.max_tokens)

    def _resolve_runtime_tuning(self) -> dict[str, Any]:
        """Compute and cache effective Ollama runtime options from hardware_profile.

        Leaves ``self.config`` untouched (preserving conservative defaults and owner
        settings) while unlocking full CPU threads, GPU offload, batch prefill, and
        larger context windows on capable machines when ``hardware_profile`` is
        ``auto``, ``balanced``, ``accelerated``, or ``lenovo_loq_i5``.
        """
        if self._runtime_tuning is not None:
            return self._runtime_tuning
        cfg = self.config
        threads = int(cfg.threads)
        ctx = int(cfg.context_tokens)
        max_tok = int(cfg.max_tokens)
        gpu_layers: int | None = None
        batch_size: int | None = None
        profile_name = cfg.hardware_profile

        if profile_name == "low_memory":
            # Bound host/KV allocations without disabling Ollama's GPU detection.
            # Unlike auto/accelerated, never inflate context on a 4 GB host.
            threads = min(threads, 2)
            ctx = min(ctx, 2048)
            max_tok = min(max_tok, 256)
            batch_size = 64
        elif profile_name == "conservative_cpu":
            gpu_layers = 0
            batch_size = 128
        else:
            try:
                from hinata.core.providers import HardwareCapabilityService

                hw = HardwareCapabilityService().detect()
                rec = hw.get("recommended_profile") or {}
                rec_name = str(rec.get("profile_name") or "conservative_cpu")
                rec_threads = int(rec.get("recommended_threads") or threads)
                rec_ctx = int(rec.get("recommended_context_tokens") or ctx)
                rec_max_tok = int(rec.get("recommended_max_tokens") or max_tok)
                rec_gpu = int(rec.get("gpu_layers") or 0)
            except Exception:
                rec_name = "conservative_cpu"
                rec_threads = threads
                rec_ctx = ctx
                rec_max_tok = max_tok
                rec_gpu = 0

            if profile_name == "auto":
                profile_name = rec_name
                threads = max(threads, rec_threads)
                ctx = max(ctx, rec_ctx)
                max_tok = max(max_tok, rec_max_tok)
                if rec_gpu != 0:
                    gpu_layers = rec_gpu
                    batch_size = 512
                elif rec_name == "balanced":
                    batch_size = 256
            elif profile_name == "balanced":
                threads = max(threads, rec_threads, 4)
                ctx = max(ctx, 4096)
                max_tok = max(max_tok, 768)
                batch_size = 256
            elif profile_name in {"accelerated", "lenovo_loq_i5"}:
                threads = max(threads, rec_threads, 4)
                ctx = max(ctx, rec_ctx, 4096)
                max_tok = max(max_tok, rec_max_tok, 1024)
                if rec_gpu != 0:
                    gpu_layers = rec_gpu
                batch_size = 512

        # Keep ContextManager synchronized with effective context window.
        self.context_manager.max_context_tokens = ctx if cfg.hardware_profile == "low_memory" else max(self.context_manager.max_context_tokens, ctx)
        self._runtime_tuning = {
            "profile_name": profile_name,
            "threads": threads,
            "context_tokens": ctx,
            "max_tokens": max_tok,
            "gpu_layers": gpu_layers,
            "batch_size": batch_size,
        }
        return self._runtime_tuning

    def _build_options(self, *, num_predict: int | None = None) -> dict[str, Any]:
        tuning = self._resolve_runtime_tuning()
        options: dict[str, Any] = {
            "temperature": self.config.temperature,
            "num_predict": tuning["max_tokens"] if num_predict is None else num_predict,
            "num_ctx": tuning["context_tokens"],
            "num_thread": tuning["threads"],
        }
        if tuning["batch_size"] is not None:
            options["num_batch"] = tuning["batch_size"]
        if tuning["gpu_layers"] is not None:
            options["num_gpu"] = tuning["gpu_layers"]
        return options

    @staticmethod
    def _is_reasoning_model(model_name: str) -> bool:
        lowered = model_name.lower()
        return any(tag in lowered for tag in ("deepseek-r1", "qwq", "r1:"))

    def warmup(self, *, role: str = "chat") -> bool:
        """Pre-load the active model into RAM/VRAM so the first reply has zero cold-load delay."""
        if not self.config.enabled or str(self.config.keep_alive) in {"0", "0s"}:
            return False
        try:
            model, _ = self._prepare_model(connect=True, pull_missing=False, role=role)
        except OllamaError:
            return False
        with self._warmup_lock:
            if model in self._warmed_models:
                return True
        try:
            self._request(
                "/api/generate",
                {
                    "model": model,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": self.config.keep_alive,
                    "options": self._build_options(num_predict=1),
                },
                timeout=min(30, int(self.config.timeout_seconds)),
            )
            with self._warmup_lock:
                self._warmed_models.add(model)
            return True
        except OllamaError as exc:
            LOGGER.debug("Model warmup skipped for %s: %s", model, exc)
            return False

    def warmup_async(self, *, role: str = "chat") -> None:
        """Fire-and-forget background warmup; never blocks UI or CLI startup."""
        if not self.config.enabled or str(self.config.keep_alive) in {"0", "0s"}:
            return
        thread = threading.Thread(
            target=self.warmup,
            kwargs={"role": role},
            name="hinata-model-warmup",
            daemon=True,
        )
        thread.start()

    # ------------------------------------------------------------- connection
    @property
    def service(self) -> OllamaService:
        return self._service

    @property
    def last_model_identity(self) -> str:
        return self._last_model_identity

    @property
    def fallback_events(self) -> list[dict[str, Any]]:
        return list(self._fallback_events)

    def ensure_connected(self, *, force: bool = False) -> dict[str, Any]:
        """Connect to (or start) loopback Ollama; safe to call before any request."""
        self._service.use_base_url(self.base_url)
        report = self._service.ensure_running(force=force)
        if report.get("state") == NOT_INSTALLED and force and find_ollama_executable():
            # Ollama may have been installed after HINATA started.
            report = self._service.ensure_running(force=True)
        return report

    def connect_status(self) -> dict[str, Any]:
        """Cheap, non-starting status probe for status bars and diagnostics."""
        if self.config.provider == "openai_compatible":
            return {"state": "configured" if self._online_mode_enabled else "blocked_offline",
                    "provider": "openai_compatible", "model": self.config.api_model}
        self._service.use_base_url(self.base_url)
        return self._service.quick_status()

    def cancel_active_request(self, generation_id: str | None = None) -> None:
        """Close an in-flight local HTTP response to stop waiting for model output."""
        with self._response_lock:
            if generation_id is not None:
                targets = [self._active_responses.pop(generation_id, None)]
            else:
                targets = [self._active_response, *self._active_responses.values()]
                self._active_responses.clear()
        for response in targets:
            if response is not None:
                try:
                    response.close()
                except OSError:
                    pass

    def list_models(self, *, timeout: int = 3) -> list[dict[str, Any]]:
        """Public provider-neutral model listing with digest/metadata."""
        payload = self._request("/api/tags", timeout=timeout)
        raw = payload.get("models")
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, dict)]

    def embed_texts(self, model: str, texts: list[str]) -> list[list[float]]:
        """Public provider-neutral embedding call with vector normalization."""
        if not 1 <= len(texts) <= 8:
            raise ValueError("Embedding batch must contain 1..8 texts")
        result = self._request(
            "/api/embed",
            {"model": model, "input": texts, "truncate": False, "keep_alive": 0},
            timeout=self.config.timeout_seconds,
        )
        vectors = result.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise OllamaError("Embedding model returned an invalid number of vectors")
        validated: list[list[float]] = []
        for vector in vectors:
            if not isinstance(vector, list) or not 1 <= len(vector) <= 8192:
                raise OllamaError("Embedding model returned an invalid vector")
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector):
                raise OllamaError("Embedding model returned a non-finite vector")
            norm = math.sqrt(sum(v * v for v in vector))
            if not math.isfinite(norm) or norm == 0:
                raise OllamaError("Embedding model returned a zero or invalid vector")
            validated.append([float(v / norm) for v in vector])
        if len({len(v) for v in validated}) != 1:
            raise OllamaError("Embedding dimensions do not match")
        return validated

    def capabilities(self, model: str | None = None) -> ModelCapabilities:
        if self.config.provider == "openai_compatible":
            target = model or self.config.api_model
            return ModelCapabilities(
                model_name=target, provider="openai_compatible", context_length=self.config.context_tokens,
                supports_json_mode=True, supports_native_tools=False, supports_streaming=False,
                supports_embeddings=False, supports_cancellation=True, max_concurrency=1,
            )
        target = model or self.config.model or "default"
        lower = target.lower()
        is_embed = "embed" in lower
        is_vision = any(tag in lower for tag in ("vl", "vision", "llava", "moondream"))
        quant = ""
        if "q4" in lower:
            quant = "Q4"
        elif "q8" in lower:
            quant = "Q8"
        return ModelCapabilities(
            model_name=target,
            provider="ollama_local",
            quantization=quant,
            context_length=self.config.context_tokens,
            supports_json_mode=not is_embed,
            supports_native_tools=any(k in lower for k in ("qwen2.5", "llama3.1", "llama3.2", "mistral")),
            supports_streaming=not is_embed,
            supports_embeddings=is_embed,
            supports_vision=is_vision,
            supports_cancellation=True,
            max_concurrency=1,
        )

    def unload_model(self, model: str | None = None) -> bool:
        target = model or self.config.model
        if not target:
            return False
        try:
            self._request("/api/generate", {"model": target, "keep_alive": 0}, timeout=5)
            return True
        except OllamaError:
            return False

    def _request(self, endpoint: str, payload: dict[str, Any] | None = None, timeout: int = 5) -> dict[str, Any]:
        bounded_timeout = _bounded_timeout(timeout, low=1.0, high=300.0, default=5.0)
        deadline = MODEL_DEADLINE.get()
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OllamaError("Thinking deadline exceeded")
            bounded_timeout = min(bounded_timeout, remaining)
        budget = CURRENT_BUDGET.get()
        if budget is not None:
            bounded_timeout = min(bounded_timeout, budget.remaining_seconds())
            if endpoint == "/api/chat" and not MODEL_RESERVED.get():
                budget.record_model_call(tokens=max(1, len(json.dumps(payload or {}).encode("utf-8")) // 4) + max(0, int((payload or {}).get("options", {}).get("num_predict", self.config.max_tokens))))
        if endpoint == "/api/chat" and MODEL_RESERVED.get():
            MODEL_RESERVED.set(False)  # Only the first HTTP attempt was prepaid; retries cost another call.
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + endpoint,
            data=data,
            headers={"Content-Type": "application/json"},
            method="GET" if data is None else "POST",
        )
        try:
            response = self._opener.open(request, timeout=bounded_timeout)
            with self._response_lock:
                self._active_response = response
            try:
                with response:
                    raw = response.read(2_000_000)
                result = json.loads(raw.decode("utf-8"))
            finally:
                with self._response_lock:
                    if self._active_response is response:
                        self._active_response = None
        except urllib.error.HTTPError as exc:
            detail = exc.read(1000).decode("utf-8", errors="replace")
            raise OllamaError(f"Ollama returned HTTP {exc.code}: {detail}") from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise OllamaError("Ollama returned an invalid response") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise OllamaError(f"Cannot reach local Ollama at {self.base_url}: {exc}") from exc
        if not isinstance(result, dict):
            raise OllamaError("Ollama returned an unexpected response")
        return result

    @staticmethod
    def _model_names(result: dict[str, Any]) -> list[str]:
        models = result.get("models")
        if not isinstance(models, list):
            return []
        return [str(item.get("name", "")) for item in models if isinstance(item, dict)]

    def _model_installed(self, model: str, models: list[str]) -> bool:
        if not model:
            return bool(models)
        if model in models:
            return True
        base, _, tag = model.partition(":")
        if not tag:
            return any(name.split(":")[0] == base for name in models)
        return any(name.split(":")[0] == base and name.endswith(tag) for name in models)

    def active_model(self, models: list[str] | None = None) -> str:
        """Return the configured model, or the first local model if none is set."""
        if self.config.model:
            return self.config.model
        if self._resolved_model:
            return self._resolved_model
        names = models
        if names is None:
            tags = self._request("/api/tags", timeout=2)
            names = self._model_names(tags)
        self._resolved_model = names[0] if names else ""
        return self._resolved_model

    def status(self) -> dict[str, Any]:
        if self.config.provider == "openai_compatible":
            from urllib.parse import urlsplit
            endpoint_host = urlsplit(self.config.api_base_url).hostname or ""
            has_key = bool(self._secret_resolver and self._secret_resolver(self.config.api_key_secret_name))
            return {"available": bool(self._online_mode_enabled and (has_key or endpoint_host in {"localhost", "127.0.0.1", "::1"})),
                    "provider": "openai_compatible", "model": self.config.api_model,
                    "installed": True, "models": [self.config.api_model], "host": endpoint_host,
                    "api_key_configured": has_key}
        try:
            result = self._request("/api/tags", timeout=2)
        except OllamaError as exc:
            return {
                "available": False,
                "model": self.config.model,
                "installed": False,
                "models": [],
                "host": self.base_url,
                "error": str(exc),
                "service": self._service.last_report(),
            }
        models = self._model_names(result)
        model = self.active_model(models)
        return {
            "available": True,
            "model": model,
            "installed": self._model_installed(model, models),
            "models": models,
            "host": self.base_url,
        }

    def _prepare_model(
        self,
        *,
        connect: bool,
        pull_missing: bool,
        role: str = "chat",
        explicit_fallback_consent: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        """Ensure a usable model name, connecting or downloading when requested.

        Never silently substitutes another local model when a specific model is
        configured unless ``allow_model_fallback`` or ``explicit_fallback_consent``
        is enabled, and records every fallback event with digest identity.
        """
        if not self.circuit_breaker.allow("ollama_chat"):
            raise OllamaError("Local model circuit breaker is open after repeated failures; wait or press Reconnect.")
        self._service.use_base_url(self.base_url)
        report = self.ensure_connected() if connect else self._service.last_report()
        if report.get("state") == DISABLED:
            raise OllamaError("The local model is disabled in config.toml")

        raw_models: list[dict[str, Any]] | None
        models: list[str] | None
        fresh_entries = report.get("model_entries") if connect and report.get("service_ready") else None
        if isinstance(fresh_entries, list):
            # ensure_connected has just fetched /api/tags; do not fetch it twice.
            # No cross-request cache: model removals and digest changes remain visible.
            raw_models = [m for m in fresh_entries if isinstance(m, dict)]
            models = self._model_names({"models": raw_models})
        else:
            try:
                tags_payload = self._request("/api/tags", timeout=3)
                raw_list = tags_payload.get("models")
                raw_models = [m for m in raw_list if isinstance(m, dict)] if isinstance(raw_list, list) else []
                models = self._model_names(tags_payload)
            except OllamaError as exc:
                # The chat endpoint is the final authority when probing fails.
                LOGGER.debug("Ollama /api/tags probe failed: %s", exc)
                raw_models = None
                models = None

        if models is not None and not models:
            raise ModelUnavailableError(
                "No local model is installed. Run 'hinata model pull' "
                "or set ollama.model in config.toml."
            )
        if models is None:
            # Could not enumerate models; let the chat endpoint decide.
            wanted_model = self.router.model_for_role(role) or self.active_model([])
            if not wanted_model:
                raise ModelUnavailableError(
                    "No local model is installed. Run 'hinata model pull'."
                )
            self._last_model_identity = wanted_model
            return wanted_model, report

        selection = self.router.resolve(
            role,
            raw_models if raw_models is not None else models,
            explicit_fallback_consent=explicit_fallback_consent,
        )
        if selection.resolved_model:
            if selection.fallback_used:
                event = {
                    "role": role,
                    "requested": selection.requested_model,
                    "selected": selection.resolved_model,
                    "digest": selection.digest,
                    "note": selection.consent_note,
                    "timestamp": time.time(),
                }
                self._fallback_events.append(event)
                LOGGER.warning("%s", selection.consent_note)
            self._last_model_identity = (
                f"{selection.resolved_model}@{selection.digest}"
                if selection.digest
                else selection.resolved_model
            )
            return selection.resolved_model, report

        wanted = selection.requested_model
        if pull_missing and wanted:
            installed = self._service.install_model()
            if installed.get("state") != "ready" or not installed.get("model_installed"):
                raise ModelUnavailableError(
                    f"Could not download {wanted}: "
                    f"{installed.get('error') or installed.get('guidance') or 'unknown error'}"
                )
            self._last_model_identity = wanted
            return wanted, installed

        available_hint = ", ".join(models[:5])
        raise ModelUnavailableError(
            f"Configured model '{wanted}' is not installed locally (available: {available_hint}). "
            f"Run 'ollama pull {wanted}' during connected setup, or explicitly opt into "
            f"ollama.allow_model_fallback = true in config.toml."
        )

    def _explain(self, exc: OllamaError, report: dict[str, Any]) -> OllamaError:
        """Attach installer/startup guidance to a failed local request."""
        state = report.get("state")
        guidance = report.get("guidance")
        if state in {NOT_INSTALLED, UNREACHABLE, DISABLED, MODEL_MISSING} and guidance:
            return OllamaError(f"{exc} ({guidance})")
        return exc

    @contextmanager
    def _inference_slot(self, token: CancellationToken | None) -> Iterator[None]:
        while not self._concurrency_semaphore.acquire(timeout=0.1):
            if MODEL_DEADLINE.get() is not None and time.monotonic() >= (MODEL_DEADLINE.get() or 0):
                raise OllamaError("Thinking deadline exceeded while waiting for inference")
            if token is not None:
                token.check()
            budget = CURRENT_BUDGET.get()
            if budget is not None:
                budget.check_limits()
        try:
            if token is not None:
                token.check()
            budget = CURRENT_BUDGET.get()
            if budget is not None:
                budget.check_limits()
            yield
        finally:
            self._concurrency_semaphore.release()

    def _remote_chat(self, messages: list[dict[str, str]], system: str, *, format: str | None,
                     num_predict: int | None, cancel_token: CancellationToken | None) -> str:
        from urllib.parse import urlsplit

        from hinata.automation.web_search import is_safe_public_url
        from hinata.security.net_guards import build_loopback_opener, build_public_web_opener

        if not self._online_mode_enabled:
            raise OllamaError("Remote model inference is disabled until security.online_mode_enabled is explicitly enabled")
        endpoint = self.config.api_base_url.rstrip("/") + "/chat/completions"
        parsed = urlsplit(endpoint)
        host = (parsed.hostname or "").lower().rstrip(".")
        loopback = host in {"localhost", "127.0.0.1", "::1"}
        headers = {"Content-Type": "application/json"}
        if not loopback:
            if parsed.scheme != "https" or host not in self._allowed_online_domains:
                raise OllamaError("Remote model endpoint is not HTTPS or is outside the explicit online-domain allowlist")
            def check_url(url: str) -> None:
                target = urlsplit(url)
                if (not is_safe_public_url(url, resolve=False)
                        or (target.hostname or "").lower().rstrip(".") != host
                        or target.scheme != "https"):
                    raise OllamaError("Unsafe remote-model endpoint or redirect")

            opener = build_public_web_opener(check_url, follow_redirects=False)
            api_key = self._secret_resolver(self.config.api_key_secret_name) if self._secret_resolver else None
            if not api_key:
                raise OllamaError("Remote model API key is missing; configure it with `hinata model-key set`")
            if len(api_key) > 8192 or "\r" in api_key or "\n" in api_key:
                raise OllamaError("Stored remote model API key is malformed")
            headers["Authorization"] = "Bearer " + api_key
        else:
            opener = build_loopback_opener()
            api_key = self._secret_resolver(self.config.api_key_secret_name) if self._secret_resolver else None
            if api_key:
                if len(api_key) > 8192 or "\r" in api_key or "\n" in api_key:
                    raise OllamaError("Stored local model API key is malformed")
                headers["Authorization"] = "Bearer " + api_key
        if cancel_token is not None:
            cancel_token.check()
            cancel_token.on_cancel(self.cancel_active_request)
        payload: dict[str, Any] = {
            "model": self.config.api_model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": self.config.temperature,
            "max_tokens": max(16, min(int(num_predict or self.config.max_tokens), 4096)),
            "stream": False,
        }
        if format == "json":
            payload["response_format"] = {"type": "json_object"}
        budget = CURRENT_BUDGET.get()
        timeout = float(self.config.timeout_seconds)
        if budget is not None:
            budget.check_limits()
            budget.record_model_call(tokens=max(1, len(json.dumps(payload).encode("utf-8")) // 4) + payload["max_tokens"])
            timeout = min(timeout, budget.remaining_seconds())
            if timeout < 1.0:
                raise OllamaError("Model-call budget is exhausted")
        request = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        response = None
        try:
            response = opener.open(request, timeout=timeout)
            with self._response_lock:
                self._active_response = response
                self._active_responses["remote"] = response
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise OllamaError("Remote model response exceeded the 2 MB response limit")
            result = json.loads(raw.decode("utf-8"))
            content = result["choices"][0]["message"]["content"]
        except OllamaError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            if cancel_token is not None and cancel_token.is_cancelled:
                cancel_token.check()
            # Do not include request headers, body, or server error text (which can echo secrets).
            raise OllamaError(f"OpenAI-compatible inference failed: {type(exc).__name__}") from exc
        finally:
            if response is not None:
                try:
                    response.close()
                except OSError:
                    pass
            with self._response_lock:
                self._active_responses.pop("remote", None)
                if self._active_response is response:
                    self._active_response = None
        if cancel_token is not None:
            cancel_token.check()
        if not isinstance(content, str) or not content.strip():
            raise OllamaError("Remote model returned no assistant text")
        self._last_model_identity = f"{self.config.api_model}@{host}"
        return content.strip()

    def chat(
        self,
        messages: list[dict[str, str]],
        system: str,
        *,
        connect: bool = True,
        pull_missing: bool = False,
        format: str | None = None,
        keep_alive: int | str | None = None,
        num_predict: int | None = None,
        role: str = "chat",
        cancel_token: CancellationToken | None = None,
    ) -> str:
        with self._inference_slot(cancel_token):
            if cancel_token is not None:
                cancel_token.check()
            if self.config.provider == "openai_compatible":
                return self._remote_chat(messages, system, format=format, num_predict=num_predict,
                                         cancel_token=cancel_token)
            model, report = self._prepare_model(connect=connect, pull_missing=pull_missing, role=role)
            payload: dict[str, Any] = {
                "model": model,
                "stream": False,
                "keep_alive": self.config.keep_alive if keep_alive is None else keep_alive,
                "messages": [{"role": "system", "content": system}, *messages],
                "options": self._build_options(num_predict=num_predict),
            }
            if format and not (format == "json" and self._is_reasoning_model(model)):
                payload["format"] = format
            try:
                result = self._request("/api/chat", payload, timeout=self.config.timeout_seconds)
            except OllamaError as exc:
                if not connect:
                    self.circuit_breaker.record_failure("ollama_chat", str(exc))
                    raise self._explain(exc, report) from exc
                report = self.ensure_connected(force=True)
                try:
                    result = self._request("/api/chat", payload, timeout=self.config.timeout_seconds)
                except OllamaError as retry_exc:
                    self.circuit_breaker.record_failure("ollama_chat", str(retry_exc))
                    raise self._explain(retry_exc, report) from retry_exc
            self.circuit_breaker.record_success("ollama_chat")
            message = result.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                raise OllamaError("Ollama response did not contain assistant text")
            content = message["content"].strip()
            if not content:
                raise OllamaError("Ollama returned an empty response")
            return content

    def stream_chat(
        self,
        messages: list[dict[str, str]],
        system: str,
        *,
        on_token: Callable[[str], None] | None = None,
        connect: bool = True,
        format: str | None = None,
        num_predict: int | None = None,
        role: str = "chat",
        cancel_token: CancellationToken | None = None,
        generation_id: str | None = None,
    ) -> Iterator[str]:
        """End-to-end streaming completion with generation ID and token-level cancellation."""
        gen_id = generation_id or f"gen-{int(time.monotonic() * 1000)}"
        with self._inference_slot(cancel_token):
            if cancel_token is not None:
                cancel_token.check()
                cancel_token.on_cancel(lambda: self.cancel_active_request(gen_id))
            if self.config.provider == "openai_compatible":
                text = self._remote_chat(messages, system, format=format, num_predict=num_predict,
                                         cancel_token=cancel_token)
                if on_token is not None:
                    on_token(text)
                yield text
                return
            model, report = self._prepare_model(connect=connect, pull_missing=False, role=role)
            payload: dict[str, Any] = {
                "model": model,
                "stream": True,
                "keep_alive": self.config.keep_alive,
                "messages": [{"role": "system", "content": system}, *messages],
                "options": self._build_options(num_predict=num_predict),
            }
            if format and not (format == "json" and self._is_reasoning_model(model)):
                payload["format"] = format
            budget = CURRENT_BUDGET.get()
            if budget is not None:
                budget.record_model_call(tokens=max(1, len(json.dumps(payload).encode("utf-8")) // 4) + max(0, int(payload["options"]["num_predict"])))
            data = json.dumps(payload).encode("utf-8")
            request = urllib.request.Request(
                self.base_url + "/api/chat",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                response = self._opener.open(
                    request,
                    timeout=min(budget.remaining_seconds() if budget else 600.0, _bounded_timeout(
                        self.config.timeout_seconds, low=1.0, high=600.0, default=90.0
                    )),
                )
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                self.circuit_breaker.record_failure("ollama_chat", str(exc))
                raise self._explain(
                    OllamaError(f"Cannot reach local Ollama at {self.base_url}: {exc}"),
                    report,
                ) from exc
            with self._response_lock:
                self._active_responses[gen_id] = response
                self._active_response = response
            try:
                with response:
                    for raw_line in response:
                        if budget is not None:
                            budget.check_limits()
                        if cancel_token is not None and cancel_token.is_cancelled:
                            break
                        if not raw_line or not raw_line.strip():
                            continue
                        chunk_obj = json.loads(raw_line.decode("utf-8"))
                        msg = chunk_obj.get("message")
                        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                            token = msg["content"]
                            if token:
                                if on_token is not None:
                                    on_token(token)
                                yield token
                        if chunk_obj.get("done"):
                            break
                self.circuit_breaker.record_success("ollama_chat")
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise OllamaError("Ollama returned an invalid streaming chunk") from exc
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                if cancel_token is not None and cancel_token.is_cancelled:
                    return
                self.circuit_breaker.record_failure("ollama_chat", str(exc))
                raise OllamaError(f"Streaming connection interrupted: {exc}") from exc
            finally:
                with self._response_lock:
                    self._active_responses.pop(gen_id, None)
                    if self._active_response is response:
                        self._active_response = None

    @staticmethod
    def _schemas_for_query(user_text: str, schemas: dict[str, Any]) -> dict[str, Any]:
        """Keep only tools relevant to this request, shrinking the prompt dramatically."""
        text = user_text.lower()
        groups = {
            "web": {
                "web_search", "browser_search", "fetch_webpage", "summarize_url",
                "deep_research", "compare_topics", "open_website",
            },
            "scrape": {"scrape_tables", "scrape_lists", "monitor_price", "crawl_pages", "scrape_export", "inspect_forms", "web_autofill"},
            "apps": {"open_application", "close_application", "list_installed_apps"},
            "coding": {
                "write_code", "code_inspect", "inspect_repository_imports", "build_project",
                "workspace_list", "workspace_read", "workspace_search", "workspace_diff",
                "workspace_propose_patch", "workspace_symbol_index",
                "run_project_tests", "run_linter", "run_type_checker",
                "git_status", "git_diff", "git_commit", "code_review", "dependency_audit", "dev_run_tests",
            },
            "files": {
                "open_file", "open_folder", "list_directory", "search_files", "search_file_content",
                "read_text_file", "write_text_file", "create_folder", "copy_file", "move_file",
                "compare_files", "archive_files", "analyze_storage", "find_duplicates",
                "organize_folder", "batch_rename", "convert_file", "clean_temp",
            },
            "knowledge": {name for name in schemas if name.startswith("knowledge_")},
            "memory": {"memory_search", "remember_preference", "list_preferences"},
            "comms": {"create_reminder", "list_reminders", "draft_email", "list_drafts", "email_template_info", "broadcast_message"},
            "cockpit": {
                "executive_briefing", "list_windows", "focus_window", "snap_window",
                "read_clipboard", "write_clipboard", "capture_screen", "send_hotkey", "scroll_window",
            },
            "system": {
                "system_info", "hardware_profile", "ai_fleet_profile", "list_processes",
                "process_search", "volume", "health_check", "network_diag", "backup_create", "quick_cleanup",
            },
            "visual": {"generate_image"},
        }
        selected: set[str] = set()
        if any(w in text for w in ("search", "internet", "web", "google", "website", "url", "fetch", "research", "compare", "summarize")):
            selected |= groups["web"] | groups["knowledge"]
        if any(w in text for w in ("scrape", "table", "price", "crawl", "form", "autofill")):
            selected |= groups["scrape"]
        if any(w in text for w in ("app", "open", "launch", "close", "installed", "start")):
            selected |= groups["apps"]
        if any(w in text for w in ("code", "program", "script", "function", "class", "python", "javascript", "java", "rust", "c++", "html", "website", "web app", "typescript", "kotlin", "ruby", "vue", "git", "commit", "diff", "lint", "test", "review", "dependency", "patch")):
            selected |= groups["coding"]
        if "break-even" in text or "break even" in text:
            selected.add("business_break_even")
        if any(w in text for w in ("file", "folder", "directory", "document", "read", "write", "duplicate", "storage", "disk", "organize", "rename", "archive", "zip", "copy", "move", "convert")):
            selected |= groups["files"]
        if any(w in text for w in ("remember", "memory", "preference", "name")):
            selected |= groups["memory"]
        if any(w in text for w in ("remind", "reminder", "email", "mail", "draft", "broadcast", "notify")):
            selected |= groups["comms"]
        if any(w in text for w in ("window", "clipboard", "screenshot", "capture screen", "briefing", "hotkey", "snap", "scroll")):
            selected |= groups["cockpit"]
        if any(w in text for w in ("system", "computer", "hardware", "volume", "process", "health", "network", "ping", "dns", "backup", "cleanup", "temp")):
            selected |= groups["system"]
        if any(w in text for w in ("image", "picture", "draw", "render", "poster", "artwork", "wallpaper", "illustration")):
            selected |= groups["visual"]
        # Conversational requests need no tool catalog; action-style queries receive at most 14 schemas.
        action_terms = (
            "open ", "launch ", "search ", "google ", "fetch ", "write ", "program ", "script ",
            "create ", "read ", "list ", "close ", "find ", "run ", "inspect ", "analyze ",
            "build ", "develop ", "calculate ", "agent:", "research ", "compare ", "summarize ",
            "remind ", "draft ", "check ", "show ", "organize ", "rename ", "backup ", "clean ",
            "scrape ", "crawl ", "capture ", "screenshot", "git ", "review ", "audit ", "generate ",
            "draw ", "focus ", "snap ", "copy ", "move ", "convert ", "archive ", "briefing",
        )
        if not any(term in text for term in action_terms):
            return {}
        matched_names = [name for name in schemas if name in selected]
        return {name: schemas[name] for name in matched_names[:14]}

    def _completion_budget(self, text: str, role: str) -> int:
        base_tokens = max(self.config.max_tokens, int(self._resolve_runtime_tuning()["max_tokens"]))
        lowered = text.lower()
        if role == "coder" or any(word in lowered for word in ("write code", "program in", "implement", "generate code", "build a website", "develop a website", "resume", "résumé", "architecture", "refactor")):
            return max(1536, min(3072, base_tokens * 4))
        if any(word in lowered for word in ("search", "research", "explain", "compare", "everything", "from start", "step by step", "analyze", "guide", "tutorial")):
            return max(900, min(2048, base_tokens * 2))
        if role == "planner":
            return max(384, min(1024, base_tokens * 2))
        return max(128, min(384, base_tokens))

    def complete(
        self,
        user_text: str,
        history: list[dict[str, Any]],
        preferences: list[dict[str, Any]],
        schemas: dict[str, Any],
        personality_instruction: str = "Be warm, clear, and helpful.",
        *,
        connect: bool = True,
        pull_missing: bool = False,
        role: str = "chat",
        retrieved_memories: list[dict[str, Any]] | None = None,
        observations: list[StructuredObservation] | None = None,
        cancel_token: CancellationToken | None = None,
    ) -> str:
        # Ensure ContextManager reflects hardware-tuned context capacity before assembly.
        self._resolve_runtime_tuning()
        preference_text = "; ".join(f"{row['key']}={row['value']}" for row in preferences[:20])
        relevant_schemas = self._schemas_for_query(user_text, schemas)
        business_guidance = ""
        if re.search(r"\b(business|earn|income|profit|revenue|money|startup|entrepreneur|pricing|customers|sales)\b", user_text, re.I):
            business_guidance = ("For business coaching, ask about the user's skills, location, time, budget and goals when essential. "
                "Give practical lawful options, customer validation steps, acquisition channels, startup costs and unit economics, "
                "then a small actionable plan. Label examples and assumptions; do not promise income or invent market data. "
                "Identify risks and suggest qualified local tax, legal or financial advice when appropriate. "
                "Never spend, invest, contact people or publish without the normal authorization.")
        is_agent_goal = user_text.lstrip().lower().startswith("agent:")
        if relevant_schemas or is_agent_goal:
            tools_block = (
                '{"type":"tool","tool":"TOOL_NAME","arguments":{}}\n'
                '{"type":"plan","objective":"desired result","steps":[{"step_id":"step_1","tool":"TOOL_NAME","arguments":{},"depends_on":[]}]}\n'
                '{"type":"chat","content":"helpful response"}\n'
                '{"type":"clarify","content":"one specific question"}\n'
                f"Relevant tools and exact argument rules: {json.dumps(relevant_schemas, separators=(',', ':'))}\n"
                "Plans are bounded, dependency-validated graphs and require owner approval or an approved low-risk autonomy policy before steps run.\n"
                "Rules:\n"
                f"- {business_guidance}\n"
                "- For break-even calculations use business_break_even only if price, variable cost per unit and fixed cost per period were all provided; never guess amounts.\n"
                '- When the request begins with "agent:", treat the rest as an owner goal. Propose a bounded plan using only listed tools and exact arguments, or ask a specific clarification if necessary. Never claim the goal is already completed. A plan can contain one step, but tools requiring individual approval must be proposed as a single tool, not in a plan. Do not invent missing paths or facts.\n'
                "- Use a tool only when the user requests an action it can actually perform.\n"
                "- Never invent tools, arguments, paths, command lines, or action results.\n"
                "- Use clarify if a path, application, or other required detail is ambiguous.\n"
            )
        else:
            # Compact conversational prompt: avoids ~200 tokens of unused tool/plan schema overhead for faster TTFT.
            tools_block = (
                '{"type":"chat","content":"helpful response"}\n'
                '{"type":"clarify","content":"one specific question"}\n'
                "Rules:\n"
                + (f"- {business_guidance}\n" if business_guidance else "")
                + "- Give a direct, accurate, well-structured answer with concrete examples when helpful; stay concise on simple questions.\n"
            )
        base_system = f"""You are HINATA, a local-first personal assistant running on the owner's Windows laptop.
Use this response style: {personality_instruction}
Be honest about uncertainty; never claim an action succeeded before tool verification.
Return ONE compact JSON object. For chat replies, answer naturally and completely; do not apply a word limit.
Select one of these forms:
{tools_block}- For software and website requests, act as a careful engineer: clarify essential requirements, propose practical architecture, accessibility and security, and distinguish untested code from verified results. Use build_project only with a specified destination; do not claim deployment.
- For resumes or CVs, use only facts supplied by the user. Ask for missing experience, education and target role; never invent employers, dates, qualifications or metrics. Draft editable, ATS-friendly text, and do not save or share it without a request.
- For general questions or small talk (such as "Hello") use chat; do not claim to have performed an action.
- Example: user says "Hello" -> {{"type":"chat","content":"Hello! How can I help you today?"}}
- When in doubt, answer with type chat rather than guessing a tool.
- Approved user preferences: {preference_text or 'none'}
- Voice and speaker scores are not authentication. Sensitive tools require separate approval.
"""
        system, messages, context_audit = self.context_manager.assemble(
            system_prompt=base_system,
            user_text=user_text,
            history=history,
            retrieved_memories=retrieved_memories,
            observations=observations,
        )
        if context_audit["overflow"]:
            raise OllamaError("Request and tool instructions exceed the configured context budget; shorten the request or increase context_tokens.")
        active_role_model = (self.router.model_for_role(role) or "").lower()
        use_json_format = not self._is_reasoning_model(active_role_model)
        try:
            raw_reply = self.chat(
                messages,
                system,
                connect=connect,
                pull_missing=pull_missing,
                format="json" if use_json_format else None,
                role=role,
                keep_alive=self.config.keep_alive,
                num_predict=self._completion_budget(user_text, role),
                cancel_token=cancel_token,
            )
        except OllamaError as exc:
            # Older builds or reasoning models may reject the "format" field; retry once without it.
            if "format" not in str(exc).lower() or isinstance(exc, ModelUnavailableError):
                raise
            raw_reply = self.chat(
                messages,
                system,
                connect=connect,
                pull_missing=pull_missing,
                role=role,
                keep_alive=self.config.keep_alive,
                num_predict=self._completion_budget(user_text, role),
                cancel_token=cancel_token,
            )
        if "<think>" in raw_reply.lower():
            from hinata.core.jarvis_models import strip_reasoning_traces

            return strip_reasoning_traces(raw_reply)
        return raw_reply

    def attach_benchmark_store(self, store: ModelBenchmarkStore) -> None:
        self.router.benchmark_store = store

    def benchmark(
        self,
        prompt: str = "Reply with JSON: {\"ok\": true}",
        *,
        role: str = "chat",
    ) -> dict[str, Any]:
        """Run a lightweight local latency and token-throughput benchmark against loopback Ollama."""
        started = time.monotonic()
        first_token_ms: float | None = None
        chunks: list[str] = []

        def _on_tok(piece: str) -> None:
            nonlocal first_token_ms
            if first_token_ms is None:
                first_token_ms = round((time.monotonic() - started) * 1000.0, 2)
            chunks.append(piece)

        try:
            list(
                self.stream_chat(
                    [{"role": "user", "content": prompt}],
                    "Return a short JSON reply.",
                    on_token=_on_tok,
                    num_predict=32,
                )
            )
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            full_text = "".join(chunks)
            est_tokens = max(1, len(full_text) // 4)
            tps = round(est_tokens / max(0.001, elapsed_ms / 1000.0), 2)
            json_ok = False
            try:
                parsed_out = json.loads(full_text.strip())
                json_ok = isinstance(parsed_out, dict)
            except Exception:
                json_ok = False
            model_id = self._last_model_identity or self.config.model
            model_name, _, digest = model_id.partition("@")
            bench_id = ""
            if self.router.benchmark_store is not None and model_name:
                caps = self.capabilities(model_name)
                bench_id = self.router.benchmark_store.record(
                    model_name=model_name,
                    role=role,
                    digest=digest or caps.digest,
                    cold_start_ms=first_token_ms or elapsed_ms,
                    warm_latency_ms=elapsed_ms,
                    tokens_per_second=tps,
                    json_valid=json_ok,
                    estimated_ram_mb=caps.estimated_ram_mb,
                    hardware_profile=str(self._resolve_runtime_tuning().get("profile_name", "")),
                )
            return {
                "available": True,
                "benchmark_id": bench_id,
                "model_identity": self._last_model_identity,
                "json_valid": json_ok,
                "time_to_first_token_ms": first_token_ms or elapsed_ms,
                "total_latency_ms": elapsed_ms,
                "estimated_output_tokens": est_tokens,
                "estimated_tokens_per_second": tps,
            }
        except OllamaError as exc:
            return {
                "available": False,
                "error": str(exc),
                "model_identity": self.config.model,
            }
