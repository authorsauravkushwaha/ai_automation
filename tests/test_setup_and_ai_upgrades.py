"""Regression tests for setup/installation reliability and AI speed/power upgrades."""

from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from hinata.automation.research_synthesizer import ResearchSynthesizer
from hinata.config import OllamaConfig, load_config
from hinata.core.assistant import HinataAssistant
from hinata.core.llm_manager import LLMManager
from hinata.core.ollama_service import OllamaService
from hinata.core.planner import PLAN_SAFE_TOOLS
from hinata.core.providers import HardwareCapabilityService
from hinata.core.reasoning import ThinkingEngine
from hinata.security.action_validator import ActionValidator
from tests.helpers import make_assistant
from tests.test_ollama_connection import StubOllama

ROOT = Path(__file__).resolve().parent.parent


class SetupReliabilityRegressionTests(unittest.TestCase):
    def test_example_config_allows_ultron_startup_defaults(self) -> None:
        config = load_config(ROOT / "config.example.toml")
        self.assertFalse(config.explicit_thinking_mode)
        self.assertFalse(config.explicit_autonomy_mode)
        self.assertEqual(config.thinking.mode, "balanced")
        self.assertEqual(config.agentic.autonomy_mode, "APPROVED_PLAN")
        with tempfile.TemporaryDirectory() as tmp:
            config.data_dir = Path(tmp) / "data"
            config.security.allowed_roots = [Path(tmp)]
            config.ollama.enabled = False
            assistant = HinataAssistant(config, llm_enabled=False)
            try:
                status = assistant.ultron_status()
                self.assertTrue(status["enabled"])
                self.assertEqual(status["thinking_mode"], assistant._hardware_thinking_default()[0])
                self.assertEqual(status["autonomy_mode"], "LOW_RISK_AUTONOMY")
            finally:
                assistant.close()

    def test_setup_ps1_hardening_against_powershell_51_pitfalls(self) -> None:
        script = (ROOT / "setup.ps1").read_text(encoding="utf-8")
        # 100% ASCII-only for Windows PowerShell 5.1 compatibility.
        script.encode("ascii")
        # Pip resilience env vars.
        self.assertIn('$env:PIP_PREFER_BINARY = "1"', script)
        self.assertIn('$env:PIP_DEFAULT_TIMEOUT = "120"', script)
        self.assertIn('$env:PIP_RETRIES = "5"', script)
        # Safe stderr & multi-line JSON capture helper.
        self.assertIn("function Invoke-NativeCapture", script)
        self.assertIn('-join "`n"', script)
        # Offscreen Qt platform during setup tests.
        self.assertIn('$env:QT_QPA_PLATFORM = "offscreen"', script)
        # Ollama starts BEFORE version check to avoid stopped-daemon stderr failure.
        self.assertLess(
            script.index("Start-OllamaService -Executable $OllamaPath"),
            script.index("Get-OllamaVersion -Executable $OllamaPath"),
        )
        # Network downloads retry automatically.
        self.assertIn("-Retries 3", script)

    def test_pyproject_image_extra_compatible_with_modern_huggingface_hub(self) -> None:
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        image_deps = data["project"]["optional-dependencies"]["image"]
        self.assertTrue(any("huggingface-hub>=0.23,<3" in dep for dep in image_deps))
        self.assertTrue(any("transformers>=4.44,<6" in dep for dep in image_deps))

    def test_run_tests_sets_offscreen_qt_default(self) -> None:
        content = (ROOT / "scripts" / "run_tests.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")', content)

    def test_ensure_components_uses_prefer_binary_and_retries_once(self) -> None:
        from scripts import ensure_components

        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            code = 1 if len(calls) == 1 else 0
            return subprocess.CompletedProcess(cmd, code)

        with patch.object(ensure_components.subprocess, "run", side_effect=fake_run), patch.object(
            ensure_components, "missing_components", return_value=[]
        ):
            rc = ensure_components.install_components(None)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 2)
        self.assertIn("--prefer-binary", calls[0])
        self.assertIn("--timeout", calls[0])
        self.assertIn("--retries", calls[0])


