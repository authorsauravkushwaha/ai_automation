#!/usr/bin/env bash
# HINATA local setup helper (Linux/macOS).
# Safe by default: creates a venv, installs HINATA, and prints next steps.
# It does NOT download models.

set -euo pipefail

PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="${VENV_DIR:-.venv}"
INSTALL_EXTRAS="${INSTALL_EXTRAS:-}"   # e.g. "gui,dev" or "dev"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Error: $PYTHON_BIN not found. Install Python 3.11+ and retry."
  exit 1
fi

echo "==> HINATA setup"
echo "    Python: $($PYTHON_BIN --version 2>&1)"
echo "    Venv:   $VENV_DIR"

if [ ! -d "$VENV_DIR" ]; then
  echo "==> Creating virtual environment"
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

# shellcheck disable=SC1090
source "$VENV_DIR/bin/activate"

echo "==> Upgrading pip"
python -m pip install --upgrade pip >/dev/null

if [ -n "$INSTALL_EXTRAS" ]; then
  echo "==> Installing HINATA with extras: [$INSTALL_EXTRAS]"
  python -m pip install -e ".[$INSTALL_EXTRAS]"
else
  echo "==> Installing HINATA (core)"
  python -m pip install -e .
fi

echo
echo "Setup complete."
echo
echo "Next steps:"
echo "  source $VENV_DIR/bin/activate"
echo "  python -m hinata --version"
echo "  python -m hinata doctor"
echo "  python -m hinata --no-llm          # fastest smoke test (no model)"
echo "  python -m hinata web --open        # local web UI"
echo
echo "Optional:"
echo "  Install Ollama and pull a model for local chat:"
echo "    ollama pull qwen2.5:0.5b-instruct-q4_K_M"
echo "  Then run: python -m hinata"
echo
echo "For Windows setup, use setup.cmd / setup.ps1."
