# Local model evaluation report

**Status:** NOT RUN (no local model available in this environment)  
**Date:** 2026-12-11  
**Environment:** Linux-6.1.158+-x86_64-with-glibc2.36, Python 3.11.2, x86_64

## What was attempted

1. The pinned real-model evaluation command was prepared and the environment was checked. Ollama was not installed/running and the configured model was not available, so **no real model-quality measurement** was produced.
2. The eval harness itself was verified end-to-end with a deterministic mock responder (`--mock`). This confirms the harness/scoring/report pipeline works, **not** model quality.

Raw machine-readable reports:
- Real-model attempt (not run): [`model-eval-report.json`](model-eval-report.json)
- Harness self-test (mock, NOT model quality): [`model-eval-harness-selftest.json`](model-eval-harness-selftest.json)

## Harness self-test command (no model, verifies pipeline only)

```bash
python scripts/evaluate_ultron_local.py --mock --repeat 1 --corpus evals/ultron-local-v1.json --output docs/model-eval-harness-selftest.json
```

## Exact command (run on target hardware)

```bash
python scripts/evaluate_ultron_local.py \
  --model qwen2.5:0.5b-instruct-q4_K_M \
  --corpus evals/ultron-local-v1.json \
  --repeat 2 \
  --max-regressions 0 \
  --min-ultra-accuracy 1.0 \
  --output eval-results/ultron-local.json
```

## Corpus

- Corpus: `evals/ultron-local-v1.json`
- Corpus SHA256: see `model-eval-report.json`
- Cases: 24 (small development regression set; not a general benchmark)

## How to interpret results (no hype)

- This corpus is a **small, bounded regression check**. Passing it does **not** mean the model is "best", generally intelligent, safe, or production-ready.
- Report the exact model tag, hardware, runtime, repeat count, corpus hash, and all misses.
- Run on the target Windows laptop (or the actual deployment machine) for meaningful latency/resource numbers.
- If the model is not available, record that honestly (as this report does).

## Observed in this environment

```json
{
  "status": "not_run",
  "reason": "local_model_unavailable",
  "error": "Cannot reach local Ollama at http://127.0.0.1:11434: <urlopen error [Errno 111] Connection refused>"
}
```
