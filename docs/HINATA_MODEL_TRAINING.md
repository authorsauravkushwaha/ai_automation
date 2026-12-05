# HINATA-owned model training

Two **experimental, offline training paths** are implemented:

- `finetune`: full-parameter supervised fine-tuning of an existing local Hugging
  Face causal-language-model checkpoint. This is a derivative model: the base
  license and attribution still apply. It is not independent pretraining or LoRA.
- `scratch`: a byte-level BPE tokenizer learned from the training split only,
  and a randomly initialized GPT-2-style transformer (4 layers, 128 embedding
  dimensions, 4 attention heads). No pretrained weights are loaded. This is a
  small training demonstrator, not a capable general assistant or a novel architecture.

Neither path collects conversations or downloads models/data. Training does not
replace the assistant's configured inference backend or grant a model tool access.
Only supplied local checkpoint directories are accepted for fine-tuning; custom
remote model code is disabled. Use checkpoints you trust.

## Setup

```sh
python -m pip install -e '.[training]'
```

Installation requires internet/package access; **training and generation are
local/offline**. A compatible CPU works for the tiny scratch model. Fine-tuning
larger models requires substantially more RAM/VRAM (weights, gradients, optimizer
states and activations); the CLI does not claim to fit arbitrary models on this
machine. It uses batch size one and full AdamW optimization, without quantization,
distributed training, resume support or automatic hyperparameter search.

## Explicit data, never private logs by default

Use UTF-8 JSONL with exactly two nonempty string fields per row:

```json
{"prompt":"Who are you?","response":"I am HINATA, a local assistant."}
```

Supply **separate held-out validation prompts**. Case/whitespace-normalized exact
prompt overlap is rejected; this is not a semantic deduplication guarantee.
Over-context examples are rejected rather than silently truncated. Only response
and EOS tokens contribute to the supervised loss. The prompt format is
`User: {prompt}\nHINATA: `; this is not a base model's vendor chat template.

Only use data you have permission to train on. Remove secrets, credentials,
personal information and untrusted instructions. Dataset licensing statements are
recorded, not independently verified. Do not mix evaluation tasks into training.
The supplied `examples/training/*.jsonl` are synthetic MIT-licensed pipeline
examples, not sufficient training data for useful language ability.

## 1. Train new weights from scratch

```sh
python scripts/train_hinata_llm.py --mode scratch \
  --train examples/training/train.jsonl \
  --validation examples/training/validation.jsonl \
  --output training-runs/hinata-scratch --steps 3 --context 128 \
  --data-license 'Repository synthetic examples; MIT'
```

Commands here use POSIX line continuations; on Windows PowerShell put each command
on one line or replace the trailing backslash with a PowerShell backtick.

## 2. Fine-tune a local checkpoint

This reproducible smoke command fine-tunes the scratch checkpoint above:

```sh
python scripts/train_hinata_llm.py --mode finetune \
  --base-model training-runs/hinata-scratch \
  --base-license 'Locally trained synthetic checkpoint; MIT' \
  --train examples/training/train.jsonl \
  --validation examples/training/validation.jsonl \
  --output training-runs/hinata-finetuned --steps 2 --context 128 \
  --data-license 'Repository synthetic examples; MIT'
```

For a useful derivative model, substitute an independently acquired, licensed
**Hugging Face model + tokenizer directory** for `--base-model`, and provide real
curated data. GGUF/Ollama blobs cannot be trained by this CLI. Default learning
rate is `0.0001`; select it and the step budget using held-out evaluation, not the
smoke settings. Overfitting a few identity examples will not produce reasoning,
reliable tool use, or robust safety.

## 3. Generate locally without actions

```sh
python scripts/chat_hinata_llm.py --model training-runs/hinata-finetuned \
  --prompt 'Hello' --max-new-tokens 32
```

The checkpoint stays in Hugging Face format. It is **not automatically importable
into Ollama or the existing GGUF server**. Conversion depends on architecture and
runtime support; no conversion or live-assistant integration is claimed here.

## Artifacts and measured validation

New output directories contain safetensors weights, tokenizer/config, and a
`training_manifest.json` recording mode, initialization, seed, data SHA-256s,
licensing declarations, parameter count and before/after held-out loss. Existing
output directories are rejected. Private `training-data/` and `training-runs/`
are Git-ignored; do not force-add private corpora or large weights.

Executed on CPU with Torch 2.6.0:

| Check | Result |
|---|---|
| Scratch, 866,048 parameters, 3 updates, 6 train / 2 validation examples | Saved and reloaded; validation loss 6.2432 → 5.9793 |
| Fine-tune that checkpoint, 2 updates | Saved and reloaded; validation loss 5.9793 → 5.9455 |
| Local generation | Completed, but repetitive/non-useful output |
| Dependency-free data/masking regression tests | 7 passed |

Evidence: `docs/audits/hinata-scratch-smoke.json` and
`docs/audits/hinata-finetune-smoke.json`. Lower loss on two examples demonstrates
execution only, **not model quality or safety**. The generated checkpoint files
are local ignored artifacts, not distributed trained model releases.

Before deployment, build licensed and diverse datasets, run disjoint task-quality,
safety, privacy/memorization and resource benchmarks, compare against the base
model, and integrate a compatible inference runtime behind existing permission
checks. A capable from-scratch assistant also needs a much larger pretraining
corpus and compute budget; that training has not been performed here.
