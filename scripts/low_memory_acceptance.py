#!/usr/bin/env python3
"""Low-memory hardware acceptance: profile ladder under kernel-enforced limits.

Closes the target-hardware half of U012 (hardware-aware defaults) with
recorded evidence that a conservative profile actually runs where an
aggressive one does not, under real kernel constraints.

Enforcement (no root required):
  * each benchmark cell runs in a fresh child process with
    ``RLIMIT_AS`` set to the cell's memory cap and CPU affinity pinned to a
    single core -- the kernel enforces both; allocations past the cap fail
    with real ``MemoryError``/``ENOMEM`` outcomes, and a crash is recorded
    as a crash, never as a pass.
  * honest boundary: ``RLIMIT_AS`` caps virtual address space, which is
    *stricter* than physical-RAM exhaustion on a real low-RAM device (whose
    OOM-killer path cannot be reproduced without a physically small machine).
    ``SystemInfo``/``HardwareCapabilityService`` read host capacity (sysconf),
    so they report the host's profile, not the rlimit cap -- recorded as a
    boundary, not papered over.

Cells (default): memory caps 1536 / 1024 / 512 MB x profiles
``conservative_cpu`` (2048 ctx) and ``balanced`` (4096 ctx), each loading the
real model file and running one short completion. The model comes from
``--model-file`` or ``$HINATA_LOW_MEMORY_MODEL``; there is no baked-in path, so
a missing model degrades to the allocation probe (allocating the profile's
``estimate_model_memory_mb`` budget) and the report records that as a problem
rather than silently passing.

Usage:
    python scripts/low_memory_acceptance.py --model-file /path/model.gguf
        [--caps 1536,1024,512] [--max-tokens 16] [--timeout 300] [--out report.json]

Writes a versioned JSON report (``hinata.low-memory-acceptance/v1``).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import resource
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "hinata.low-memory-acceptance/v1"
MODEL_ENV_VAR = "HINATA_LOW_MEMORY_MODEL"

# (profile_name, context_tokens, base_threads) -- mirrors recommend_profile()
PROFILES: list[tuple[str, int, int]] = [
    ("conservative_cpu", 2048, 2),
    ("balanced", 4096, 4),
]
CONSISTENT_PROFILES = {"conservative_cpu"}


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _model_digest(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ------------------------------------------------------------------ child cell

def _child_cell(*, cap_mb: int, model: str, ctx: int, threads: int,
                max_tokens: int) -> None:
    """Run one benchmark cell; print a single JSON line to stdout."""
    result: dict[str, Any] = {
        "cap_mb": cap_mb, "context_tokens": ctx, "threads": threads,
        "max_tokens": max_tokens, "ok": False, "model": "absent",
        "peak_rss_mb": None, "load_seconds": None, "inference_seconds": None,
        "error": None,
    }
    # Kernel enforcement first, before any allocation below.
    resource.setrlimit(resource.RLIMIT_AS, (cap_mb << 20, cap_mb << 20))
    try:
        os.sched_setaffinity(0, {0})
    except (AttributeError, OSError):
        pass

    if model:
        try:
            t0 = time.monotonic()
            import llama_cpp  # noqa: WPS433 - optional dependency, probed here

            llm = llama_cpp.Llama(
                model_path=model, n_ctx=ctx, n_threads=max(1, threads),
                n_batch=ctx, verbose=False,
            )
            result["load_seconds"] = round(time.monotonic() - t0, 2)
            t1 = time.monotonic()
            out = llm.create_chat_completion(
                messages=[{"role": "user", "content": "Count from 1 to 4."}],
                max_tokens=max_tokens, temperature=0.0,
            )
            result["inference_seconds"] = round(time.monotonic() - t1, 2)
            text = str(out["choices"][0]["message"]["content"])[:120]
            result.update(ok=True, model="llama_cpp", text_preview=text)
        except Exception as exc:  # noqa: BLE001 - any failure is recorded, not raised
            result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    else:
        # Fallback: allocate the profile's estimated model-memory budget.
        try:
            sys.path.insert(0, str(REPO_ROOT))
            from hinata.core.providers import HardwareCapabilityService

            estimate = HardwareCapabilityService.estimate_model_memory_mb(
                weights_mb=322, context_tokens=ctx
            )
            budget = estimate["estimated_total_mb"] << 20
            t0 = time.monotonic()
            block = bytearray(budget)
            block[0] = 1
            result["load_seconds"] = round(time.monotonic() - t0, 2)
            result.update(ok=True, model="allocation_probe",
                          allocated_mb=estimate["estimated_total_mb"])
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"[:300]

    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result["peak_rss_mb"] = round(peak_kb / 1024, 1)
    print(json.dumps(result))


# ------------------------------------------------------------------ parent

def _run_cell(script: Path, cap_mb: int, model: str, ctx: int, threads: int,
              max_tokens: int, timeout: int) -> dict[str, Any]:
    cmd = [sys.executable, str(script), "--child", "--cap", str(cap_mb),
           "--ctx", str(ctx), "--threads", str(threads), "--max-tokens", str(max_tokens)]
    if model:
        cmd += ["--model", model]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout after {timeout}s (kernel or model stall)"}
    if proc.returncode != 0:
        return {"ok": False,
                "error": f"child exited {proc.returncode}: {proc.stderr.strip()[-200:]}"}
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        return {"ok": False, "error": f"child output unparseable: {exc}"}
    payload["child_returncode"] = proc.returncode
    return payload


def _host_detection() -> dict[str, Any]:
    sys.path.insert(0, str(REPO_ROOT))
    from hinata.automation.system_info import SystemInfo
    from hinata.core.providers import HardwareCapabilityService

    snap = SystemInfo().snapshot()
    detected = HardwareCapabilityService(system_info=SystemInfo()).detect()
    profile = detected.get("recommended_profile", {})
    mem = snap.get("memory", {})
    return {
        "os": platform.platform(),
        "logical_cpus": snap.get("logical_cpus"),
        "total_ram_gb": mem.get("total_gb"),
        "available_ram_gb": mem.get("available_gb"),
        "recommended_profile": profile.get("profile_name"),
        "recommended_context_tokens": profile.get("recommended_context_tokens"),
        "boundary": ("detection reads host capacity (sysconf); an rlimit cap "
                     "imposed on benchmark children is invisible to it"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--cap", type=int, default=0)
    parser.add_argument("--ctx", type=int, default=2048)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=16)
    parser.add_argument("--model", default="")
    parser.add_argument("--model-file", default="",
                        help=f"GGUF model path (falls back to ${MODEL_ENV_VAR}, "
                             "else allocation probe)")
    parser.add_argument("--caps", default="1536,1024,512")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    if args.child:
        _child_cell(cap_mb=args.cap, model=args.model, ctx=args.ctx,
                    threads=args.threads, max_tokens=args.max_tokens)
        return 0

    # No baked-in path: --model-file, else $HINATA_LOW_MEMORY_MODEL, else the
    # allocation probe (recorded as a problem below).
    model_arg = args.model_file or os.environ.get(MODEL_ENV_VAR, "")
    model_file = Path(model_arg) if model_arg else None
    model: str = ""
    model_digest: str | None = None
    if model_file is not None and model_file.is_file():
        model = str(model_file)
        model_digest = _model_digest(model_file)
    caps = [int(part) for part in re.split(r"[,\s]+", args.caps) if part.strip()]

    host = _host_detection()
    host_is_low_ram = (host["total_ram_gb"] or 0) < 8.0
    cells: list[dict[str, Any]] = []
    for cap in caps:
        for profile_name, ctx, _base_threads in PROFILES:
            cell = {"cap_mb": cap, "profile": profile_name, "context_tokens": ctx}
            # Single core for every cell: the "low-end CPU" half of the profile.
            cell.update(_run_cell(Path(__file__), cap, model, ctx, 1,
                                  args.max_tokens, args.timeout))
            cells.append(cell)

    fits = {(c["profile"], c["cap_mb"]): c["ok"] for c in cells}
    conservative_fits = [c for c in cells if c["profile"] == "conservative_cpu" and c["ok"]]
    balanced_fails = [c for c in cells if c["profile"] == "balanced" and not c["ok"]]
    same_cap_split = sorted(
        c for c in caps
        if fits.get(("conservative_cpu", c)) and not fits.get(("balanced", c))
    )
    discriminative = bool(same_cap_split) or bool(balanced_fails)
    detection_ok = (host["recommended_profile"] in CONSISTENT_PROFILES
                    and host_is_low_ram) or not host_is_low_ram
    problems = []
    if not model:
        problems.append("model file absent; allocation probe only (not a model run)")
    if not conservative_fits:
        problems.append("conservative profile did not fit at any cap")
    if not balanced_fails:
        problems.append("balanced profile did not fail at any cap (ladder not discriminative)")
    if not detection_ok:
        problems.append(f"host detection returned {host['recommended_profile']} "
                        f"on a {host['total_ram_gb']} GB host")
    verdict = "PASS" if not problems else ("PARTIAL" if conservative_fits else "FAIL")

    report = {
        "schema": SCHEMA,
        "generated_utc": _utc(),
        "host": host,
        "model": {
            "path": model or None,
            "sha256": model_digest,
            "mode": "llama_cpp real inference" if model else "allocation probe",
        },
        "enforcement": {
            "mechanism": "RLIMIT_AS per child + CPU affinity to 1 core",
            "boundary": ("RLIMIT_AS caps virtual address space (stricter than "
                         "physical RAM exhaustion); the OOM-killer path of a "
                         "physically low-RAM device is NOT reproduced here"),
        },
        "cells": cells,
        "checks": {
            "detection_consistent": detection_ok,
            "conservative_fit_caps": sorted({c["cap_mb"] for c in conservative_fits}),
            "balanced_fail_caps": sorted({c["cap_mb"] for c in balanced_fails}),
            "same_cap_split": same_cap_split,
            "ladder_discriminative": discriminative,
        },
        "problems": problems,
        "verdict": verdict,
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"EVIDENCE: {out}")
    print(f"VERDICT: {verdict}")
    return 0 if verdict == "PASS" else (2 if verdict == "PARTIAL" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
