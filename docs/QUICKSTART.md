# Quickstart

This is the shortest path to a working local HINATA setup.

## 1. Prerequisites

- Python 3.11+
- Git
- Optional: [Ollama](https://ollama.com/) (only needed for local model chat)

## 2. Install

```bash
git clone https://github.com/authorsauravkushwaha/ai_automation.git
cd ai_automation
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install -e .
```

## 3. Run without a model (fastest smoke test)

```bash
python -m hinata --no-llm
```

Try:

```text
system info
list preferences
remember that my editor is VS Code
search memory for editor
```

## 3b. Hero workflow demo (local docs search, no model)

```bash
python -m hinata demo
# or: python scripts/demo_hero_workflow.py
```

This runs a real end-to-end demo: index a sample workspace, list knowledge, and search with cited source chunks. See [DEMO.md](DEMO.md).

## 4. Run the local web UI

```bash
python -m hinata web --open
```

The UI runs at a local loopback address (default `http://127.0.0.1:8765`).

## 5. Enable local model chat (optional)

Install Ollama, then pull a small model:

```bash
ollama pull qwen2.5:0.5b-instruct-q4_K_M
```

Check status:

```bash
python -m hinata doctor
python -m hinata status
```

Ask a question:

```bash
python -m hinata ask "Summarize what this project does."
```

Or start interactive chat:

```bash
python -m hinata
```

## 6. Useful commands

```bash
python -m hinata doctor                 # diagnose setup
python -m hinata status                 # machine-readable status
python -m hinata model status           # model details
python -m hinata memory --recent 10     # recent memory
python -m hinata memory --clear all     # clear local memory (careful)
python scripts/run_tests.py             # run tests
```

## Common issues

### `python -m hinata` says model unavailable
- Run `python -m hinata doctor`.
- Make sure Ollama is installed and running.
- Pull the configured model: `ollama pull qwen2.5:0.5b-instruct-q4_K_M`.
- Or use `python -m hinata --no-llm` for deterministic mode.

### `hinata gui` fails
Install GUI deps:

```bash
python -m pip install -e ".[gui]"
```

### Web UI is not reachable from another device
This is intentional. The web UI binds to loopback by default for safety. Use a trusted authenticated reverse proxy only if you understand the risk.

### Where is my data?
By default under `~/.hinata/` (config/data/logs depending on setup). See [SECURITY.md](SECURITY.md).

## Next docs

- [README](../README.md)
- [Windows install](INSTALL_WINDOWS.md)
- [Security model](SECURITY.md)
- [Roadmap / validation status](STAGE_STATUS.md)
