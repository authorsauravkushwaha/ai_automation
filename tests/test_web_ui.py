"""Browser-interface tests: token guard, host policy, chat, and approval flow."""

import http.client
import json
import tempfile
import threading
import unittest
from typing import Any
from unittest.mock import patch

from hinata.web.server import build_server
from tests.helpers import make_assistant

_UNSET = object()


class WebUITests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.assistant = make_assistant(temporary.name)
        self.addCleanup(self.assistant.close)
        self.server = build_server(self.assistant, "127.0.0.1", 0)
        self.port = self.server.server_port
        self.token = self.server.web.token
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        token: Any = _UNSET,
        host: str | None = None,
        content_type: str = "application/json",
        raw_body: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            headers: dict[str, str] = {}
            if token is not _UNSET:
                headers["X-HINATA-Token"] = str(token)
            if host is not None:
                headers["Host"] = host
            data: str | None = None
            if raw_body is not None:
                data = raw_body
                headers["Content-Type"] = content_type
            elif body is not None:
                data = json.dumps(body)
                headers["Content-Type"] = content_type
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def api(self, method: str, path: str, body: Any = None, **kwargs: Any) -> tuple[int, Any]:
        kwargs.setdefault("token", self.token)
        status, _, raw = self.request(method, path, body=body, **kwargs)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        return status, payload

    # ------------------------------------------------------------- serving
    def test_web_server_bounds_client_workers_and_socket_deadlines(self) -> None:
        self.assertEqual(self.server.max_workers, 16)
        self.assertEqual(self.server.request_queue_size, 16)
        self.assertEqual(self.server.request_timeout_seconds, 10.0)

    def test_page_embeds_session_token_and_csp(self) -> None:
        status, headers, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        page = raw.decode("utf-8")
        self.assertIn(self.token, page)
        self.assertNotIn("__HINATA_TOKEN__", page)
        self.assertIn("Content-Security-Policy", headers)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_static_assets_are_served(self) -> None:
        for path, marker in [("static/style.css", b"HINATA"), ("static/app.js", b"hinata-token")]:
            with self.subTest(path=path):
                status, headers, raw = self.request("GET", f"/{path}")
                self.assertEqual(status, 200)
                self.assertIn(marker, raw)
                self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_unknown_path_is_404(self) -> None:
        status, _ = self.api("GET", "/api/nope")
        self.assertEqual(status, 404)

    # ------------------------------------------------------------ security
    def test_api_requires_session_token(self) -> None:
        status, _ = self.api("GET", "/api/state", token="")
        self.assertEqual(status, 403)
        status, _ = self.api("GET", "/api/state", token="wrong-token")
        self.assertEqual(status, 403)
        status, payload = self.api("POST", "/api/ask", {"text": "system info"}, token="")
        self.assertEqual(status, 403)
        self.assertIsNone(payload.get("text"))

    def test_host_header_policy_blocks_rebinding(self) -> None:
        status, _ = self.api("GET", "/api/state", host="evil.example.com")
        self.assertEqual(status, 403)
        status, _ = self.api("GET", "/api/state", host=f"evil.example.com:{self.port}")
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/", host=f"evil.example.com:{self.port}")
        self.assertEqual(status, 403)
        status, payload = self.api("GET", "/api/state", host=f"localhost:{self.port}")
        self.assertEqual(status, 200)
        self.assertFalse(payload["llm_enabled"])

    def test_unsafe_bind_and_wildcard_host_allowlist_are_refused(self) -> None:
        for host in ("0.0.0.0", "::", "192.0.2.5", "example.test"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "loopback|session token"):
                build_server(self.assistant, host, 0, allow_hosts=["example.test"])
        with self.assertRaisesRegex(ValueError, "Wildcard Host"):
            build_server(self.assistant, "127.0.0.1", 0, allow_hosts=["*"])

    def test_explicit_allow_host_widens_policy(self) -> None:
        self.server.web.allowed_hosts.add("preview.example.app")
        status, _ = self.api("GET", "/api/state", host="preview.example.app")
        self.assertEqual(status, 200)

    def test_post_requires_json_content_type(self) -> None:
        status, payload = self.api(
            "POST", "/api/ask", raw_body="text=system+info", content_type="text/plain"
        )
        self.assertEqual(status, 415)
        self.assertEqual(payload["error"], "json_required")

    def test_post_rejects_oversized_body(self) -> None:
        status, payload = self.api(
            "POST", "/api/ask", raw_body=json.dumps({"text": "x" * (70 * 1024)})
        )
        self.assertEqual(status, 413)
        self.assertEqual(payload["error"], "body_too_large")

    def test_invalid_json_is_rejected(self) -> None:
        status, payload = self.api("POST", "/api/ask", raw_body="{not json")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_json")

    # ---------------------------------------------------------------- chat
    def test_ask_system_info_succeeds(self) -> None:
        status, payload = self.api("POST", "/api/ask", {"text": "system info"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["status"], "completed")
        self.assertIn("os", payload["text"])
        self.assertFalse(payload["needs_confirmation"])

    def test_background_goal_api_queues_and_exposes_durable_status(self) -> None:
        with patch.object(self.assistant, "start_autonomous_goal", return_value={
            "run_id": "goal-test-run", "state": "QUEUED",
        }) as start:
            status, payload = self.api("POST", "/api/goal/start", {
                "text": "create folder Documents/demo", "autonomy_mode": "LOW_RISK_AUTONOMY",
                "max_cycles": 2,
            })
        self.assertEqual(status, 202)
        self.assertEqual(payload["goal_run"]["run_id"], "goal-test-run")
        start.assert_called_once()
        with patch.object(self.assistant.orchestrator, "autonomous_goal_status", return_value={
            "run_id": "goal-test-run", "state": "EXECUTING", "worker_alive": True,
        }):
            status, payload = self.api("GET", "/api/goal-runs/goal-test-run")
        self.assertEqual(status, 200)
        self.assertEqual(payload["goal_run"]["state"], "EXECUTING")

    def test_background_goal_approval_endpoint_requires_boolean(self) -> None:
        status, payload = self.api("POST", "/api/goal/approve", {"run_id": "run-1", "approved": "yes"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_approval")
        with patch.object(self.assistant.orchestrator, "resume_autonomous_goal", return_value={
            "run_id": "run-1", "state": "QUEUED", "approved": True,
        }) as resume:
            status, payload = self.api("POST", "/api/goal/approve", {"run_id": "run-1", "approved": True})
        self.assertEqual(status, 200)
        self.assertTrue(payload["approved"])
        resume.assert_called_once_with("run-1", approved=True)

    def test_empty_request_is_rejected(self) -> None:
        status, payload = self.api("POST", "/api/ask", {"text": "   "})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "empty_request")

    def test_history_reflects_conversation(self) -> None:
        self.api("POST", "/api/ask", {"text": "system info"})
        status, payload = self.api("GET", "/api/history")
        self.assertEqual(status, 200)
        self.assertTrue(any(row["role"] == "user" for row in payload))
        self.assertTrue(any(row["role"] == "assistant" for row in payload))

    # ----------------------------------------------------------- approvals
    def test_approval_flow_deny_then_approve(self) -> None:
        status, payload = self.api("POST", "/api/ask", {"text": "remember that my editor is vim"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["needs_confirmation"])
        self.assertEqual(payload["action"]["tool"], "remember_preference")

        # A new request while a gate is pending must be refused.
        status, blocked = self.api("POST", "/api/ask", {"text": "system info"})
        self.assertEqual(status, 409)
        self.assertEqual(blocked["error"], "approval_pending")

        # Deny: nothing executes.
        status, denied = self.api("POST", "/api/approve", {"approved": False})
        self.assertEqual(status, 200)
        self.assertEqual(denied["status"], "cancelled")

        # Approve the same request again: the saved preference now exists.
        status, payload = self.api("POST", "/api/ask", {"text": "remember that my editor is vim"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["needs_confirmation"])
        status, approved = self.api("POST", "/api/approve", {"approved": True})
        self.assertEqual(status, 200)
        self.assertTrue(approved["success"])
        self.assertIn("editor", approved["text"])
        status, prefs = self.api("POST", "/api/ask", {"text": "list preferences"})
        self.assertEqual(status, 200)
        self.assertIn("vim", prefs["text"])

    def test_approve_without_pending_gate_is_409(self) -> None:
        status, payload = self.api("POST", "/api/approve", {"approved": True})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "nothing_pending")

    def test_approve_decision_must_be_boolean(self) -> None:
        status, payload = self.api("POST", "/api/approve", {"approved": "yes"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_decision")

    # ------------------------------------------------------------- thinking
    def test_think_mode_change_and_validation(self) -> None:
        status, payload = self.api("POST", "/api/think", {"mode": "quick"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["resolved"], "quick")
        status, payload = self.api("POST", "/api/think", {"mode": "warp"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_mode")


if __name__ == "__main__":
    unittest.main()