class AISpeedAndPowerTests(unittest.TestCase):
    def test_hardware_auto_tuning_accelerates_capable_hosts_without_mutating_defaults(self) -> None:
        config = OllamaConfig(hardware_profile="auto")
        self.assertEqual(config.threads, 2)
        self.assertEqual(config.context_tokens, 2048)

        fake_hw = {
            "recommended_profile": {
                "profile_name": "accelerated",
                "recommended_threads": 8,
                "recommended_context_tokens": 8192,
                "recommended_max_tokens": 1536,
                "gpu_layers": -1,
            }
        }
        manager = LLMManager(config)
        with patch.object(HardwareCapabilityService, "detect", return_value=fake_hw):
            opts = manager._build_options()
        self.assertEqual(opts["num_thread"], 8)
        self.assertEqual(opts["num_ctx"], 8192)
        self.assertEqual(opts["num_gpu"], -1)
        self.assertEqual(opts["num_batch"], 512)
        self.assertEqual(manager.context_manager.max_context_tokens, 8192)
        # Base config stays intact.
        self.assertEqual(config.threads, 2)
        self.assertEqual(config.context_tokens, 2048)

        # Conservative profile stays strictly bounded.
        conservative = LLMManager(OllamaConfig(hardware_profile="conservative_cpu"))
        c_opts = conservative._build_options()
        self.assertEqual(c_opts["num_thread"], 2)
        self.assertEqual(c_opts["num_ctx"], 2048)
        self.assertEqual(c_opts["num_gpu"], 0)

    def test_reasoning_models_skip_strict_json_format_in_chat(self) -> None:
        stub = StubOllama(models=["deepseek-r1:7b"], chat_content='{"critical_findings":[]}')
        self.addCleanup(stub.close)
        manager = LLMManager(OllamaConfig(host=stub.url, model="deepseek-r1:7b"))
        manager.chat([{"role": "user", "content": "hi"}], "sys", format="json")
        self.assertNotIn("format", stub.chat_payload)

    def test_warmup_preloads_once_and_respects_keep_alive(self) -> None:
        stub = StubOllama()
        self.addCleanup(stub.close)
        manager = LLMManager(OllamaConfig(host=stub.url, keep_alive="5m"))
        self.assertTrue(manager.warmup())
        self.assertIn("/api/generate", stub.requests)
        count_after_first = stub.requests.count("/api/generate")
        self.assertTrue(manager.warmup())
        self.assertEqual(stub.requests.count("/api/generate"), count_after_first)

        # Zero keep_alive skips warmup.
        no_keep = LLMManager(OllamaConfig(host=stub.url, keep_alive=0))
        self.assertFalse(no_keep.warmup())

    def test_expanded_tool_routing_unlocks_superpowers_and_keeps_chat_compact(self) -> None:
        schemas = ActionValidator().tool_descriptions()
        self.assertEqual(LLMManager._schemas_for_query("Hello, how are you?", schemas), {})
        self.assertIn("deep_research", LLMManager._schemas_for_query("research quantum computing", schemas))
        self.assertIn("git_status", LLMManager._schemas_for_query("check git diff and status", schemas))
        self.assertIn("create_reminder", LLMManager._schemas_for_query("remind me to call Mom", schemas))
        self.assertIn("find_duplicates", LLMManager._schemas_for_query("find duplicate files in Downloads", schemas))
        self.assertIn("health_check", LLMManager._schemas_for_query("check system health and network", schemas))
        self.assertIn("generate_image", LLMManager._schemas_for_query("generate an image of a skyline", schemas))
        self.assertLessEqual(
            len(LLMManager._schemas_for_query("search files code git research system health image remind", schemas)),
            14,
        )

    def test_zero_llm_fast_path_resolves_exact_contracts_instantly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assistant = make_assistant(tmp, llm_enabled=True)
            try:
                assistant.set_thinking_mode("ultra")
                assistant.orchestrator.thinking_enabled = True
                assistant.llm.complete = MagicMock(side_effect=AssertionError("LLM should not be called"))
                response = assistant.process_text("What is 17 * 23? Return only the integer.")
                self.assertTrue(response.success)
                self.assertEqual(response.text, "391")
                assistant.llm.complete.assert_not_called()
                self.assertEqual(response.data["thinking"]["model_calls"], 0)
                self.assertEqual(response.data["thinking"]["confidence"], "high")

                # Non-computable contracts fall through to the model cleanly without error.
                assistant.llm.complete = MagicMock(return_value='{"type":"chat","content":"Guido"}')
                fallback = assistant.process_text("Who invented Python? Return only the name.")
                self.assertTrue(fallback.success)
                self.assertEqual(fallback.text, "Guido")
                assistant.llm.complete.assert_called_once()
            finally:
                assistant.close()

    def test_first_draft_receives_vetted_memories_for_nontrivial_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assistant = make_assistant(tmp, llm_enabled=True)
            try:
                assistant.orchestrator.thinking_enabled = False
                assistant.memory.propose_record(
                    memory_type="project",
                    content="Project Phoenix runs on port 8443 using FastAPI.",
                    namespace="project",
                    provenance="owner_input",
                    confidence=0.95,
                    verification_status="verified",
                    approval_status="approved",
                )
                captured: dict[str, object] = {}

                def fake_complete(*args: object, **kwargs: object) -> str:
                    captured["retrieved_memories"] = kwargs.get("retrieved_memories")
                    return '{"type":"chat","content":"Project Phoenix uses port 8443."}'

                assistant.llm.complete = fake_complete  # type: ignore[method-assign]
                response = assistant.process_text("What port does Project Phoenix run on?")
                self.assertTrue(response.success)
                memories = captured.get("retrieved_memories")
                self.assertIsInstance(memories, list)
                assert isinstance(memories, list)
                self.assertTrue(any("8443" in str(item.get("content", "")) for item in memories))

                # Short greetings skip retrieval.
                captured.clear()
                assistant.process_text("Hello there")
                self.assertIsNone(captured.get("retrieved_memories"))
            finally:
                assistant.close()

    def test_thinking_progress_callback_emits_stages_and_uses_configured_keep_alive(self) -> None:
        seen_stages: list[str] = []
        seen_keep_alives: list[object] = []

        class FakeLLM:
            config = OllamaConfig(keep_alive="10m")

            def chat(self, messages, system, **kwargs):
                seen_keep_alives.append(kwargs.get("keep_alive"))
                prompt = messages[0]["content"]
                if "Restate the request" in prompt or "RECON" in prompt or "List the core requirements" in prompt:
                    return "- Answer clearly"
                return '{"critical_findings":[]}'

        engine = ThinkingEngine(FakeLLM(), mode="balanced")
        engine.set_progress_callback(seen_stages.append)
        engine.think(
            "Explain how Python generators save memory when iterating large files",
            draft_fn=lambda: "Generators yield one item at a time instead of loading all items into memory.",
        )
        self.assertTrue(seen_stages)
        self.assertTrue(all(ka == "10m" for ka in seen_keep_alives))

    def test_ollama_spawn_enables_kv_cache_quantization_and_preserves_safety_cap(self) -> None:
        service = OllamaService(OllamaConfig(keep_alive="5m"))
        captured_env: dict[str, str] = {}

        def fake_popen(cmd, env=None, **_kwargs):
            captured_env.update(env or {})
            return MagicMock()

        with patch.object(service, "_is_already_listening", return_value=False), patch(
            "hinata.core.ollama_service.subprocess.Popen", side_effect=fake_popen
        ):
            self.assertTrue(service._spawn_server("ollama"))
        self.assertEqual(captured_env["OLLAMA_MAX_LOADED_MODELS"], "1")
        self.assertEqual(captured_env["OLLAMA_FLASH_ATTENTION"], "1")
        self.assertEqual(captured_env["OLLAMA_KV_CACHE_TYPE"], "q8_0")
        self.assertEqual(captured_env["OLLAMA_KEEP_ALIVE"], "5m")

    def test_plan_safe_tools_include_readonly_superpowers_not_mutating_tools(self) -> None:
        for tool in ("deep_research", "compare_topics", "git_status", "health_check", "find_duplicates", "create_reminder"):
            self.assertIn(tool, PLAN_SAFE_TOOLS)
        for unsafe in ("git_commit", "write_text_file", "quarantine_delete_file", "power_control", "build_project", "generate_image"):
            self.assertNotIn(unsafe, PLAN_SAFE_TOOLS)

    def test_compare_topics_executes_research_in_parallel(self) -> None:
        barrier = threading.Barrier(2, timeout=2.0)

        class ParallelWeb:
            def search(self, query: str, *, max_results: int = 4) -> dict[str, object]:
                return {"results": [{"title": query, "url": f"https://example.com/{abs(hash(query))}", "snippet": query, "source": "stub"}]}

        synthesizer = ResearchSynthesizer(ParallelWeb(), llm=None)
        orig = synthesizer.deep_research

        def synced_research(topic: str, **kwargs: object) -> dict[str, object]:
            barrier.wait()
            return orig(topic, **kwargs)  # type: ignore[arg-type]

        synthesizer.deep_research = synced_research  # type: ignore[method-assign]
        t0 = time.monotonic()
        result = synthesizer.compare_topics("Python", "Rust")
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIn("topic_a", result)
        self.assertIn("topic_b", result)


if __name__ == "__main__":
    unittest.main()
