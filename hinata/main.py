"""HINATA terminal entry point and low-memory interactive shell."""

from __future__ import annotations

import argparse
import getpass
import importlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hinata import __version__
from hinata.automation.system_info import SystemInfo
from hinata.config import ConfigError, OllamaConfig, load_config
from hinata.core.assistant import HinataAssistant
from hinata.core.ollama_service import OllamaService
from hinata.core.types import AssistantResponse
from hinata.speech.replies import speaking_enabled, spoken_reply

EXAMPLES = """Structured commands (work without an LLM):
  open notepad                         close notepad
  open folder Downloads                open file Documents\\notes.txt
  create folder Projects               read text file Documents\\notes.txt
  find files for report in Downloads   type "Text for the active app"
  volume up / volume down / mute       set volume to 35
  system info                          remember that my editor is VS Code
  list preferences                     search memory for editor
  inspect code Documents\\script.py
  index document Documents\\notes.txt  search knowledge for project
  sync knowledge folder Documents      list knowledge
  semantic index document Documents\\notes.txt
  semantic search for project          ask knowledge what is the project?
  remove document from index Documents\\notes.txt
  clear conversations                  clear memory
Anything else is sent to the configured loopback Ollama model, if enabled."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hinata", description="Private, offline-first Windows 11 personal assistant"
    )
    parser.add_argument("--config", help="Path to config.toml")
    ultron = parser.add_mutually_exclusive_group()
    ultron.add_argument("--ultron", dest="ultron", action="store_true", default=None,
                        help="Enable Ultron (default unless disabled in config); approval gates unchanged")
    ultron.add_argument("--no-ultron", dest="ultron", action="store_false",
                        help="Start without Ultron, using configured thinking/autonomy settings")
    parser.add_argument("--no-llm", action="store_true", help="Use deterministic tools only")
    speech = parser.add_mutually_exclusive_group()
    speech.add_argument("--speak", action="store_true", help="Require offline speech output (fail if unavailable)")
    speech.add_argument("--no-speak", action="store_true", help="Mute replies for this session")
    parser.add_argument("--version", action="version", version=f"HINATA {__version__}")
    commands = parser.add_subparsers(dest="command")

    ask = commands.add_parser("ask", help="Process one typed request")
    ask.add_argument("request", nargs="+", help="Natural-language or structured request")

    goal = commands.add_parser("goal", help="Plan and carry out a bounded agent goal under existing approval controls")
    goal.add_argument("request", nargs="+", help="Goal for the local agent")

    listen = commands.add_parser("listen", help="Record and process one voice request")
    listen.add_argument("--duration", type=float, default=5.0, help="Seconds to record (0.5..30)")

    enroll = commands.add_parser("enroll", help="Enroll the owner using in-memory voice samples")
    enroll.add_argument("--samples", type=int, default=3, choices=range(3, 9), metavar="3..8")
    enroll.add_argument("--duration", type=float, default=4.0, help="Seconds per sample (2..15)")

    commands.add_parser("delete-voice-profile", help="Delete local owner voice embeddings")
    commands.add_parser("setup-pin", help="Set or change the PIN for sensitive actions")
    owner = commands.add_parser("setup-owner", help="Set the name(s) HINATA uses to address you")
    owner.add_argument("--name", default="", help="One name or multiple names separated by commas or 'and'")
    commands.add_parser("devices", help="List available input microphones")
    commands.add_parser("setup-speech", help="Prepare the configured offline STT model")
    voice_output = commands.add_parser("voice-output", help="Inspect, test, enable, or mute spoken replies")
    voice_output.add_argument("operation", choices=["status", "test", "enable", "disable"])
    commands.add_parser("gui", help="Start the PySide6 desktop interface")
    web = commands.add_parser("web", help="Serve the local browser interface (loopback by default)")
    web.add_argument("--host", default="127.0.0.1",
                     help="Bind address; anything other than loopback is an explicit exposure")
    web.add_argument("--port", type=int, default=8765, help="TCP port (default 8765)")
    web.add_argument("--allow-host", action="append", default=[], metavar="HOST",
                     help="Extra allowed Host header, repeatable; '*' disables the check (DNS-rebinding guard)")
    web.add_argument("--open", action="store_true", help="Open the UI in your default browser")
    wake = commands.add_parser("wake", help="Explicitly listen for a custom Hey HINATA wake model")
    wake.add_argument("--duration", type=float, default=5.0, help="Seconds to record after detection")

    status = commands.add_parser("status", help="Show local model and feature status as JSON")
    status.add_argument("--no-model-check", action="store_true")
    commands.add_parser("doctor", help="Diagnose resources, local runtime, and optional dependencies")

    model = commands.add_parser("model", help="Inspect, profile, or download configured Ollama models")
    model.add_argument("operation", choices=["status", "pull", "hardware", "benchmark", "fleet", "apply-fleet"])
    model.add_argument("--fleet", action="store_true", help="Pull all models in the detected Lenovo LOQ i5 fleet (large setup download)")
    model.add_argument("--pack", choices=["lenovo_loq_i5_rtx_8gb", "lenovo_loq_i5_rtx_4gb", "lenovo_loq_i5_cpu_fast"], help="Explicitly select a fleet pack when applying configuration")
    image = commands.add_parser("image", help="Inspect or explicitly download the optional local SD-Turbo image model")
    image.add_argument("operation", choices=["status", "setup"])

    commands.add_parser("agents", help="Show registered specialist agents, manifests, and recent activity")
    think = commands.add_parser(
        "think", help="Inspect or change how hard HINATA reasons before answering"
    )
    think.add_argument(
        "mode",
        nargs="?",
        choices=["status", "off", "quick", "balanced", "deep", "ultra"],
        default="status",
        help="Set the thinking profile for this session, or show status",
    )
    think.add_argument(
        "--remember",
        action="store_true",
        help="Also persist the mode to config.toml (owner action, not a model action)",
    )
    tasks = commands.add_parser("tasks", help="Inspect, reconcile, or safely resume saved plan checkpoints")
    tasks.add_argument("id", nargs="?", help="Task ID; omit to list recent tasks")
    task_action = tasks.add_mutually_exclusive_group()
    task_action.add_argument("--cancel", action="store_true", help="Cancel an unapproved plan by ID")
    task_action.add_argument("--verify", action="store_true", help="Review an executed task and record observed evidence")
    task_action.add_argument("--reject", action="store_true", help="Record that an executed task did not meet its objective")
    task_action.add_argument("--pause", action="store_true", help="Pause a task at a safe non-RUNNING boundary")
    task_action.add_argument("--resume-paused", action="store_true", help="Continue an approved PAUSED plan from verified checkpoints")
    task_action.add_argument("--reconcile", action="store_true", help="Run read-only crash reconciliation without replaying actions")
    task_action.add_argument("--timeline", action="store_true", help="Inspect durable trace timeline for a task")

    workspaces = commands.add_parser("workspaces", help="Manage approved coding workspaces and inspect patches")
    ws_op = workspaces.add_mutually_exclusive_group()
    ws_op.add_argument("--register", metavar="PATH", help="Approve and register a local coding workspace directory")
    ws_op.add_argument("--patches", action="store_true", help="List proposed, applied, and reverted coding patches")
    ws_op.add_argument("--symbols", action="store_true", help="Build Python AST symbol & call-reference map")
    ws_op.add_argument("--probe-sandbox", action="store_true", help="Verify sandbox network-disabled isolation")
    workspaces.add_argument("--workspace", default="", help="Workspace ID or name filter")
    workspaces.add_argument("--query", default="", help="Optional symbol search filter")

    assets = commands.add_parser("assets", help="Inspect, verify, export, or import air-gapped offline bundles")
    asset_op = assets.add_mutually_exclusive_group()
    asset_op.add_argument("--verify", action="store_true", help="Verify SHA-256 digests of registered local assets")
    asset_op.add_argument("--export-bundle", metavar="TAR_GZ", help="Export registered local assets to an offline bundle")
    asset_op.add_argument("--import-bundle", metavar="TAR_GZ", help="Import and SHA-256 verify an offline bundle")

    audit = commands.add_parser("audit", help="Inspect, cryptographically verify, or export audit traces")
    audit_op = audit.add_mutually_exclusive_group()
    audit_op.add_argument("--export", metavar="PATH", help="Write redacted audit JSON to file")
    audit_op.add_argument("--verify-chain", action="store_true", help="Verify SHA-256 tamper-evident hash chain")

    playbooks = commands.add_parser("playbooks", help="Manage reusable procedural workflow playbooks")
    pb_op = playbooks.add_mutually_exclusive_group()
    pb_op.add_argument("--promote", metavar="TASK_ID", help="Promote a verified COMPLETED task into a playbook")
    pb_op.add_argument("--instantiate", metavar="NAME_OR_ID", help="Stage an AWAITING_APPROVAL task from a playbook")
    pb_op.add_argument("--delete", metavar="NAME_OR_ID", help="Delete a saved playbook")
    playbooks.add_argument("--name", default="", help="Playbook name when using --promote")
    playbooks.add_argument("--description", default="", help="Optional playbook description")
    playbooks.add_argument("--param", action="append", default=[], metavar="KEY=VALUE", help="Parameter binding")

    commands.add_parser("briefing", help="J.A.R.V.I.S. tactical situational awareness briefing")

    override = commands.add_parser(
        "override",
        help="Owner tactical protocols: Red Alert Lockdown & PIN-unlocked Commander Lease",
    )
    ov_op = override.add_mutually_exclusive_group()
    ov_op.add_argument("--status", action="store_true", help="Show current tactical posture")
    ov_op.add_argument("--lockdown", action="store_true", help="Immediately freeze all non-status tools")
    ov_op.add_argument("--unlock", action="store_true", help="Lift Red Alert Lockdown (requires PIN)")
    ov_op.add_argument("--commander", type=int, metavar="MINUTES", help="Activate timed Commander Lease (1..30 min, requires PIN)")
    ov_op.add_argument("--stand-down", action="store_true", help="Revoke active Commander Lease immediately")
    override.add_argument("--reason", default="Owner engaged Red Alert Lockdown", help="Lockdown reason note")

    schedule = commands.add_parser("schedule", help="Manage bounded scheduled jobs; automation is opt-in")
    sc_op = schedule.add_mutually_exclusive_group()
    sc_op.add_argument("--add", metavar="NAME", help="Schedule a bounded job; suggest-only unless --autonomy is supplied")
    sc_op.add_argument("--tick", action="store_true", help="Execute one bounded scheduler tick now")
    sc_op.add_argument("--watch", action="store_true", help="Run due jobs continuously in this foreground process; Ctrl+C to stop")
    sc_op.add_argument("--disable", metavar="JOB_ID", help="Disable a scheduled job")
    schedule.add_argument("--autonomy", choices=["SUGGEST_ONLY", "LOW_RISK_AUTONOMY", "OFFLINE_AUTONOMY"], default="SUGGEST_ONLY", help="Saved policy for --add; never grants confirmation or PIN")
    schedule.add_argument("--requires-online", action="store_true", help="Park this job while online mode is disabled")
    schedule.add_argument("--poll-seconds", type=int, choices=range(1, 301), default=5, metavar="1..300", help="Polling interval for --watch")
    schedule.add_argument("--id", help="Inspect one schedule and its attempt history")
    schedule.add_argument("--offset", type=int, default=0, help="Pagination offset for schedules/history")
    schedule.add_argument("--request", default="executive briefing", help="Command/request for --add")
    schedule.add_argument("--interval", type=int, default=300, help="Interval in seconds for --add")
    schedule.add_argument("--max-runs", type=int, default=10, help="Bounded run cap for --add")

    memory = commands.add_parser("memory", help="Inspect, export, or delete local memory")
    operation = memory.add_mutually_exclusive_group(required=True)
    operation.add_argument("--recent", type=int, metavar="N")
    operation.add_argument("--search", metavar="QUERY")
    operation.add_argument("--export", metavar="PATH")
    operation.add_argument("--clear", choices=["conversations", "commands", "preferences", "all"])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    assistant: HinataAssistant | None = None
    try:
        config = load_config(args.config)
        if args.command == "model" and args.operation == "pull":
            if args.fleet:
                from hinata.core.jarvis_models import select_optimal_fleet_pack
                from hinata.core.providers import HardwareCapabilityService
                pack = select_optimal_fleet_pack(HardwareCapabilityService().detect())
                for name in pack.all_ollama_models():
                    if pull_model(name, config.ollama) != 0:
                        return 1
                return 0
            return pull_model(config.ollama.model, config.ollama)
        if args.command == "model" and args.operation == "apply-fleet":
            # Config is written only by an explicit CLI action after setup pulls succeed.
            from hinata.core.fleet_setup import apply_fleet_pack
            from hinata.core.jarvis_models import FLEET_CATALOG
            if not args.pack:
                print("--pack is required to apply a fleet", file=sys.stderr)
                return 2
            config_path = Path(args.config or os.environ.get("HINATA_CONFIG", os.environ.get("FRIDAY_CONFIG", str(Path(__file__).resolve().parent.parent / "config.toml"))))
            backup = apply_fleet_pack(config_path, FLEET_CATALOG[args.pack])
            print(f"Applied {args.pack} to {config_path}; backup: {backup}")
            return 0
        if args.command == "image":
            from hinata.core.local_image import (
                download_image_model,
                is_model_ready,
                model_directory,
            )
            folder = model_directory(config.data_dir)
            if args.operation == "setup":
                print("Downloading optional SD-Turbo weights into the local model cache. Internet is needed only now.")
                print(f"Image model ready: {download_image_model(config.data_dir)}")
            else:
                print(json.dumps({"model": "stabilityai/sd-turbo", "ready": is_model_ready(folder), "path": str(folder)}, indent=2))
            return 0
        assistant = HinataAssistant(
            config, llm_enabled=False if args.no_llm else None, ultron_enabled=args.ultron,
        )
        if args.command == "setup-owner":
            name = args.name.strip()
            if not name:
                if not sys.stdin.isatty():
                    print("No name supplied and stdin is not interactive. Use: hinata setup-owner --name \"Name\"")
                    return 2
                name = input("Your name (or names separated by commas): ").strip()
            if not name:
                print("No name was entered; nothing changed.")
                return 2
            saved = assistant.personality.set_owner_name(name)
            print(f"Hinata will address you as {saved}.")
            return 0
        speak = args.speak or (speaking_enabled(config.interface, assistant.database) and not args.no_speak)
        if args.command == "voice-output":
            if args.operation in {"enable", "disable"}:
                enabled = args.operation == "enable"
                assistant.database.set_setting("ui.speak_responses", str(enabled).lower())
                print(f"Spoken replies {'enabled' if enabled else 'muted'} for the desktop and terminal.")
                return 0
            from hinata.speech.text_to_speech import output_readiness

            ready = output_readiness(config.speech)
            ready["replies_enabled"] = speaking_enabled(config.interface, assistant.database)
            if args.operation == "status":
                print(json.dumps(ready, indent=2))
                return 0
            if not ready["backend_ready"]:
                print(f"Voice output unavailable: {ready['guidance']}", file=sys.stderr)
                return 2
            assistant.tts.speak(assistant.personality.voice_test_phrase())
            assistant.tts.wait(timeout=20.0)
            if assistant.tts.speaking:
                assistant.tts.stop()
                print("Voice output timed out; check the playback device.", file=sys.stderr)
                return 2
            if assistant.tts.last_error:
                print(f"Voice output failed: {assistant.tts.last_error}", file=sys.stderr)
                return 2
            print("Voice test completed. If you did not hear it, check your speaker and Windows audio device.")
            return 0
        if args.command == "ask":
            return emit_with_approvals(
                assistant, assistant.process_text(" ".join(args.request)), speak=speak, wait_for_speech=True, speech_required=args.speak
            )
        if args.command == "goal":
            return emit_with_approvals(
                assistant, assistant.process_text("agent: " + " ".join(args.request)), speak=speak, wait_for_speech=True, speech_required=args.speak
            )
        if args.command == "listen":
            voice, response = assistant.process_voice(args.duration)
            print(f"You (voice/{voice.speaker_status}): {voice.text}")
            return emit_with_approvals(assistant, response, voice=voice, speak=speak, wait_for_speech=True, speech_required=args.speak)
        if args.command == "gui":
            try:
                from hinata.interface.main_window import run_gui
            except (ImportError, OSError) as exc:
                print(desktop_import_error(exc), file=sys.stderr)
                return 2
            return run_gui(assistant)
        if args.command == "web":
            from hinata.web.server import run_web

            return run_web(
                assistant,
                host=args.host,
                port=args.port,
                allow_hosts=args.allow_host,
                open_browser=args.open,
            )
        if args.command == "wake":
            return wake_loop(assistant, args.duration, speak=speak, speech_required=args.speak)
        if args.command == "status":
            print(json.dumps(assistant.status(check_model=not args.no_model_check), indent=2))
            return 0
        if args.command == "doctor":
            return doctor(assistant)
        if args.command == "devices":
            devices = assistant.microphone.list_devices()
            print(json.dumps(devices, indent=2) if devices else "No input microphones found.")
            return 0
        if args.command == "setup-speech":
            print("Preparing offline speech recognition. The first model download may use internet.")
            print(assistant.stt.prepare())
            return 0
        if args.command == "setup-pin":
            return setup_pin(assistant)
        if args.command == "enroll":
            return enroll(assistant, args.samples, args.duration)
        if args.command == "delete-voice-profile":
            return delete_voice_profile(assistant)
        if args.command == "model":
            if args.operation == "fleet":
                from hinata.core.jarvis_models import (
                    render_fleet_toml_snippet,
                    select_optimal_fleet_pack,
                )
                pack = select_optimal_fleet_pack(assistant.hardware.detect())
                print(json.dumps(pack.to_dict(), indent=2))
                print("\n# Paste these [ollama] values into config.toml (replace existing [ollama] section):")
                print(render_fleet_toml_snippet(pack))
                return 0
            if args.operation == "hardware":
                print(json.dumps(assistant.hardware.detect(), indent=2))
                return 0
            if args.operation == "benchmark":
                print(json.dumps(assistant.llm.benchmark(), indent=2))
                return 0
            # status: connect (starting the service if needed) so the report is real.
            report = assistant.llm.ensure_connected()
            print(json.dumps({**report, "tags": assistant.llm.status()}, indent=2))
            return 0
        if args.command == "agents":
            from hinata.agents.workers import WORKERS
            print(
                json.dumps(
                    {
                        "workers": {name: sorted(worker.allowed_tools) for name, worker in WORKERS.items()},
                        "specialist_manifests": assistant.agent_registry.list_manifests(),
                        "agent_health": assistant.agent_registry.health_snapshot(),
                        "planning": "proposal-only bounded replanner & DAG graph validator",
                        "review": "read-only postcondition checks and human attestation",
                        "recent_events": assistant.orchestrator.workers.recent(),
                    },
                    indent=2,
                )
            )
            return 0
        if args.command == "think":
            if args.mode == "status":
                print(json.dumps(assistant.thinking_status(), indent=2))
                return 0
            resolved = assistant.set_thinking_mode(args.mode)
            thinking_report: dict[str, Any] = {
                "mode": resolved,
                "active": assistant.orchestrator.thinking_active,
            }
            if args.remember:
                thinking_report["persisted"] = persist_thinking_mode(assistant.config, resolved)
            print(json.dumps(thinking_report, indent=2))
            return 0
        if args.command == "workspaces":
            if args.register:
                print(json.dumps(assistant.workspaces.register_workspace(args.register), indent=2))
                return 0
            if args.probe_sandbox:
                print(
                    json.dumps(
                        assistant.workspaces.sandbox.verify_network_blocked(assistant.config.data_dir),
                        indent=2,
                    )
                )
                return 0
            if args.patches:
                rows = assistant.database.fetch_all(
                    "SELECT patch_id, workspace_id, title, state, created_at FROM coding_patches ORDER BY created_at DESC LIMIT 50"
                )
                print(json.dumps(rows, indent=2))
                return 0
            if args.symbols:
                print(
                    json.dumps(
                        assistant.workspaces.ast_symbol_index(args.workspace, query=args.query),
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return 0
            print(json.dumps(assistant.workspaces.list_workspaces(), indent=2))
            return 0
        if args.command == "assets":
            if args.verify:
                report = assistant.assets.verify_all()
                print(json.dumps(report, indent=2))
                return 0 if report["all_valid"] else 1
            if args.export_bundle:
                print(json.dumps(assistant.assets.export_bundle(args.export_bundle), indent=2))
                return 0
            if args.import_bundle:
                print(json.dumps(assistant.assets.import_bundle(args.import_bundle), indent=2))
                return 0
            print(json.dumps(assistant.assets.readiness_inventory(), indent=2))
            return 0
        if args.command == "audit":
            if args.verify_chain:
                report = assistant.tracer.verify_integrity()
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 0 if report["intact"] else 1
            payload = assistant.tracer.export_audit()
            if args.export:
                out_p = Path(args.export).expanduser().resolve()
                out_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                print(f"Redacted audit report saved to: {out_p}")
                return 0
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        if args.command == "playbooks":
            kv_params: dict[str, str] = {}
            for pair in args.param:
                if "=" not in pair:
                    print(f"Invalid --param '{pair}'; expected KEY=VALUE.", file=sys.stderr)
                    return 1
                k, v = pair.split("=", 1)
                kv_params[k.strip()] = v
            if args.promote:
                if not args.name:
                    print("--name is required when promoting a task to a playbook.", file=sys.stderr)
                    return 1
                created = assistant.playbooks.promote_from_task(
                    args.promote,
                    name=args.name,
                    description=args.description,
                    parameter_bindings=kv_params or None,
                )
                print(json.dumps(created, indent=2, ensure_ascii=False))
                return 0
            if args.instantiate:
                task_id, plan = assistant.playbooks.instantiate(args.instantiate, params=kv_params)
                print(
                    json.dumps(
                        {
                            "task_id": task_id,
                            "state": "AWAITING_APPROVAL",
                            "plan_hash": plan.plan_hash(),
                            "preview": plan.preview(),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return 0
            if args.delete:
                ok = assistant.playbooks.delete_playbook(args.delete)
                print("Playbook deleted." if ok else "Playbook not found.")
                return 0 if ok else 1
            print(json.dumps(assistant.playbooks.list_playbooks(), indent=2, ensure_ascii=False))
            return 0
        if args.command == "briefing":
            return emit_with_approvals(
                assistant, assistant.process_text("executive briefing"), speak=speak,
                wait_for_speech=True, speech_required=args.speak,
            )
        if args.command == "override":
            if args.lockdown:
                print(json.dumps(assistant.engage_lockdown(args.reason), indent=2))
                return 0
            if args.stand_down:
                print(json.dumps(assistant.stand_down_commander_mode(), indent=2))
                return 0
            if args.unlock:
                pin = getpass.getpass("HINATA Owner PIN to lift Red Alert Lockdown: ")
                print(json.dumps(assistant.release_lockdown(pin), indent=2))
                return 0
            if args.commander is not None:
                pin = getpass.getpass("HINATA Owner PIN to activate Commander Mode: ")
                print(
                    json.dumps(
                        assistant.activate_commander_mode(pin, minutes=args.commander),
                        indent=2,
                    )
                )
                return 0
            print(json.dumps(assistant.override_controller.status(), indent=2))
            return 0
        if args.command == "schedule":
            if args.add:
                sched_id = assistant.scheduler.schedule(
                    title=args.add,
                    request_text=args.request,
                    interval_seconds=args.interval,
                    max_runs=args.max_runs,
                    requires_online=args.requires_online,
                    autonomy_mode=args.autonomy,
                )
                print(json.dumps({"schedule_id": sched_id, "title": args.add}, indent=2, ensure_ascii=False))
                return 0
            if args.disable:
                ok = assistant.scheduler.cancel(args.disable)
                print(f"Scheduled job {args.disable} disabled." if ok else "Schedule ID not found.")
                return 0 if ok else 1
            if args.tick or args.watch:
                if args.watch:
                    print("Scheduler active. Saved job permissions apply; Ctrl+C to stop.", flush=True)
                while True:
                    ran = assistant.scheduler.tick(
                        assistant.run_scheduled_task,
                        online_mode_enabled=(
                            assistant.config.security.online_mode_enabled
                            and not assistant.config.security.strict_offline
                        ),
                    )
                    due_reminders = [
                        {"title": r["title"], "message": r["message"]}
                        for r in assistant.fire_due_reminders()
                    ]
                    if ran or due_reminders or not args.watch:
                        print(json.dumps(
                            {"executed_jobs": ran, "due_reminders": due_reminders},
                            indent=2, ensure_ascii=False,
                        ), flush=True)
                    if not args.watch:
                        return 0
                    time.sleep(args.poll_seconds)
            if args.id:
                print(json.dumps({"schedule": assistant.scheduler.get(args.id), "attempts": assistant.scheduler.attempts(args.id, offset=args.offset)}, indent=2))
            else:
                print(json.dumps(assistant.scheduler.list_schedules(offset=args.offset), indent=2, ensure_ascii=False))
            return 0
        if args.command == "tasks":
            if args.pause:
                if not args.id or not assistant.tasks.pause_task(args.id):
                    print("Task could not be paused (missing, inactive, or step currently RUNNING).", file=sys.stderr)
                    return 1
                print(f"Task {args.id} paused at safe boundary.")
                return 0
            if args.resume_paused:
                if not args.id:
                    print("A task ID is required.", file=sys.stderr)
                    return 1
                resumed = assistant.resume_task(args.id)
                print(json.dumps({
                    "task_id": args.id,
                    "status": resumed.status,
                    "success": resumed.success,
                    "message": resumed.text,
                }, indent=2, ensure_ascii=False))
                return 0 if resumed.success or resumed.status == "verification_required" else 1
            if args.reconcile:
                if not args.id:
                    print("A task ID is required.", file=sys.stderr)
                    return 1
                print(json.dumps(assistant.reconcile_task(args.id), indent=2, ensure_ascii=False))
                return 0
            if args.timeline:
                if not args.id:
                    print("A task ID is required.", file=sys.stderr)
                    return 1
                print(json.dumps(assistant.tracer.task_timeline(args.id), indent=2, ensure_ascii=False))
                return 0
            if args.verify or args.reject:
                if not args.id:
                    print("A task ID is required.", file=sys.stderr)
                    return 1
                task, checks = assistant.review_task(args.id)
                print(json.dumps({"task": task, "current_checks": checks}, indent=2, ensure_ascii=False))
                try:
                    evidence = input("Describe the evidence you personally observed (10-1000 characters): ").strip()
                    answer = input("Record this review? Type yes to confirm [y/N]: ").strip().lower()
                except EOFError:
                    print("Review cancelled.")
                    return 1
                if answer not in {"y", "yes"}:
                    print("Review cancelled.")
                    return 1
                if not assistant.attest_task(args.id, evidence, satisfied=args.verify):
                    print("Task state changed; review not recorded.", file=sys.stderr)
                    return 1
                print("Human review recorded; task " + ("marked complete." if args.verify else "marked failed."))
                return 0
            if args.cancel:
                if not args.id or not assistant.tasks.cancel_pending(args.id):
                    print("Task is not awaiting approval; it was not changed.", file=sys.stderr)
                    return 1
                print("Unapproved task cancelled. No steps were run.")
                return 0
            result = assistant.tasks.get(args.id) if args.id else assistant.tasks.recent()
            if result is None:
                print("Task not found.", file=sys.stderr)
                return 1
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "memory":
            return memory_command(assistant, args)
        return interactive(assistant, speak=speak, speech_required=args.speak)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (ConfigError, RuntimeError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"HINATA: {exc}", file=sys.stderr)
        return 1
    finally:
        if assistant is not None:
            assistant.close()


def persist_thinking_mode(config: Any, mode: str) -> str:
    """Write ``thinking.mode`` into config.toml, preserving every other setting.

    This is an explicit owner action; a model can never rewrite configuration.
    Returns the path written.  A missing section is appended, and a malformed
    file is refused rather than clobbered.
    """
    import tomllib

    config_path = getattr(config, "source_path", None) or Path(
        os.environ.get(
            "HINATA_CONFIG",
            os.environ.get(
                "FRIDAY_CONFIG", str(Path(__file__).resolve().parent.parent / "config.toml")
            ),
        )
    )
    text = ""
    if config_path.exists():
        text = config_path.read_text(encoding="utf-8")
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Refusing to rewrite malformed {config_path}: {exc}") from exc
    if mode not in {"off", "quick", "balanced", "deep", "ultra"}:
        raise ConfigError("Unsupported thinking mode")
    original = text
    quoted = f'"{mode}"'
    section = re.search(r"(?ms)^[ \t]*\[thinking\][^\n]*\n.*?(?=^[ \t]*\[|\Z)", text)
    if section:
        block = section.group(0)
        if re.search(r"(?m)^[ \t]*mode\s*=", block):
            updated = re.sub(r"(?m)^[ \t]*mode\s*=[^\n]*", f"mode = {quoted}", block, count=1)
        else:
            updated = block.rstrip("\n") + f"\nmode = {quoted}\n"
        text = text[: section.start()] + updated + text[section.end():]
    else:
        text = text.rstrip("\n") + f"\n\n[thinking]\nmode = {quoted}\n"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        persisted = tomllib.loads(text)
        if persisted.get("thinking", {}).get("mode") != mode:
            raise ConfigError("Cannot safely update this TOML layout")
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError("Refusing to write invalid TOML") from exc
    fd, temporary = tempfile.mkstemp(prefix=".hinata-config-", dir=config_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if (config_path.read_text(encoding="utf-8") if config_path.exists() else "") != original:
            raise ConfigError("Configuration changed concurrently; retry")
        os.replace(temporary, config_path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    try:
        config.thinking.mode = mode
    except Exception:
        pass
    return str(config_path)


def desktop_import_error(exc: ImportError | OSError) -> str:
    """Distinguish a missing Python package from a missing native Qt dependency."""
    if isinstance(exc, ModuleNotFoundError) and exc.name and (
        exc.name == "PySide6" or exc.name.startswith("PySide6.")
    ):
        guidance = 'Install the GUI package: python -m pip install -e ".[gui]"'
    elif sys.platform.startswith("linux") and "libGL.so.1" in str(exc):
        guidance = (
            "Qt is installed but its system OpenGL library is missing. On Debian or Ubuntu, "
            "install it with: sudo apt-get install libgl1. Other Linux distributions may use "
            "a different package name."
        )
    else:
        guidance = (
            "The GUI package or one of its native dependencies could not be loaded. "
            "Check the details below and your operating system's Qt/runtime libraries. "
            'If PySide6 is not installed, run: python -m pip install -e ".[gui]"'
        )
    return f"Desktop unavailable. {guidance}\nDetails: {exc}"


def desktop_status() -> str:
    """Report import readiness, not just whether package metadata exists."""
    if importlib.util.find_spec("PySide6") is None:
        return "not installed"
    try:
        importlib.import_module("PySide6.QtWidgets")
    except (ImportError, OSError) as exc:
        return f"installed, but QtWidgets could not load: {exc}"
    return "installed (QtWidgets import succeeded; display not tested)"


def emit_with_approvals(
    assistant: HinataAssistant,
    response: AssistantResponse,
    *,
    voice: Any = None,
    speak: bool = False,
    wait_for_speech: bool = False,
    speech_required: bool = True,
) -> int:
    def say(text: str, *, block: bool = False) -> bool:
        if not speak or not text.strip():
            return True
        try:
            if block:
                assistant.tts.speak(text)
                assistant.tts.wait()
            else:
                def on_speech_state(state: str, error: str | None) -> None:
                    if state == "error" and error:
                        print(f"HINATA: Speech output unavailable: {error}", file=sys.stderr)

                assistant.tts.speak(text, on_speech_state)
            if block:
                if assistant.tts.last_error:
                    raise RuntimeError(assistant.tts.last_error)
        except (RuntimeError, OSError) as exc:
            print(f"HINATA: Speech output unavailable: {exc}", file=sys.stderr)
            return not speech_required
        return True

    source = "voice" if voice is not None else "text"
    while True:
        print(f"HINATA: {response.text}")
        thinking = response.data.get("thinking") if isinstance(response.data, dict) else None
        if isinstance(thinking, dict) and thinking.get("engaged"):
            print(f"  [thinking] {thinking.get('badge', 'engaged')}")
        if not say(spoken_reply(response), block=wait_for_speech or speech_required or response.needs_plan_confirmation
                   or response.needs_confirmation or response.needs_pin):
            return 1
        if response.needs_plan_confirmation:
            try:
                answer = input("Approve this entire plan? Type yes to confirm [y/N]: ").strip().lower()
            except EOFError:
                if response.data.get("task_id"):
                    assistant.tasks.cancel_pending(response.data["task_id"])
                print("\nHINATA: Plan cancelled; no steps were executed.")
                say("Plan cancelled; no steps were executed.", block=wait_for_speech)
                return 1
            if answer not in {"y", "yes"}:
                if response.data.get("task_id"):
                    assistant.tasks.cancel_pending(response.data["task_id"])
                print("HINATA: Plan cancelled; no steps were executed.")
                say("Plan cancelled; no steps were executed.", block=wait_for_speech)
                return 1
            response = assistant.execute_plan(
                response.plan_actions,
                task_id=response.data.get("task_id"),
                source=source,
                speaker_match=getattr(voice, "speaker_match", None),
                speaker_required=getattr(voice, "speaker_required", False),
            )
            continue
        if response.needs_confirmation and response.action is not None:
            print(f"Tool: {response.action.tool}\nArguments: "
                  f"{json.dumps(response.action.arguments, ensure_ascii=True, sort_keys=True)}")
            try:
                answer = input("Proceed? Type yes to confirm [y/N]: ").strip().lower()
            except EOFError:
                print("\nHINATA: Action cancelled; no confirmation input was available.")
                say("Action cancelled; no confirmation was given.", block=wait_for_speech)
                return 1
            if answer not in {"y", "yes"}:
                print("HINATA: Action cancelled; nothing was executed.")
                say("Action cancelled; nothing was executed.", block=wait_for_speech)
                return 1
            response = assistant.resume(
                response.action,
                source=source,
                speaker_match=getattr(voice, "speaker_match", None),
                speaker_required=getattr(voice, "speaker_required", False),
            )
            continue
        if response.needs_pin and response.action is not None:
            try:
                pin = getpass.getpass("HINATA PIN: ")
            except EOFError:
                print("\nHINATA: Action cancelled; no PIN input was available.")
                say("Action cancelled; no PIN was entered.", block=wait_for_speech)
                return 1
            response = assistant.resume(
                response.action,
                source=source,
                speaker_match=getattr(voice, "speaker_match", None),
                speaker_required=getattr(voice, "speaker_required", False),
                pin=pin,
            )
            pin = ""  # Do not retain the PIN in local variables longer than necessary.
            continue
        return 0 if response.success else 1


def connect_local_model(assistant: HinataAssistant) -> None:
    """Best-effort: start the loopback Ollama service before the first request."""
    if not assistant.orchestrator.llm_enabled:
        return
    report = assistant.llm.ensure_connected()
    state = report.get("state")
    if state == "ready":
        print(f"Local model ready: {report.get('model')}")
        if hasattr(assistant.llm, "warmup_async"):
            assistant.llm.warmup_async()
    elif state == "model_missing":
        print(
            f"Ollama is running but {assistant.config.ollama.model} is not downloaded. "
            "Run 'hinata model pull', or set ollama.auto_pull = true in config.toml."
        )
    elif state == "not_installed":
        print("Ollama is not installed; structured commands still work. See https://ollama.com/download/windows")
    elif state == "disabled":
        print("Local model is disabled in config.toml; structured commands still work.")
    else:
        print("Ollama is not responding; structured commands still work. Run 'hinata doctor'.")


def interactive(assistant: HinataAssistant, *, speak: bool = False, speech_required: bool = False) -> int:
    print(f"HINATA {__version__} — {assistant.personality.welcome_greeting()}")
    print("Type /help for commands, /quit to exit.")
    connect_local_model(assistant)
    if not assistant.authentication.is_configured:
        print("Setup recommended: run 'hinata setup-pin' before sensitive actions or enrollment.")
    while True:
        try:
            text = input("\nYou: ").strip()
        except EOFError:
            print()
            return 0
        if not text:
            continue
        if text in {"/quit", "/exit"}:
            return 0
        if text == "/help":
            print(EXAMPLES)
            print(
                "\nShell: /briefing /lockdown /unlock /commander /standdown /voice /speak /stop /reconnect "
                "/status /memory /pin /forget /think [off|quick|balanced|deep|ultra] /ultron [on|off|status] /quit"
            )
            continue
        if text == "/briefing":
            emit_with_approvals(assistant, assistant.process_text("executive briefing"), speak=speak, speech_required=speech_required)
            continue
        if text == "/lockdown":
            print(json.dumps(assistant.engage_lockdown("Interactive shell Red Alert Lockdown"), indent=2))
            continue
        if text == "/unlock":
            try:
                pin = getpass.getpass("HINATA Owner PIN: ")
                print(json.dumps(assistant.release_lockdown(pin), indent=2))
            except (EOFError, PermissionError) as exc:
                print(f"HINATA: {exc}")
            continue
        if text.startswith("/commander"):
            parts = text.split()
            mins = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 10
            try:
                pin = getpass.getpass("HINATA Owner PIN: ")
                print(json.dumps(assistant.activate_commander_mode(pin, minutes=mins), indent=2))
            except (EOFError, PermissionError) as exc:
                print(f"HINATA: {exc}")
            continue
        if text == "/standdown":
            print(json.dumps(assistant.stand_down_commander_mode(), indent=2))
            continue
        if text.split()[0] == "/ultron":
            pieces = text.split()
            operation = pieces[1] if len(pieces) == 2 else "status" if len(pieces) == 1 else "invalid"
            if operation not in {"on", "off", "status"}:
                print("Usage: /ultron [on|off|status]")
            else:
                report = assistant.ultron_status() if operation == "status" else assistant.set_ultron_mode(operation == "on")
                print(json.dumps(report, indent=2))
            continue
        if text.startswith("/think"):
            pieces = text.split()
            if len(pieces) == 1:
                print(json.dumps(assistant.thinking_status(), indent=2))
            else:
                resolved = assistant.set_thinking_mode(pieces[1])
                print(
                    f"Thinking profile: {resolved} "
                    f"({'active' if assistant.orchestrator.thinking_active else 'deliberation off'})"
                )
            continue
        if text == "/reconnect":
            report = assistant.orchestrator.recheck_model(
                download_missing=assistant.config.ollama.auto_pull
            )
            print(f"Ollama connection: {report.get('state')} {report.get('guidance') or ''}".strip())
            continue
        if text == "/status":
            print(json.dumps(assistant.status(), indent=2))
            continue
        if text == "/memory":
            for row in assistant.memory.recent_messages(20):
                print(f"{row['created_at']} {row['role']}: {row['content']}")
            continue
        if text == "/pin":
            setup_pin(assistant)
            continue
        if text == "/forget":
            emit_with_approvals(assistant, assistant.process_text("clear memory"), speak=speak, speech_required=speech_required)
            continue
        if text == "/voice":
            try:
                assistant.tts.stop()
                voice, response = assistant.process_voice()
                print(f"You (voice/{voice.speaker_status}): {voice.text}")
                emit_with_approvals(assistant, response, voice=voice, speak=speak, wait_for_speech=True, speech_required=speech_required)
            except (RuntimeError, OSError, ValueError) as exc:
                print(f"HINATA: Voice request failed safely: {exc}")
            continue
        if text == "/speak":
            speak = not speak
            print(f"Offline speech output {'enabled' if speak else 'disabled'}.")
            continue
        if text == "/stop":
            assistant.tts.stop()
            if assistant.microphone.recording:
                assistant.microphone.cancel()
            print("Listening and speech stopped.")
            continue
        emit_with_approvals(assistant, assistant.process_text(text), speak=speak, speech_required=speech_required)


def wake_loop(assistant: HinataAssistant, duration: float, *, speak: bool = True, speech_required: bool = False) -> int:
    if not assistant.config.wake_word.enabled:
        print("Enable [wake_word] and configure a custom Hey HINATA ONNX model first.", file=sys.stderr)
        return 1
    service = assistant.wake_service
    detected = threading.Event()

    def on_detection(score: float) -> None:
        print(f"Hey HINATA detected (confidence {score:.2f}).")
        detected.set()

    print("Wake-word mode active. Press Ctrl+C to stop; microphone audio stays local.")
    try:
        service.start(on_detection)
        while True:
            if service.last_error:
                raise RuntimeError(service.last_error)
            if not detected.wait(0.25):
                continue
            detected.clear()
            service.stop()  # Release the microphone before recording/transcribing the command.
            detected.clear()
            assistant.tts.stop()  # Never listen while HINATA is still speaking.
            voice, response = assistant.process_voice(duration)
            print(f"You (voice/{voice.speaker_status}): {voice.text}")
            emit_with_approvals(assistant, response, voice=voice, speak=speak,
                                wait_for_speech=True, speech_required=speech_required)
            print("Listening for Hey HINATA again…")
            service.start(on_detection)
    except KeyboardInterrupt:
        print("\nWake-word mode stopped.")
        return 0
    finally:
        service.stop()


def setup_pin(assistant: HinataAssistant) -> int:
    if assistant.authentication.is_configured:
        current = getpass.getpass("Current PIN: ")
        if not assistant.authentication.verify_pin(current):
            print("The current PIN is incorrect.", file=sys.stderr)
            return 1
    first = getpass.getpass("New PIN (4-12 digits): ")
    second = getpass.getpass("Repeat new PIN: ")
    if first != second:
        print("PINs do not match; nothing was changed.", file=sys.stderr)
        return 1
    assistant.authentication.set_pin(first)
    print("PIN updated. It is stored only as a salted PBKDF2 hash.")
    return 0


def enroll(assistant: HinataAssistant, sample_count: int, duration: float) -> int:
    if not assistant.authentication.is_configured:
        print("Run 'hinata setup-pin' before enrolling a biometric voice profile.", file=sys.stderr)
        return 1
    pin = getpass.getpass("Confirm HINATA PIN for voice enrollment: ")
    if not assistant.authentication.verify_pin(pin):
        print("PIN verification failed; enrollment was not changed.", file=sys.stderr)
        return 1
    if not 2 <= duration <= 15:
        print("Enrollment sample duration must be between 2 and 15 seconds.", file=sys.stderr)
        return 1
    if assistant.speaker.is_enrolled and input("Replace the existing voice profile? [y/N]: ").lower() not in {"y", "yes"}:
        print("Enrollment cancelled; the existing profile was retained.")
        return 1
    samples = []
    try:
        for index in range(sample_count):
            input(f"Sample {index + 1}/{sample_count}: press Enter, then speak naturally for {duration:g}s.")
            print("Recording…")
            samples.append(assistant.microphone.record(duration))
            print("Captured. Raw audio will be discarded after embedding.")
        result = assistant.enroll_owner(samples)
    finally:
        samples.clear()
    print(f"Voice profile enrolled from {result['samples']} samples. No raw recordings were saved.")
    print("Voice matching is probabilistic; your PIN is still required for sensitive actions.")
    return 0


def delete_voice_profile(assistant: HinataAssistant) -> int:
    if input("Type DELETE VOICE to remove the enrolled profile: ").strip() != "DELETE VOICE":
        print("Deletion cancelled.")
        return 1
    if assistant.authentication.is_configured:
        if not assistant.authentication.verify_pin(getpass.getpass("HINATA PIN: ")):
            print("PIN verification failed.", file=sys.stderr)
            return 1
    deleted = assistant.speaker.delete_profile()
    print("Voice profile deleted." if deleted else "No voice profile was enrolled.")
    return 0


def memory_command(assistant: HinataAssistant, args: argparse.Namespace) -> int:
    if args.recent is not None:
        rows = assistant.memory.recent_messages(args.recent)
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if args.search is not None:
        print(json.dumps(assistant.memory.search(args.search), indent=2, ensure_ascii=False))
        return 0
    if args.export is not None:
        destination = assistant.database.export_json(Path(args.export))
        print(f"Memory exported without settings or PIN material: {destination}")
        return 0
    command = "clear memory" if args.clear == "all" else f"clear {args.clear}"
    return emit_with_approvals(assistant, assistant.process_text(command))


def pull_model(model: str, ollama_config: OllamaConfig | None = None) -> int:
    executable = shutil.which("ollama")
    if executable is None:
        print("Ollama is not installed. See https://ollama.com/download/windows", file=sys.stderr)
        return 1
    print(f"Downloading {model} through local Ollama. Internet is required for this setup step only.")
    # Start the local service first so a fresh install can pull immediately.
    cfg = ollama_config or load_config().ollama
    cfg.model = model
    OllamaService(cfg).ensure_running()
    environment = os.environ.copy()
    environment["OLLAMA_HOST"] = urlsplit(cfg.host).netloc
    try:
        result = subprocess.run(
            [executable, "pull", model], env=environment, shell=False, check=False, timeout=1800,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if __import__("os").name == "nt" else 0
        )
    except subprocess.TimeoutExpired:
        print("Model download timed out; run 'hinata model pull' again to resume.", file=sys.stderr)
        return 1
    return int(result.returncode)


def doctor(assistant: HinataAssistant) -> int:
    print(f"HINATA {__version__} diagnostic")
    print(f"Platform: {os.name}; Python: {sys.version.split()[0]}")
    if os.name != "nt":
        print("WARNING: Windows app, volume, typing, SAPI, and desktop tests require Windows 11.")
    print("System:", json.dumps(SystemInfo().snapshot()))
    connection = assistant.llm.connect_status()
    print("Ollama connection:", connection.get("state"), "-", connection.get("guidance") or "ok")
    model = assistant.llm.status()
    print("Ollama:", "available" if model["available"] else f"unavailable ({model.get('error', '')})")
    print("Configured model:", assistant.config.ollama.model, "installed:", model["installed"])
    print("Optional PySide6:", desktop_status())
    for package in ("faster_whisper", "sounddevice", "pyttsx3", "resemblyzer", "openwakeword"):
        print(f"Optional {package}:", "installed" if importlib.util.find_spec(package) else "not installed")
    print("Speaker enrolled:", assistant.speaker.is_enrolled)
    print("PIN configured:", assistant.authentication.is_configured)
    print("Permitted roots:", ", ".join(str(path) for path in assistant.config.security.allowed_roots))
    print("Data:", assistant.config.data_dir)
    return 0 if model["available"] and model["installed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
