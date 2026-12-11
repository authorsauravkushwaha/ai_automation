# HINATA 0.1.0 (alpha)

Local-first desktop assistant with permission-gated tools and optional local LLM support.

> Alpha release. No independent security audit. Real-model quality/latency depends on your hardware and model.

## Highlights

- **No-model hero workflow:** index local docs and get grounded, cited answers (extractive) without any model.
- **Smart no-LLM fallback:** plain questions like "what is the backup policy?" can be answered from indexed docs with citations.
- **Deterministic local commands:** `system info`, file/folder actions, preferences/memory, knowledge indexing/search.
- **Optional local-model chat:** Ollama-backed local chat/planning (configurable).
- **Web UI:** local loopback UI (`python -m hinata web --open`).
- **Safety posture:** permission-gated side effects, local-first defaults, explicit online/web controls.

## Quick try

```bash
python -m hinata demo
```

Or with Docker:

```bash
docker build -t hinata .
docker run --rm hinata
```

## Known limits

- Not a security sandbox for untrusted code execution.
- Real model quality/latency is hardware/model dependent.
- Windows 11-specific GUI/voice paths need target-machine smoke validation.
- No hosted cloud model required by default; no guarantee of "best AI" quality.

## Verification (this repo)

- Unit tests: 883 passed, 70 skipped, 0 failed (Linux).
- No-model smoke: 7/7 passed (`scripts/smoke_test.py`).
- Model eval harness: self-test passed (mock harness only; real model eval requires preloaded Ollama model).

See `docs/SMOKE_REPORT.md`, `docs/MODEL_EVAL_REPORT.md`, and `docs/RELEASE_CHECKLIST.md`.
