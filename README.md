# HINATA

Local-first desktop assistant for people who want AI help without sending their files to a cloud service by default.

[![Tests](https://github.com/authorsauravkushwaha/ai_automation/actions/workflows/tests.yml/badge.svg?branch=main&event=push)](https://github.com/authorsauravkushwaha/ai_automation/actions/workflows/tests.yml?query=branch%3Amain+event%3Apush)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

HINATA runs on your machine. It can answer questions with a local model (via Ollama), use deterministic local tools, search/index local files, and optionally use a browser-style web UI. Sensitive actions are designed to be permission-gated.

> **Status: alpha.** Good for local experiments and contributor testing. Not independently security-audited and not validated on every Windows laptop configuration. See [Security](#safety--privacy) and [current limitations](docs/WEAKNESS_AUDIT_2026-12-11.md).

## Try it in 30 seconds (no model, no GPU)

```bash
git clone https://github.com/authorsauravkushwaha/ai_automation.git
cd ai_automation
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install -e .
python -m hinata --no-llm
```

Then try:

```text
system info
open folder Documents
remember that my editor is VS Code
list preferences
search memory for editor
```

This mode is useful for verifying the app works before you download any model.

## Hero workflow: search local docs with citations (no model)

```bash
python -m hinata demo
```

This indexes a small sample workspace, searches it, and prints cited source chunks. It uses a temporary data directory and cleans up after itself. After indexing, plain questions like `what is the backup policy?` also get a grounded no-model answer with citations. See [docs/DEMO.md](docs/DEMO.md) and [examples/sample_workspace/](examples/sample_workspace/).

![HINATA terminal demo](docs/images/hero-workflow-demo.svg)

## Docker quick try (no local Python setup)

```bash
docker build -t hinata .
docker run --rm hinata
```

Runs the no-model hero workflow demo inside a container.

## Try the local web UI

The web UI is the easiest cross-platform way to use HINATA.

```bash
python -m hinata web --open
```

It binds to loopback (`127.0.0.1`) by default. The page includes a local session token, but that token is **not** user authentication; do not expose the server to an untrusted network without an authenticated reverse proxy.

## Use a local AI model (optional)

HINATA can use a local Ollama model for chat/planning-style responses.

1. Install [Ollama](https://ollama.com/).
2. Pull a small model:

```bash
ollama pull qwen2.5:0.5b-instruct-q4_K_M
```

3. Run HINATA:

```bash
python -m hinata
```

Useful checks:

```bash
python -m hinata doctor
python -m hinata status
python -m hinata ask "Explain what you can do on this machine."
```

For Windows setup details, see [docs/INSTALL_WINDOWS.md](docs/INSTALL_WINDOWS.md). For a shorter guide, see [docs/QUICKSTART.md](docs/QUICKSTART.md).

## When to use HINATA

Use HINATA when you want:
- a **local-first** assistant experiment where data stays on your machine by default;
- a **permission-gated** tool runner (files/apps/system actions ask before side effects);
- a codebase you can inspect and extend in plain Python;
- a **no-model mode** for deterministic local commands.

Do **not** use HINATA when you need:
- a production-hardened enterprise assistant;
- guaranteed "best AI" quality (model quality depends on your local model/hardware);
- a fully sandboxed environment for untrusted code execution;
- a polished consumer app with one-click install on every platform (this is still alpha).

## What works today

| Area | What you can try | Notes |
|---|---|---|
| Deterministic local commands | `system info`, open/list files/folders, remember/list preferences | Works without a model (`--no-llm`). |
| Local chat | `python -m hinata` / `hinata ask "..."` | Needs a configured local model (Ollama by default). |
| Web UI | `python -m hinata web --open` | Local loopback UI for chat/approval flow. |
| Local knowledge search | index a file/folder, then search/ask knowledge | File access is limited to configured allowed roots. |
| Web search/fetch | `search about ...`, `fetch webpage https://...` | Online features are policy-controlled; can be disabled. |
| Desktop GUI | `python -m hinata gui` | Requires `pip install -e ".[gui]"` and a supported desktop environment. |
| Voice | `listen`, `speak`, `setup-speech`, `wake` | Optional dependencies/models; hardware validation still needed. |

See [docs/STAGE_STATUS.md](docs/STAGE_STATUS.md) for the detailed capability/validation matrix.

## Safety & privacy

- **Local by default:** normal configuration is aimed at local operation. Optional online/web features are explicit.
- **Permission gate:** actions with side effects should go through the permission/approval flow.
- **No cloud model required:** the default path is local Ollama, not a hosted LLM.
- **Data location:** HINATA stores local config/data under `~/.hinata` by default (or the configured data dir). You can inspect/export/clear memory with CLI commands.
- **Not a security boundary:** the workspace test runner is **not** a full OS sandbox. Do not run untrusted code without a separate sandbox/VM.
- **Alpha software:** no independent security audit. See [docs/SECURITY.md](docs/SECURITY.md).

## Configuration

Start with the minimal config:

```bash
cp config.minimal.example.toml config.toml
```

Or use the full example:

```bash
cp config.example.toml config.toml
```

Useful config knobs:

```toml
[ollama]
enabled = true
host = "http://127.0.0.1:11434"
model = "qwen2.5:0.5b-instruct-q4_K_M"

[security]
strict_offline = false
web_search_enabled = true

[personality]
default_mode = "friend"
```

## CLI cheat sheet

```bash
hinata --no-llm                    # deterministic local mode
hinata                             # interactive chat (local model)
hinata ask "..."                   # one question
hinata web --open                  # local web UI
hinata gui                         # desktop UI (optional GUI deps)
hinata doctor                      # diagnose local setup
hinata status                      # JSON status
hinata model status                # model/runtime status
hinata memory --recent 10          # inspect local memory
hinata memory --clear conversations
```

## Project layout

```text
hinata/
  core/          assistant, orchestrator, config, model, memory, planning
  automation/    apps/files/web/system tools
  knowledge/     local document indexing/search
  interface/     PySide6 desktop UI
  web/           local browser UI
  security/      validation, auth, offline guard, redaction
  speech/        STT/TTS/wake-word adapters
  tests/         unittest suite
docs/            install, security, roadmap, audits
scripts/         test runner / helpers
```

## Development

```bash
python -m pip install -e ".[dev]"
python scripts/run_tests.py
ruff check hinata tests scripts
mypy hinata
```

Or use:

```bash
make test
make lint
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Docs

- [Quickstart](docs/QUICKSTART.md)
- [Demo (hero workflow)](docs/DEMO.md)
- [Windows install](docs/INSTALL_WINDOWS.md)
- [Security model](docs/SECURITY.md)
- [Roadmap / validation status](docs/STAGE_STATUS.md)
- [Current weakness audit](docs/WEAKNESS_AUDIT_2026-12-11.md)
- [Adoption/evidence review](docs/ADOPTION_REVIEW.md)
- [Model eval report (honest)](docs/MODEL_EVAL_REPORT.md)
- [Smoke report](docs/SMOKE_REPORT.md)
- [Release checklist](docs/RELEASE_CHECKLIST.md)

## License

[MIT](LICENSE)
