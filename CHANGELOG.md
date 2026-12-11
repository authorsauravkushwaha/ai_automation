# Changelog

All notable changes to this project should be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html) where practical for an alpha project.

## [Unreleased]

### Added
- `docs/QUICKSTART.md` for a short cross-platform setup path.
- `docs/WEAKNESS_AUDIT_2026-12-11.md` with an evidence-based audit and adoption barriers.
- `docs/DEMO.md` and a reproducible no-model hero workflow demo (`scripts/demo_hero_workflow.py`, also available as `python -m hinata demo`).
- `examples/sample_workspace/` sample docs for first-run success.
- `docs/MODEL_EVAL_REPORT.md` and raw `docs/model-eval-report.json` (honest "not run / no local model" report), plus mock eval-harness self-test report (`docs/model-eval-harness-selftest.json`, not model quality).
- `docs/RELEASE_NOTES_0.1.0.md` draft release notes.
- `docs/RELEASE_CHECKLIST.md` and `scripts/build_release_artifacts.py` for versioned release prep/checksums.
- `scripts/smoke_test.py` (cross-platform), `scripts/smoke_windows.ps1` (Windows), and a real captured `docs/SMOKE_REPORT.md`.
- `.github/workflows/release.yml` for tag-triggered release artifact builds.
- Install/UX issue templates (`install_problem.yml`, `ux_feedback.yml`, issue template config).
- `config.minimal.example.toml` for low-friction local setup.
- `Dockerfile` and `.dockerignore` for a no-local-Python demo run (`docker run --rm hinata`).
- `Makefile` with common dev commands (including `make demo` and `make release-artifacts`).
- `.editorconfig` for consistent editor defaults.
- `hinata.__version_info__` and package version metadata helpers.

### Changed
- Rewrote `README.md` to be shorter, honest, and quickstart-first; added hero workflow and demo links.
- Improved `setup.sh` with clearer local install flow and next-step guidance.
- Improved `pyproject.toml` metadata (keywords, classifiers, project URLs).
- Improved `CONTRIBUTING.md` to clarify cross-platform development.
- Made web search user-agent string version-aware.

### Fixed
- Reduced documentation/positioning drift that made the project hard to evaluate.
- Improved local knowledge search ranking (distinct-term coverage + frequency tie-breaker + stopword filtering) so the most relevant doc ranks first.
- Made Ollama install guidance platform-aware in `doctor`/service status (Linux/macOS/Windows).
- Made `scripts/evaluate_ultron_local.py` report a clean JSON "not_run" result when no local model is reachable.
- Added deterministic `help`/capabilities command (works in no-LLM mode) and a grounded no-model fallback for `ask knowledge` so the hero workflow works without a local model.
- Added smart no-LLM question fallback: plain questions can be answered from indexed local docs with grounded extractive citations (when matches exist).

## [0.1.0] - 2026-12-11

### Added
- Initial public alpha codebase: local assistant CLI/GUI/web UI, tool orchestration, local model integration, knowledge/memory features, and test suite.
