# Smoke report

**Date:** 2026-12-11
**Environment:** Linux (sandbox), Python 3.11.2, x86_64
**Scope:** no-model smoke checks (real run) + full unit test suite
**Model/Ollama:** not installed in this environment (expected for no-model smoke)

## Result

- Smoke script: **8/8 checks passed**
- Full unit tests: **883 passed, 70 skipped, 0 failed** (`python scripts/run_tests.py`)

## Smoke script output

```text
HINATA smoke test
Platform: Linux-6.1.158+-x86_64-with-glibc2.36
Python: 3.11.2
Repo: /home/user/ai_automation

[PASS] cli --version
  HINATA 0.1.0
[PASS] cli status --no-model-check
  version=0.1.0 keys=32
[PASS] cli doctor (diagnostic report produced)
  HINATA 0.1.0 diagnostic
  Platform: posix; Python: 3.11.2
  WARNING: Windows app, volume, typing, SAPI, and desktop tests require Windows 11.
  System: {"os": "Linux-6.1.158+-x86_64-with-glibc2.36", "python": "3.11.2", "processor": "x86_64", "logical_cpus": 2, "memory": {"total_gb": 3.8, "available_gb": 3.2}, "home_disk": {"total_gb": 20.3, "free_gb": 19.1}}
  Model provider connection: not_installed - Ollama is not installed. Install it from https://ollama.com/download/linux, or run: curl -fsSL https://ollama.com/install.sh | sh
[PASS] hero workflow demo (no model)
  [2] /tmp/hinata-demo-zpmq46dz/Documents/sample_workspace/README.md (chunk 1)
  
  Note: this is a local extractive answer (no LLM synthesis). For a synthesized answer, configure a local model and retry.
  
  Demo complete. Data was stored in a temporary directory and not kept.
[PASS] deterministic help command
  ok
[PASS] web UI server builds
  ok
[PASS] eval harness self-test (mock, not model quality)
  off: 8/8 exact matches; median 0.00s
  ultra: 8/8 exact matches; median 0.00s
  Evidence: /tmp/tmp9p4tmo2s/mock-eval.json
[PASS] release artifacts build
  Built release artifacts:
    /home/user/ai_automation/dist/hinata-local-assistant-0.0.0-smoke-source.zip
    /home/user/ai_automation/dist/hinata-local-assistant-0.0.0-smoke-source.tar.gz
    /home/user/ai_automation/dist/SHA256SUMS.txt

Result: 8/8 checks passed
```

## What this proves

- The CLI boots and reports status/diagnostics.
- The hero workflow works end-to-end without a model (index → search → grounded extractive cited answer).
- The deterministic `help` command works.
- The web UI server builds.
- The eval harness runs end-to-end in mock self-test mode (pipeline/scoring/report verified; **not** model quality).
- Release artifacts can be built and checksummed.

## What this does NOT prove

- Windows 11 desktop behavior, PySide6 GUI, SAPI/voice, or Windows-specific installers (run `scripts/smoke_windows.ps1` on a Windows 11 machine).
- Real local-model quality/latency (no Ollama/model in this environment). See `docs/MODEL_EVAL_REPORT.md`.
- Published GitHub release / signed binaries.

## Windows smoke (run on target machine)

```powershell
./scripts/smoke_windows.ps1
```
