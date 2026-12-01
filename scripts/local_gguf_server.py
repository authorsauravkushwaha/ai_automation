"""Minimal loopback-only OpenAI-compatible server for a pre-placed GGUF model.

Purpose: let the opt-in acceptance harness (scripts/evaluate_ultron_local.py)
and HINATA's openai_compatible provider run a REAL local model on machines
without Ollama, using only the model file already on disk. No downloads, no
auth (loopback bind only), no persistence beyond the in-memory model.

Requires: pip install llama-cpp-python

Usage:
    python scripts/local_gguf_server.py --model /path/to/model.gguf \
        [--port 11435] [--name model-name] [--ctx 2048] [--threads 2]

Endpoints:
    POST /chat/completions   (OpenAI chat-completions shape, non-streaming)
    GET  /models             (model list for endpoint discovery)

Honest limitations: response_format=json_object is accepted but not enforced
by the engine; quality is whatever the quantized model is. This is an
inference server, not a model host — the GGUF must already exist locally.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Server:
    def __init__(self, model_path: str, name: str, ctx: int, threads: int) -> None:
        from llama_cpp import Llama

        self.name = name
        self._lock = threading.Lock()
        started = time.monotonic()
        self.llm = Llama(model_path, n_ctx=ctx, n_threads=threads, verbose=0)
        self.load_seconds = round(time.monotonic() - started, 1)


class Handler(BaseHTTPRequestHandler):
    server_version = "hinata-local-gguf/1"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if self.path.rstrip("/") == "/models":
            self._send(200, {"object": "list", "data": [
                {"id": self.server.model_name, "object": "model", "owned_by": "local"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        if self.path.rstrip("/") != "/chat/completions":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                raise ValueError("invalid content length")
            request = json.loads(self.rfile.read(length).decode("utf-8"))
            messages = request["messages"]
            if not isinstance(messages, list) or not 1 <= len(messages) <= 64:
                raise ValueError("messages must be a nonempty list")
            for item in messages:
                if not isinstance(item, dict) or not isinstance(item.get("role"), str) \
                        or not isinstance(item.get("content"), str) or len(item["content"]) > 300_000:
                    raise ValueError("invalid message entry")
            temperature = request.get("temperature", 0.0)
            if not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
                raise ValueError("temperature out of range")
            max_tokens = request.get("max_tokens", 256)
            if not isinstance(max_tokens, int) or not 1 <= max_tokens <= 4096:
                raise ValueError("max_tokens out of range")
            if request.get("stream"):
                raise ValueError("streaming is not supported by this server")
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self._send(400, {"error": str(exc)})
            return
        try:
            with self.server.model_lock:
                result = self.server.model.llm.create_chat_completion(
                    messages=messages,
                    temperature=float(temperature),
                    max_tokens=int(max_tokens),
                    stop=None,
                )
            choice = result["choices"][0]
            usage = result.get("usage", {})
            self._send(200, {
                "id": "chatcmpl-local", "object": "chat.completion",
                "created": int(time.time()), "model": self.server.model_name,
                "choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": choice["message"]["content"]},
                             "finish_reason": choice.get("finish_reason", "stop")}],
                "usage": {"prompt_tokens": usage.get("prompt_tokens", 0),
                          "completion_tokens": usage.get("completion_tokens", 0),
                          "total_tokens": usage.get("total_tokens", 0)},
            })
        except Exception as exc:  # surface a neutral error; never leak stack text
            self._send(500, {"error": f"inference failed: {type(exc).__name__}"})

    def log_message(self, *args) -> None:  # keep the run log clean
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Path to a pre-placed .gguf model")
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--name", default=None, help="Model name to advertise (default: file stem)")
    parser.add_argument("--ctx", type=int, default=2048)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()

    import os

    name = args.name or os.path.splitext(os.path.basename(args.model))[0]
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.model_lock = threading.Lock()
    server.model_name = name
    server.model = Server(args.model, name, args.ctx, args.threads)
    print(f"Loaded {name} in {server.model.load_seconds}s; listening on 127.0.0.1:{args.port} (loopback only)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
