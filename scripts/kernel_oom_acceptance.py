"""Exercise a real kernel OOM kill in a disposable Docker memory cgroup.

Requires Docker; never allocates pressure on the host outside the capped container.
This is not evidence for a physical device's global OOM selection policy.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import uuid
from pathlib import Path


def run(image: str) -> dict:
    name = f"hinata-oom-{uuid.uuid4().hex}"
    command = [
        "docker", "run", "--name", name, "--network=none", "--memory=128m",
        "--memory-swap=128m", "--pids-limit=32", image, "python", "-u", "-c",
        "import time; print('allocation-started', flush=True); "
        "blocks=[]\nwhile True:\n blocks.append(bytearray(8*1024*1024))\n time.sleep(0.01)",
    ]
    try:
        child = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
        inspected = subprocess.run(
            ["docker", "inspect", name], capture_output=True, text=True, timeout=15, check=True,
        )
        info = json.loads(inspected.stdout)[0]
        state, config = info["State"], info["HostConfig"]
        passed = (
            child.returncode == 137 and state["OOMKilled"] is True
            and state["ExitCode"] == 137 and config["Memory"] == 128 * 1024 * 1024
            and config["MemorySwap"] == config["Memory"]
            and "allocation-started" in child.stdout
        )
        return {
            "schema": "hinata.kernel-oom-acceptance/v1", "verdict": "PASS" if passed else "FAIL",
            "scope": "Linux memory-cgroup kernel OOM, not physical-device global OOM",
            "command": command, "exit_code": child.returncode, "state": state,
            "memory_bytes": config["Memory"], "memory_swap_bytes": config["MemorySwap"],
            "image_id": info["Image"], "stdout": child.stdout, "stderr": child.stderr,
        }
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="python:3.11-slim")
    parser.add_argument("--out", type=Path, default=Path("evidence/kernel-oom.json"))
    args = parser.parse_args()
    try:
        report = run(args.image)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        report = {"schema": "hinata.kernel-oom-acceptance/v1", "verdict": "FAIL", "error": str(exc)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
