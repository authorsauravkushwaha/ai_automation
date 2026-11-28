# Ultron quality repair: evidence, not a perfection claim

This follow-up addresses the real regression where ultra changed a correct
`UNKNOWN` answer into an invented room, while consuming substantially more model
calls. Ultron remains enabled by default; no permissions, confirmations, PIN,
lockdown, saved policy, inference-disable flags or model-download defaults change.

## Final real-model results

Tested code: `111c9f8`; [four-job quality matrix](https://github.com/authorsauravkushwaha/ai_automation/actions/runs/46174773984)
**passed with the predeclared thresholds unchanged**.

Each score includes two repeats: 16 answers means eight distinct cases; 32 means
sixteen distinct cases. Altogether these are **24 distinct development cases**, not
96 independent problems.

| Model | Corpus | Off exact matches | Ultra exact matches | Off median | Ultra median |
|---|---|---:|---:|---:|---:|
| 0.5b Q4_K_M | ultron-local-v1 | 12/16 | **16/16** | 0.887s | 1.063s |
| 0.5b Q4_K_M | ultron-transfer-v1 | 18/32 | **32/32** | 1.070s | 1.072s |
| 1.5b Q4_K_M | ultron-local-v1 | 12/16 | **16/16** | 1.569s | 1.575s |
| 1.5b Q4_K_M | ultron-transfer-v1 | 20/32 | **32/32** | 1.454s | 1.460s |

**Aggregate: off 62/96, ultra 96/96; 34 paired improvements, zero regressions,
zero runtime/engine/stage errors.** All final cases used one model call per answer
in both modes; ultra's deterministic checks required **zero additional model calls**.
This removes the earlier 39-call ultra total for eight cases (versus eight off calls).

Do not read that as a guarantee of faster wall-clock time: final 0.5B original-corpus
medians were 0.888s off and 1.063s ultra. Other matrix medians were close. Measured
median contract-verification stages were 0.045–0.075ms; independent draft-call timings
and shared CI CPU/load vary. There is no universal speed claim or latency threshold.

- [All final answers, initial drafts and traces](audits/ultron-quality/final/)
- [Retained first-attempt failures](audits/ultron-quality/attempt-1/)
- [Machine-readable aggregate and commit provenance](audits/ultron-quality-validation.json)

## Regression validation

Local combined suite, with actual Qt, actual Chromium and cryptography enabled:
**776 tests, 771 passed, 5 skipped, 68.240s**. There are **29 new test methods**,
including generated operands/lists/labels/inventory fixtures. Ruff and Mypy (93
modules) pass. The five skips remain optional PDF extraction, the separate two-model
namespace/offline acceptance, and three Windows shell cases covered by native CI.
**All 15 final platform CI jobs passed**, including Python 3.11–3.14 on
Windows/Linux, Windows Qt, actual Chromium and hardening. The separate Windows
launcher job also passed. [Final platform CI](https://github.com/authorsauravkushwaha/ai_automation/actions/runs/46174774014)
and [launcher CI](https://github.com/authorsauravkushwaha/ai_automation/actions/runs/46174773991)
are recorded in the aggregate with commit/job provenance.

## What changed

- **Adaptive short-answer path.** Explicit integer, year, YES/NO and short-value
  formats no longer trigger a full recon/critique/rewrite/second-opinion loop merely
  because the correct answer is short or shares few words with the question.
- **Independent verification where possible.** Fully matched, bounded grammars
  support arithmetic, distinct literal/integer lists, explicit record fields,
  year declarations, strict comparison graphs and simple inventory updates.
  They compute from the supplied operands/premises—not corpus IDs or answer keys.
- **One format repair at most.** For unsupported facts with a malformed answer,
  the engine may make one small model call. A numeric format repair cannot introduce
  a number absent from both the draft and request. That constraint does not prove
  the selected number is correct.
- **Preserve uncertainty.** A model revision cannot replace an abstention with
  an unsupported assertion. An independently computed answer can supersede a draft
  only inside a recognized grammar.
- **No mandatory ultra rewrite.** General prose is revised only for concrete
  non-polish findings or safety risks. Low keyword overlap alone no longer causes
  a second-opinion call. A disagreeing second opinion is not treated as evidence
  that it is right.
- **Truth versus format is explicit.** A syntactically valid answer is marked
  `unknown` confidence with `output format only; factual accuracy unverified`.
  Verified arithmetic and extraction record their distinct verification basis.
  A correct extraction means faithful reading of supplied data, not proof that
  the supplied data is true. `require_min_confidence` still refuses unverified answers.
- **Quality failures fail CI.** The harness records initial drafts, final answers,
  model digests, corpus hashes, paired improvements/regressions, latency, usage and
  contained stage errors. Runtime success alone is no longer enough for a green job.

## Boundaries of deterministic support

`hinata/core/answer_contracts.py` is intentionally not a universal language parser.
Unsupported syntax falls back to model behavior and is not labeled verified.

- Arithmetic uses a whitelisted AST, never Python `eval`/`exec`: integer literals
  up to 12 digits, an expression up to 256 characters/64 AST nodes, intermediate
  magnitudes bounded by 10^24, and exact integer division only. No powers, names,
  calls, floats or arbitrary code.
- Literal lists have bounded item counts/lengths and case-sensitive NFC strings;
  explicit numeric lists compare integer values. Semantic categories, quoted CSV,
  fractions and ambiguous qualifiers are not inferred.
- Record extraction requires a delimited record and exactly one matching field.
  Instructions inside the record are data; duplicate/missing fields are ambiguous.
- Year extraction recognizes explicit positive/negative declarations in supported
  English/Bengali forms with matching requested labels. It does not solve arbitrary
  historical questions or general multilingual language understanding.
- Comparison graphs require explicit strict age/height premises and a uniquely
  provable extreme; cycles, ties and disconnected ambiguity are rejected.
- Inventory arithmetic requires an explicit initial/remove/add grammar and matching
  item labels. Numeric literals and English words through ninety-nine are supported;
  impossible removals, unit changes and additional qualifiers are rejected.

These are bounded capabilities, not a claim that a 0.5B model learned arithmetic,
resisted arbitrary injection or acquired reliable general reasoning. Unsupported
valid-looking answers can still be wrong. Additional reasoning is not uniformly
faster or more accurate on open-ended tasks.

## Evaluation design and retained failures

The original eight-case corpus is unchanged. A second 16-case corpus was authored
before the first new runtime evaluation, including nested arithmetic, relational
reasoning and a word problem outside the initial supported grammar. Both corpora
run with the same Qwen2.5 0.5B and 1.5B Q4_K_M models, temperature zero, CPU Ollama
0.40.19, two repeats and counterbalanced off/ultra order.

Thresholds were specified before execution: **100% ultra exact matches on the
original corpus, at least 90% on the expanded corpus, and zero paired regressions**
against off on both. They were not lowered after failures.

The first implementation passed the original small-model cases but failed three
other jobs. All four reports—including failed answers—are preserved under
`audits/ultron-quality/attempt-1/`. Those failures informed the expanded bounded
verifiers. Therefore the expanded corpus is now a **development regression suite,
not an untouched, independently blinded benchmark**. Randomized unit fixtures test
new operands, lists, labels and inventory counts, plus ambiguity, injection, invalid
syntax, cancellation and budget boundaries. They prove behavior for those grammars,
not broad model accuracy.

The original 5/8 ultra versus 6/8 off result remains in
[audits/ultron-real-model-validation.json](audits/ultron-real-model-validation.json).
It is historical, not erased or relabeled as a successful quality result.

## Reproduce

Prepare the model separately, then run against the existing local Ollama service:

```sh
python scripts/evaluate_ultron_local.py \
  --model qwen2.5:0.5b-instruct-q4_K_M \
  --corpus evals/ultron-local-v1.json --repeat 2 \
  --max-regressions 0 --min-ultra-accuracy 1.0

python scripts/evaluate_ultron_local.py \
  --model qwen2.5:0.5b-instruct-q4_K_M \
  --corpus evals/ultron-transfer-v1.json --repeat 2 \
  --max-regressions 0 --min-ultra-accuracy 0.9
```

Use a distinct `--output` per run to retain both reports. The evaluator never
starts Ollama, downloads a model, grants tool access or uses private user data.
CI preparation explicitly downloads versioned, checksum-verified runtime assets
and the selected models before evaluation. CPU speed/load and model changes may
alter results. These small repeated fixtures do not measure general task success,
physical hardware performance, energy consumption or model RSS.
