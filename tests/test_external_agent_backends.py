from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hinata.config import HinataConfig, OllamaConfig
from hinata.core.llm_manager import LLMManager
from hinata.security.action_validator import ActionValidator, ValidationError


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit: int) -> bytes:
        return json.dumps({"choices": [{"message": {"content": "Remote answer"}}]}).encode()

    def close(self) -> None:
        return None


class ExternalAgentBackendTests(unittest.TestCase):
    def test_openai_compatible_provider_uses_explicit_vault_resolver(self) -> None:
        config = OllamaConfig(
            provider="openai_compatible",
            api_base_url="http://127.0.0.1:9876/v1",
            api_model="test-model",
        )
        opener = Mock()
        opener.open.return_value = _Response()
        manager = LLMManager(
            config,
            service=Mock(),
            secret_resolver=lambda name: "unit-test-key" if name == config.api_key_secret_name else None,
            online_mode_enabled=True,
        )
        with patch("hinata.security.net_guards.build_loopback_opener", return_value=opener):
            answer = manager.chat([{"role": "user", "content": "hello"}], "system", format="json")
        self.assertEqual(answer, "Remote answer")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:9876/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer unit-test-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_remote_provider_requires_online_mode_allowlist_and_encrypted_vault(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = HinataConfig(data_dir=Path(directory))
            config.ollama.provider = "openai_compatible"
            config.ollama.api_base_url = "https://api.example.com/v1"
            config.ollama.api_model = "model-name"
            config.security.online_mode_enabled = True
            config.security.encrypt_at_rest = True
            config.security.allowed_online_domains = ["api.example.com"]
            config.validate()
            config.security.allowed_online_domains = []
            with self.assertRaisesRegex(ValueError, "allowed_online_domains"):
                config.validate()

    def test_deploy_tool_requires_exactly_one_complete_target(self) -> None:
        validator = ActionValidator()
        with self.assertRaises(ValidationError):
            validator.validate("deploy_project", {"manifest_path": "release.json"})
        with self.assertRaises(ValidationError):
            validator.validate("deploy_project", {
                "manifest_path": "release.json", "ssh_host": "example.com", "staging_dir": "Documents/stage",
            })
        local = validator.validate("deploy_project", {
            "manifest_path": "release.json", "staging_dir": "Documents/stage",
        })
        self.assertEqual(local.arguments["staging_dir"], "Documents/stage")
        ssh = validator.validate("deploy_project", {
            "manifest_path": "release.json", "ssh_host": "staging.example.com", "ssh_user": "deploy",
            "remote_dir": "/srv/hinata", "known_hosts_path": "Documents/known_hosts",
            "health_check_url": "https://staging.example.com/health",
        })
        self.assertNotIn("ssh_port", ssh.arguments)
        self.assertEqual(ssh.arguments["health_check_url"], "https://staging.example.com/health")


if __name__ == "__main__":
    unittest.main()
