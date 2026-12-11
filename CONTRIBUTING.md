# Contributing to HINATA

Thanks for helping improve HINATA. Small, tested, honest improvements are welcome.

Before making changes, read:
- [README](README.md)
- [Quickstart](docs/QUICKSTART.md)
- [Security model](docs/SECURITY.md)
- [Roadmap / validation status](docs/STAGE_STATUS.md)

## Development setup

Python 3.11+ is required.

```bash
git clone https://github.com/authorsauravkushwaha/ai_automation.git
cd ai_automation
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install -e ".[dev,documents]"
```

## Run checks

```bash
python scripts/run_tests.py
ruff check hinata tests scripts
mypy hinata
```

Or:

```bash
make test
make lint
```

## Optional extras

- GUI: `pip install -e ".[gui]"`
- Speech: `pip install -e ".[speech]"` / `".[tts]"` (platform/model dependent)
- Web automation: `pip install -e ".[web-automation]"`
- Full dev + docs deps: see `pyproject.toml`

## Guidelines

- Keep changes focused and easy to review.
- Add/update tests for behavior and failure paths.
- Do not claim hardware, security, or real-model validation you did not perform.
- Preserve explicit consent for downloads and sensitive actions.
- Preserve offline-first behavior and approval boundaries.
- Do not commit secrets, local databases, recordings, model weights, or private user data.

## Pull requests

Include:
- what changed
- why
- how to test
- what you could not test (especially Windows/hardware/model-specific cases)

For vulnerabilities, follow [SECURITY.md](SECURITY.md) instead of opening a public exploit report.
