"""Loopback-first browser front end for HINATA, built on the standard library.

The desktop window remains the primary interface. ``hinata web`` exposes the
same assistant core (same orchestrator, same permission manager, same approval
and PIN gates) to a browser so the owner can chat from a local tab.

Security posture
----------------
* Binds to a numeric loopback address only; non-loopback binds are refused.
* Every ``/api/`` call must carry the per-run session token embedded in the
  served page. No CORS headers are sent. The token is not user authentication.
* The ``Host`` header must be a loopback name or an explicitly allowed host.
  Host validation is a DNS-rebinding guard, not peer authentication; remote
  access requires an authenticated reverse proxy in front of this loopback UI.
* Approvals resume the exact action or plan the server produced. The browser
  only sends yes/no (plus a PIN when demanded); it never supplies tool
  arguments back to the engine.
* POST bodies must be small JSON documents; anything else is refused.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from hinata import __version__
from hinata.core.assistant import HinataAssistant
from hinata.core.types import ActionRequest, AssistantResponse

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MAX_BODY_BYTES = 64 * 1024
_MAX_TEXT_CHARS = 8000
_THINK_MODES = ("off", "quick", "balanced", "deep", "ultra")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_TOKEN_PLACEHOLDER = "__HINATA_TOKEN__"  # noqa: S105 - template marker, not a secret


def _normalize_loopback_bind(host: str) -> str:
    """Return a numeric loopback bind address or reject the requested exposure."""
    cleaned = str(host).strip().strip("[]").lower()
    if cleaned == "localhost":
        # Avoid resolver/hosts-file surprises and make the default deterministic.
        return "127.0.0.1"
    try:
        address = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValueError("HINATA web may bind only to a loopback IP address (127.0.0.0/8 or ::1)") from exc
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if not address.is_loopback:
        raise ValueError("HINATA web refuses non-loopback binds because the page contains a session token")
    return str(address)


_PAGE_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; form-action 'none'"
)


def _serialize_response(response: AssistantResponse) -> dict[str, Any]:
    """Project an AssistantResponse for the browser.

    ``AssistantResponse`` already redacts secrets centrally; only a bounded,
    explicit subset of ``data`` is forwarded so internal payloads never leak.
    """
    thinking = response.data.get("thinking")
    task_id = response.data.get("task_id")
    return {
        "text": response.text,
        "success": response.success,
        "status": response.status,
        "needs_confirmation": response.needs_confirmation,
        "needs_plan_confirmation": response.needs_plan_confirmation,
        "needs_pin": response.needs_pin,
        "action": (
            {"tool": response.action.tool, "arguments": response.action.arguments}
            if response.action is not None
            else None
        ),
        "plan_actions": [
            {"tool": action.tool, "arguments": action.arguments}
            for action in response.plan_actions
        ],
        "thinking": thinking if isinstance(thinking, dict) else None,
        "task_id": task_id if isinstance(task_id, str) else None,
        "goal_run": response.data.get("goal_run") if isinstance(response.data.get("goal_run"), dict) else None,
    }


class WebApp:
    """Server-side session state: token, host policy, and the pending approval.

    All assistant calls are serialized through one lock because the core is a
    single-owner engine (the desktop and CLI front ends are single-threaded in
    exactly the same way).
    """

    def __init__(self, assistant: HinataAssistant, allow_hosts: tuple[str, ...] | list[str] = ()) -> None:
        self.assistant = assistant
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.pending: AssistantResponse | None = None
        if any(str(host).strip() == "*" for host in allow_hosts):
            raise ValueError("Wildcard Host access is disabled; configure specific trusted proxy hostnames")
        extras = {str(host).strip().lower() for host in allow_hosts if str(host).strip()}
        if any(any(char in host for char in "\\/\r\n @?#") for host in extras):
            raise ValueError("Allowed Host entries must be hostnames or IP literals, without paths or whitespace")
        self.allowed_hosts = set(_LOOPBACK_HOSTS) | extras
        self.page = (_STATIC_DIR / "index.html").read_text(encoding="utf-8").replace(
            _TOKEN_PLACEHOLDER, self.token
        ).encode("utf-8")
        self.static = {
            "static/style.css": (
                (_STATIC_DIR / "style.css").read_bytes(),
                "text/css; charset=utf-8",
            ),
            "static/app.js": (
                (_STATIC_DIR / "app.js").read_bytes(),
                "text/javascript; charset=utf-8",
            ),
        }

    # ------------------------------------------------------------------ state
    def state(self) -> dict[str, Any]:
        with self.lock:
            assistant = self.assistant
            return {
                "version": __version__,
                "owner": assistant.personality.owner_name,
                "llm_enabled": bool(assistant.orchestrator.llm_enabled),
                "model": (assistant.config.ollama.api_model if assistant.config.ollama.provider == "openai_compatible"
                          else assistant.config.ollama.model or "(first installed model)"),
                "model_provider": assistant.config.ollama.provider,
                "autonomy_mode": assistant.orchestrator.autonomy_mode,
                "thinking": assistant.thinking_status(),
                "ultron": assistant.ultron_status(),
                "strict_offline": assistant.config.security.strict_offline,
                "web_search_enabled": assistant.config.security.web_search_enabled,
                "approval_pending": self.pending is not None,
                "runtime": assistant.runtime_observability_snapshot(),
            }

    def history(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.lock:
            return self.assistant.memory.recent_messages(limit)

    # ------------------------------------------------------------- processing
    def _capture(self, response: AssistantResponse) -> dict[str, Any]:
        """Remember the exact pending gate server-side; never trust the client."""
        gated = (
            response.needs_plan_confirmation
            or (response.needs_confirmation and response.action is not None)
            or (response.needs_pin and response.action is not None)
        )
        self.pending = response if gated else None
        return _serialize_response(response)

    def ask(self, text: str) -> tuple[int, dict[str, Any]]:
        if not isinstance(text, str) or not text.strip():
            return 400, {"error": "empty_request", "message": "Type a request first."}
        if len(text) > _MAX_TEXT_CHARS:
            return 413, {"error": "request_too_long", "message": f"Requests are limited to {_MAX_TEXT_CHARS} characters."}
        with self.lock:
            if self.pending is not None:
                return 409, {
                    "error": "approval_pending",
                    "message": "Resolve the pending approval before sending a new request.",
                }
            response = self.assistant.process_text(text.strip())
            return 200, self._capture(response)

    def approve(self, approved: bool, pin: str | None = None) -> tuple[int, dict[str, Any]]:
        with self.lock:
            pending = self.pending
            if pending is None:
                return 409, {"error": "nothing_pending", "message": "There is no action awaiting approval."}
            if not approved:
                task_id = pending.data.get("task_id")
                if isinstance(task_id, str) and task_id:
                    self.assistant.tasks.cancel_pending(task_id)
                self.pending = None
                return 200, _serialize_response(
                    AssistantResponse("Cancelled. Nothing was executed.", True, "cancelled")
                )
            if pending.needs_plan_confirmation:
                task_id = pending.data.get("task_id")
                response = self.assistant.execute_plan(
                    pending.plan_actions,
                    task_id=task_id if isinstance(task_id, str) and task_id else None,
                    source="text",
                    confirmed_plan=True,
                )
                if pending.data.get("autonomous_goal") and isinstance(task_id, str) and task_id:
                    goal = str(pending.data.get("goal_text", ""))
                    mode = str(pending.data.get("autonomy_mode", "APPROVED_PLAN"))
                    result = self.assistant.run_autonomous_goal(
                        goal, autonomy_mode=mode, task_id=task_id, skip_clarification=True
                    )
                    response = AssistantResponse(
                        result.summary, result.accepted, result.status,
                        data={"task_id": result.final_task_id, "goal_run": result.to_dict()},
                    )
            elif pending.action is not None:
                if pending.needs_pin:
                    if not isinstance(pin, str) or not pin:
                        return 400, {"error": "pin_required", "message": "This action requires your HINATA PIN."}
                    response = self.assistant.resume(pending.action, source="text", pin=pin)
                else:
                    response = self.assistant.resume(pending.action, source="text")
            else:
                self.pending = None
                return 200, _serialize_response(
                    AssistantResponse("The pending action is no longer available; nothing was executed.", False, "invalid")
                )
            return 200, self._capture(response)

    def think(self, mode: str) -> tuple[int, dict[str, Any]]:
        if mode not in _THINK_MODES:
            return 400, {"error": "invalid_mode", "message": f"Choose one of: {', '.join(_THINK_MODES)}."}
        with self.lock:
            resolved = self.assistant.set_thinking_mode(mode)
            status = self.assistant.thinking_status()
            status["resolved"] = resolved
            return 200, status

    def autonomous_goal(self, text: Any, autonomy_mode: Any = "LOW_RISK_AUTONOMY", max_cycles: Any = 3) -> tuple[int, dict[str, Any]]:
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT_CHARS:
            return 400, {"error": "invalid_goal", "message": "Provide a non-empty goal within the request limit."}
        allowed = {"SUGGEST_ONLY", "APPROVED_PLAN", "LOW_RISK_AUTONOMY", "OFFLINE_AUTONOMY"}
        if autonomy_mode not in allowed or type(max_cycles) is not int or not 1 <= max_cycles <= 5:
            return 400, {"error": "invalid_goal_policy", "message": "Unsupported autonomy mode or cycle budget."}
        with self.lock:
            if self.pending is not None:
                return 409, {"error": "approval_pending", "message": "Resolve the pending approval first."}
            result = self.assistant.run_autonomous_goal(text.strip(), autonomy_mode=autonomy_mode, max_cycles=max_cycles)
            if result.status == "AWAITING_APPROVAL":
                gate = result.pending_gate
                gate_task_id = result.final_task_id or str(gate.get("task_id", ""))
                if gate.get("kind") == "action_confirmation":
                    action = ActionRequest(str(gate.get("tool", "")), dict(gate.get("arguments") or {}))
                    pending = AssistantResponse(
                        result.summary, False,
                        "pin_required" if gate.get("needs_pin") else "confirmation_required",
                        action=action,
                        data={"goal_run": result.to_dict(), "autonomous_goal": True,
                        "goal_text": text.strip(), "autonomy_mode": autonomy_mode},
                    )
                    return 200, self._capture(pending)
                if gate_task_id:
                    try:
                        plan = self.assistant.orchestrator.agent_runtime._restore_plan(
                            gate_task_id, allow_confirm=True
                        )
                        pending = AssistantResponse(
                            result.summary, False, "plan_confirmation_required",
                            data={
                                "task_id": gate_task_id,
                                "autonomous_goal": True,
                                "goal_text": text.strip(),
                                "autonomy_mode": autonomy_mode,
                                "goal_run": result.to_dict(),
                            },
                            plan_actions=list(plan.steps),
                        )
                        return 200, self._capture(pending)
                    except Exception:
                        pass
            return 200, {
                "text": result.summary, "success": result.accepted, "status": result.status,
                "needs_confirmation": False, "needs_plan_confirmation": False,
                "needs_pin": False, "action": None, "plan_actions": [],
                "task_id": result.final_task_id or None, "goal_run": result.to_dict(),
            }

    def start_background_goal(
        self, text: Any, autonomy_mode: Any = "LOW_RISK_AUTONOMY", max_cycles: Any = 3,
    ) -> tuple[int, dict[str, Any]]:
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT_CHARS:
            return 400, {"error": "invalid_goal", "message": "Provide a non-empty goal within the request limit."}
        allowed = {"SUGGEST_ONLY", "APPROVED_PLAN", "LOW_RISK_AUTONOMY", "OFFLINE_AUTONOMY"}
        if autonomy_mode not in allowed or type(max_cycles) is not int or not 1 <= max_cycles <= 5:
            return 400, {"error": "invalid_goal_policy", "message": "Unsupported autonomy mode or cycle budget."}
        with self.lock:
            if self.pending is not None:
                return 409, {"error": "approval_pending", "message": "Resolve the pending approval first."}
            try:
                run = self.assistant.start_autonomous_goal(
                    text.strip(), autonomy_mode=autonomy_mode, max_cycles=max_cycles
                )
            except ValueError as exc:
                return 400, {"error": "invalid_goal", "message": str(exc)[:300]}
            return 202, {"goal_run": run, "status_url": f"/api/goal-runs/{run['run_id']}"}

    def goal_run(self, run_id: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 80:
            return 400, {"error": "invalid_run_id", "message": "A valid run ID is required."}
        result = self.assistant.orchestrator.autonomous_goal_status(run_id)
        return (200, {"goal_run": result}) if result else (404, {"error": "run_not_found", "message": "Goal run was not found."})

    def approve_goal_run(self, run_id: Any, approved: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 80 or not isinstance(approved, bool):
            return 400, {"error": "invalid_approval", "message": "Provide a run_id and boolean approved value."}
        try:
            return 200, self.assistant.orchestrator.resume_autonomous_goal(run_id, approved=approved)
        except ValueError as exc:
            return 409, {"error": "approval_refused", "message": str(exc)[:300]}

    def cancel_goal_run(self, run_id: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 80:
            return 400, {"error": "invalid_run_id", "message": "A valid run ID is required."}
        try:
            return 200, self.assistant.orchestrator.cancel_autonomous_goal(run_id)
        except ValueError as exc:
            return 409, {"error": "cancel_refused", "message": str(exc)[:300]}

    def specialist_goal(self, agent_id: Any, objective: Any, max_iterations: Any = 3) -> tuple[int, dict[str, Any]]:
        if not isinstance(agent_id, str) or not isinstance(objective, str) or not objective.strip():
            return 400, {"error": "invalid_specialist", "message": "agent_id and objective are required."}
        if type(max_iterations) is not int or not 1 <= max_iterations <= 6:
            return 400, {"error": "invalid_iteration_budget", "message": "max_iterations must be 1..6."}
        with self.lock:
            if self.pending is not None:
                return 409, {"error": "approval_pending", "message": "Resolve the pending approval first."}
            try:
                result = self.assistant.run_specialist_goal(
                    agent_id=agent_id, objective=objective.strip(), max_iterations=max_iterations
                )
            except (KeyError, ValueError) as exc:
                return 400, {"error": "invalid_specialist", "message": str(exc)[:300]}
            return 200, result

    def signed_checkpoint(self) -> tuple[int, dict[str, Any]]:
        with self.lock:
            try:
                checkpoint = self.assistant.orchestrator.create_signed_audit_checkpoint()
                return 200, {"checkpoint": checkpoint, "verification": self.assistant.orchestrator.verify_signed_audit_checkpoint(checkpoint)}
            except (RuntimeError, ValueError) as exc:
                return 409, {"error": "checkpoint_failed", "message": str(exc)[:300]}


class _Handler(BaseHTTPRequestHandler):
    server_version = "HINATA"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------- plumbing
    @property
    def app(self) -> WebApp:
        return self.server.web  # type: ignore[attr-defined,no-any-return]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Never log request lines or bodies: they can contain owner text or PINs.
        pass

    def _send(self, code: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_json(self, code: int, payload: dict[str, Any] | list[Any]) -> None:
        self._send(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _host_allowed(self) -> bool:
        app = self.app
        raw = (self.headers.get("Host") or "").strip().lower()
        if raw.startswith("["):
            host = raw[1 : raw.find("]")] if "]" in raw else ""
        elif ":" in raw:
            host = raw.rsplit(":", 1)[0]
        else:
            host = raw
        return host in app.allowed_hosts

    def _token_ok(self) -> bool:
        supplied = self.headers.get("X-HINATA-Token") or ""
        return hmac.compare_digest(supplied, self.app.token)

    def _read_json(self) -> dict[str, Any] | None:
        """Parse a bounded JSON object body; send the error response itself."""
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self.close_connection = True
            self._send_json(415, {"error": "json_required", "message": "POST bodies must be application/json."})
            return None
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            self._send_json(411, {"error": "length_required", "message": "A Content-Length header is required."})
            return None
        if length > _MAX_BODY_BYTES:
            self.close_connection = True
            self._send_json(413, {"error": "body_too_large", "message": "Request body is too large."})
            return None
        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, OSError):
            self._send_json(400, {"error": "invalid_json", "message": "The request body is not valid JSON."})
            return None
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "invalid_json", "message": "The request body must be a JSON object."})
            return None
        return payload

    # -------------------------------------------------------------- routing
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_allowed():
            self._send_json(403, {"error": "host_not_allowed", "message": "Unrecognised Host header."})
            return
        path = self.path.split("?", 1)[0].lstrip("/")
        if path in {"", "index.html"}:
            self._send(200, self.app.page, "text/html; charset=utf-8", {
                "Cache-Control": "no-store",
                "Content-Security-Policy": _PAGE_CSP,
            })
            return
        if path in self.app.static:
            body, content_type = self.app.static[path]
            self._send(200, body, content_type, {"Cache-Control": "no-cache"})
            return
        if path.startswith("api/"):
            if not self._token_ok():
                self._send_json(403, {"error": "bad_token", "message": "Missing or invalid session token. Reload the page."})
                return
            if path == "api/state":
                self._send_json(200, self.app.state())
                return
            if path == "api/history":
                self._send_json(200, self.app.history())
                return
            if path == "api/runtime":
                self._send_json(200, self.app.assistant.runtime_observability_snapshot())
                return
            if path == "api/goal-runs":
                self._send_json(200, {"goal_runs": self.app.assistant.orchestrator.agent_runtime.list_goal_runs()})
                return
            if path.startswith("api/goal-runs/"):
                run_id = path.removeprefix("api/goal-runs/")
                code, result = self.app.goal_run(run_id)
                self._send_json(code, result)
                return
        self._send_json(404, {"error": "not_found", "message": "Unknown path."})

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_allowed():
            self.close_connection = True
            self._send_json(403, {"error": "host_not_allowed", "message": "Unrecognised Host header."})
            return
        path = self.path.split("?", 1)[0].lstrip("/")
        if not path.startswith("api/"):
            self.close_connection = True
            self._send_json(404, {"error": "not_found", "message": "Unknown path."})
            return
        if not self._token_ok():
            self.close_connection = True
            self._send_json(403, {"error": "bad_token", "message": "Missing or invalid session token. Reload the page."})
            return
        payload = self._read_json()
        if payload is None:
            return
        if path == "api/ask":
            code, result = self.app.ask(payload.get("text", ""))
        elif path == "api/approve":
            approved = payload.get("approved")
            if not isinstance(approved, bool):
                self._send_json(400, {"error": "invalid_decision", "message": "'approved' must be true or false."})
                return
            pin = payload.get("pin")
            code, result = self.app.approve(approved, pin if isinstance(pin, str) else None)
        elif path == "api/think":
            code, result = self.app.think(str(payload.get("mode", "")))
        elif path == "api/goal":
            code, result = self.app.autonomous_goal(
                payload.get("text"), payload.get("autonomy_mode", "LOW_RISK_AUTONOMY"),
                payload.get("max_cycles", 3),
            )
        elif path == "api/goal/start":
            code, result = self.app.start_background_goal(
                payload.get("text"), payload.get("autonomy_mode", "LOW_RISK_AUTONOMY"),
                payload.get("max_cycles", 3),
            )
        elif path == "api/goal/cancel":
            code, result = self.app.cancel_goal_run(payload.get("run_id"))
        elif path == "api/goal/approve":
            code, result = self.app.approve_goal_run(payload.get("run_id"), payload.get("approved"))
        elif path == "api/specialist":
            code, result = self.app.specialist_goal(
                payload.get("agent_id"), payload.get("objective"), payload.get("max_iterations", 3)
            )
        elif path == "api/audit-checkpoint":
            code, result = self.app.signed_checkpoint()
        else:
            code, result = 404, {"error": "not_found", "message": "Unknown path."}
        self._send_json(code, result)


class _LoopbackHTTPServer(ThreadingHTTPServer):
    """Threaded loopback server with bounded workers and socket deadlines."""

    max_workers = 16
    request_timeout_seconds = 10.0
    request_queue_size = 16
    daemon_threads = True
    block_on_close = False

    def __init__(self, server_address: tuple[Any, ...], request_handler: type[BaseHTTPRequestHandler]) -> None:
        self.address_family = socket.AF_INET6 if ":" in str(server_address[0]) else socket.AF_INET
        if self.address_family == socket.AF_INET6 and len(server_address) == 2:
            server_address = (*server_address, 0, 0)
        self._worker_slots = threading.BoundedSemaphore(self.max_workers)
        super().__init__(server_address, request_handler)

    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any
    ) -> None:
        if not self._worker_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._worker_slots.release()
            raise

    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any
    ) -> None:
        client_socket = request[1] if isinstance(request, tuple) else request
        try:
            client_socket.settimeout(self.request_timeout_seconds)
            super().process_request_thread(request, client_address)
        finally:
            self._worker_slots.release()


def build_server(
    assistant: HinataAssistant,
    host: str = "127.0.0.1",
    port: int = 8765,
    allow_hosts: tuple[str, ...] | list[str] = (),
) -> ThreadingHTTPServer:
    """Create (but do not start) a loopback-only server; port 0 picks a free port."""
    bind_host = _normalize_loopback_bind(host)
    web_app = WebApp(assistant, allow_hosts)
    address: tuple[Any, ...] = (bind_host, port, 0, 0) if ":" in bind_host else (bind_host, port)
    server = _LoopbackHTTPServer(address, _Handler)
    server.web = web_app  # type: ignore[attr-defined]
    return server


def run_web(
    assistant: HinataAssistant,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    allow_hosts: tuple[str, ...] | list[str] = (),
    open_browser: bool = False,
) -> int:
    """Serve the browser UI until Ctrl+C. The caller owns the assistant."""
    if not isinstance(port, int) or not 1 <= port <= 65535:
        print("HINATA web: port must be an integer between 1 and 65535.", file=sys.stderr)
        return 2
    try:
        server = build_server(assistant, host, port, allow_hosts)
    except ValueError as exc:
        print(f"HINATA web: unsafe or invalid bind/Host policy: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"HINATA web: cannot bind {host}:{port}: {exc}", file=sys.stderr)
        print("Another process may already use this port; try --port with a different number.", file=sys.stderr)
        return 1
    display_host = str(server.server_address[0])
    if ":" in display_host:
        display_host = f"[{display_host}]"
    url = f"http://{display_host}:{server.server_port}/"
    print(f"HINATA web UI: {url}")
    if allow_hosts:
        print("WARNING: Host allow-listing is not authentication. Use only specific trusted names behind an authenticated reverse proxy for remote access.")
    print("Approvals and PIN gates are unchanged. Press Ctrl+C to stop.")
    if open_browser:
        try:
            webbrowser.open(url, new=2)
        except (OSError, webbrowser.Error):
            print("Could not open a browser automatically; open the URL above manually.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nHINATA web stopped.")
    finally:
        server.server_close()
    return 0
