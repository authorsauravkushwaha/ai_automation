# Sample workspace (HINATA hero workflow)

This folder is a tiny demo workspace for HINATA's local docs workflow.

## Fastest way (reproducible, no model)

From the repo root:

```bash
python scripts/demo_hero_workflow.py
```

## Manual way (inside HINATA)

1. Copy this folder into a permitted location (default allowed roots include `~/Documents`):

```bash
# macOS/Linux
cp -r examples/sample_workspace ~/Documents/hinata-sample-workspace

# Windows PowerShell
Copy-Item -Recurse examples/sample_workspace "$HOME\Documents\hinata-sample-workspace"
```

2. Start HINATA:

```bash
python -m hinata --no-llm
```

3. Run:

```text
index folder Documents/hinata-sample-workspace
list knowledge
search knowledge for onboarding checklist
search knowledge for backup retention policy
```

Notes:
- `search knowledge ...` works without a model (local lexical search).
- `ask knowledge ...` gives a synthesized answer when a local model is configured.
- Indexing requires the normal confirmation/permission flow.
- Default allowed roots are configured in `config.toml` (`[security].allowed_roots`). If you want to index a different folder, add it there.
