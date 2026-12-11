# Demo

This folder contains a reproducible local demo of HINATA's hero workflow: **index local docs and search them with citations (no model required).**

## 60–90 second demo (terminal)

### Prerequisites
- Python 3.11+
- This repo installed (`python -m pip install -e .`)

### Run the automated demo

```bash
python scripts/demo_hero_workflow.py
```

This script:
1. copies `examples/sample_workspace/` into a temporary Documents folder
2. starts HINATA in no-LLM mode
3. indexes the folder (with the normal confirmation step)
4. lists indexed knowledge
5. searches for "onboarding checklist"
6. searches for "backup retention policy"
7. prints cited source chunks

It uses a temporary data directory and cleans up after itself.

### Real transcript

See [`demo/hero-workflow.transcript.txt`](demo/hero-workflow.transcript.txt) for a captured run.

### Terminal demo (SVG)

![HINATA terminal demo](images/hero-workflow-demo.svg)

## Manual hero workflow (what to type)

Copy the sample into a permitted root (defaults include `~/Documents`):

```bash
# macOS/Linux
cp -r examples/sample_workspace ~/Documents/hinata-sample-workspace

# Windows PowerShell
Copy-Item -Recurse examples/sample_workspace "$HOME\Documents\hinata-sample-workspace"
```

Start HINATA:

```bash
python -m hinata --no-llm
```

Then:

```text
index folder Documents/hinata-sample-workspace
list knowledge
search knowledge for onboarding checklist
search knowledge for backup retention policy
```

When HINATA asks for confirmation before indexing, approve it (this is the normal permission gate).

Notes:
- `search knowledge ...` is deterministic/local and works without a model.
- `ask knowledge ...` synthesizes an answer when a local model is configured.
- To index a folder outside the default allowed roots, add it to `[security].allowed_roots` in `config.toml`.

## Web UI demo

```bash
python -m hinata web --open
```

The web UI runs on loopback by default. It shows the same local assistant flow with approval cards.

A static UI overview (illustration, not a live capture) is in [`images/web-ui-preview.svg`](images/web-ui-preview.svg).

## Demo assets

- Real terminal transcript: [`demo/hero-workflow.transcript.txt`](demo/hero-workflow.transcript.txt)
- Terminal demo SVG: [`images/hero-workflow-demo.svg`](images/hero-workflow-demo.svg) (generated from the captured run with `svg-term-cli`)
- Reproducible script: [`../scripts/demo_hero_workflow.py`](../scripts/demo_hero_workflow.py)

A desktop-screen GIF/video of the web UI still needs a machine with a desktop/browser. The terminal demo above is real and reproducible.
