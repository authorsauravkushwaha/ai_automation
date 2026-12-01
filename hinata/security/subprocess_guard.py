"""Minimal deterministic environment for bounded, non-shell subprocesses."""
from __future__ import annotations

import os


def clean_subprocess_env() -> dict[str, str]:
    """Return a small environment without inherited Python injection variables."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "LC_ALL": "C",
        "LANG": "C",
        "PYTHONNOUSERSITE": "1",
    }
    for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env
