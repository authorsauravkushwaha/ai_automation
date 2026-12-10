# Adoption, current weaknesses, and evidence review

**Assessment date:** 2026-12-10 UTC  
**Checkout:** `arena/3c04b232-ai-automation`, based on `bace4e4`; includes uncommitted candidate changes.  
**Purpose:** answer what can be established about adoption, reconcile stale audits, and separate verified repairs from open release risks.

## Bottom line: “unused by everyone” is not established

The public GitHub repository currently shows **0 stars, 0 forks, 0 watchers/subscribers, 0 open issues, no listed releases, no topics, and no homepage**. It was created on 2026-09-30 and last pushed on 2026-12-08. These are weak public-discovery and engagement signals, not a user-count measurement. GitHub's clone/view traffic endpoints returned **403 Resource not accessible by integration**, so unique visitors and clones are unknown. Private clones, direct downloads, and users who do not interact with GitHub are also unobserved. It would be inaccurate to say the repository is used by nobody or to claim a cause from these counters.

The strongest defensible statement is: **there is no visible public engagement in the repository counters available to this review; actual usage is unknown.**

## Historical audits are not a current “top 100”

`WEAKNESS_AUDIT.md`, `WEAKNESS_AUDIT_ROUND_2.md`, `AGENTIC_AI_AUDIT.md`, `CAPABILITY_CATALOGUE_AUDIT.md`, `JARVIS_GAP_REGISTER.md`, and the 2026-11-27 Ultron register were written against different branches, base commits, or working trees. Their 100-row counts and “fixed” labels describe those snapshots; carrying them forward as 100 current defects would be misleading.

The Ultron probe harness now has corrected expectations and was rerun against this candidate: **36 probes, 0 reproduced, 36 not reproduced, 0 inconclusive**. The scheduler probe now observes tool dispatch rather than mocked request entry, and expected validation refusals are recorded as safe outcomes. This is useful targeted regression evidence, **not** a fresh verification of every historical finding, a security certification, or proof that all 100 entries are closed. The other audit registers are now labelled historical and linked here.

### Current evidence-based priority register

These are the most consequential *current limitations or validation gaps supported by code, tests, or repository metadata*. They are prioritized by user/security impact, not presented as 100 newly reproduced bugs.

| Priority | Current weakness / barrier | Evidence and honest status |
|---|---|---|
| P0 | Workspace test/build commands are not a filesystem sandbox. | The runner applies resource limits and, on supported Linux, a network namespace. It executes as the current user; readable host files remain accessible. On fallback platforms, the Python socket guard does not stop native/DNS egress. This limitation is now reported in runtime results and security docs, but **the OS isolation gap remains open**. Do not run untrusted projects without a separate OS sandbox. |
| P0 | Windows candidate validation is incomplete. | Base-commit CI run [46701054313](https://github.com/authorsauravkushwaha/ai_automation/actions/runs/46701054313) failed quality and Windows core jobs. Retrieved Windows annotations show `PermissionError: [WinError 32]` deleting `data/logs/hinata.log` during `TemporaryDirectory` cleanup in `AgentRuntimeV2IntegrationTests`. Cleanup now closes the assistant before deleting its temporary directory. The latest local suite passes, but **this change has not yet been confirmed by a new Windows CI run**. |
| P1 | General model quality is not established by the repository's small evals. | The latest recorded real-model report is tied to earlier commits. `ULTRON_QUALITY.md` reports 96/96 exact matches on a 24-case *development* corpus after deterministic grammar-specific verification; it explicitly says this is not a general benchmark. The earlier eight-case run recorded off 6/8 vs ultra 5/8. No new real-model run was performed against this checkout: this environment has no Ollama CLI and `127.0.0.1:11434` refused a connection. Current general reasoning, multilingual robustness, and hardware latency therefore remain unverified. |
| P1 | No independent security review or comprehensive OS containment. | README and `SECURITY.md` identify HINATA as alpha and describe the runner limits. No external audit result is present. A passing unit suite cannot close this gap. |
| P1 | Local data privacy has a default caveat. | Conversation/memory SQLite is not encrypted by default; encrypted storage is optional and setup-dependent. This is documented but can deter privacy-sensitive users. |
| P1 | The product surface is broad relative to proof of reliability. | The tree has about 40,000 Python LOC across 101 modules; README is 791 lines and advertises desktop, web, memory, web automation, coding, speech, and agent workflows. Tests cover many paths, but breadth raises setup, support, and trust costs. This is a product/maintainability concern, not a measured defect count. |
| P2 | First-run convenience is limited by model/runtime preparation. | There is a no-model smoke test and a Windows ZIP/start flow, which are real strengths. Desktop/model features still require setup, downloads, a compatible local model, and target-machine checks; model weights and voice assets are not bundled. There is no published GitHub release/binary in the repository metadata. |
| P2 | Optional dependency reproducibility is partial. | A hash-locked common Linux CPython 3.11 optional profile and direct version constraints were added. The lock intentionally excludes Windows-only audio, image/speaker extras, and `hnswlib`; there is not one cross-platform lock for every optional profile. |
| P2 | Discoverability and product focus are weak signals, not proven causes. | No GitHub topics, homepage, or release is listed, and public counters are zero. A broad “offline-first Windows assistant” with multiple JARVIS/Ultron concepts may make the primary user/value unclear; this is a hypothesis to test with users, not a conclusion from analytics. |

## Changes made in this candidate

- **Patch integrity:** multi-file changes are fully preflighted and staged before replacement; apply/revert validate pre/post-image hashes and file modes, refuse drift, and attempt compensation on partial failure. Regression tests cover partial failure, drift, rollback, and mode preservation. Each replacement is atomic; a multi-file transaction still relies on compensating rollback rather than one filesystem-wide atomic primitive.
- **Workspace path policy:** a source review reproduced that an in-workspace symlink alias was followed despite the resolver's rejection message. The resolver now rejects symlinks/junctions at each path component and parent-traversal segments; regression coverage exercises file aliases, directory aliases, and `..` traversal. This is not protection against a hostile process racing filesystem changes.
- **Sandbox truthfulness:** verification output now separates resource controls, Python socket guard, Linux OS network isolation, and filesystem access. Native-child probes demonstrate the fallback limitation. README, tool descriptions, and security docs no longer promise network-disabled or filesystem-isolated execution where those guarantees do not exist.
- **Browser UI exposure:** non-loopback binds and wildcard Host entries are refused; client workers and socket deadlines are bounded. Documentation says the session token is not user authentication and remote use needs an authenticated reverse proxy.
- **Iterative-agent input handling:** model decisions now require a bounded JSON object, supported status, exact action shape, specialist tool allowlist, bounded strict-JSON arguments, and valid text/list sizes before dispatch. A specialist may return `COMPLETE` after its tool budget is exhausted. Plan confirmation is forwarded through the assistant wrapper; evidence records trust provenance.
- **Windows test cleanup:** the agent-runtime fixture now closes its assistant (including its log handler) before deleting the temporary data directory, targeting the observed Windows file-lock failure.
- **Flaky release-signature assertion:** one full-suite rerun exposed a randomized test that sometimes replaced a public-key prefix with the same `A` it already had. The test now always changes the key and asserts the mutation before verifying rejection.
- **Dependencies and CI:** added direct pins and a hash-locked Linux optional profile, tested its dependency graph locally, and pinned GitHub Actions to verified v7 commit SHAs.
- **Audit hygiene:** historical audit headers and the README now distinguish old branch snapshots from current results; the current 36-probe run is reproducible with `python scripts/audit_ultron_weaknesses.py`.

## Validation on this checkout

- `python scripts/run_tests.py`: **882 tests ran, 70 skipped, no failures** (812 passed, 70 skipped).
- `ruff check hinata tests scripts`: passed.
- `mypy hinata`: passed with no issues in 101 source files.
- `python scripts/audit_ultron_weaknesses.py`: 36/36 not reproduced; 0 inconclusive.
- These are Linux/local-code checks. They do not prove Windows hardware behavior, general model quality, complete sandboxing, or real-world adoption. Windows CI still needs a rerun after the cleanup change.

## Why adoption may be low — hypotheses to test

The evidence does not identify a cause. These are plausible barriers suggested by the product and repository state:

1. **No obvious trust shortcut:** alpha status, no external security review, a disclosed shared-filesystem runner, and local-model quality limits make cautious users wait.
2. **Hard to evaluate quickly:** there is no listed release or short public demo; downloading the ZIP still leads to a local setup/model process. The no-model path is helpful but does not demonstrate the model-backed product.
3. **Unclear “first win”:** many capability families are promoted at once. A new visitor may not know which single outcome is best or how it compares to alternatives.
4. **Hardware/setup uncertainty:** local inference, speech models, optional packages, and Windows-specific behavior vary by machine. The roadmap correctly leaves target-device validation open.
5. **Low discoverability:** empty topics/homepage/releases and no visible community issues reduce search and social proof. No traffic data is available to quantify this.

These are hypotheses, not a claim that any one caused low engagement. Validate them with a small set of target users and a measured first-run test before investing in more features.

## Recommended next steps

1. **Close the highest trust gap:** either run code verification inside a separately enforced OS sandbox with restricted filesystem access, or keep the current prominent “trusted workspaces only” warning and require explicit user confirmation before running unfamiliar code. Do not market the current fallback as a secure sandbox.
2. **Get a fresh CI signal:** rerun the full Windows/Linux workflow on this candidate and inspect any remaining annotations; in particular verify the log-handle cleanup on Windows 3.11–3.14.
3. **Publish a reproducible model-quality report for the current candidate:** run both existing corpora with a pinned installed model, retain corpus/model hashes and all misses, and keep the result labelled as a small regression evaluation—not “best AI” or general intelligence.
4. **Reduce the evaluation cost for users:** produce a 60–90 second demo and a short first-win quickstart for one primary audience; keep the 791-line reference material in detailed docs.
5. **Improve public discovery:** add a concise project tagline, chosen GitHub topics, screenshots, and a versioned release/install artifact only after a clean Windows acceptance run. Avoid adding invasive default telemetry; use opt-in feedback instead.
6. **Check adoption rather than guessing:** with consent, ask 5–10 target users to install, complete one task, and explain where they hesitate. Use repository Insights or another privacy-respecting, access-controlled source for visits/download trends when available.

### Reproduce the checks

```bash
python scripts/run_tests.py
ruff check hinata tests scripts
mypy hinata
python scripts/audit_ultron_weaknesses.py
```

To evaluate an already-installed Ollama model without automatic model downloads or service startup:

```bash
python scripts/evaluate_ultron_local.py \
  --model qwen2.5:0.5b-instruct-q4_K_M \
  --corpus evals/ultron-local-v1.json --repeat 2 \
  --max-regressions 0 --min-ultra-accuracy 1.0
```

The corpus is a development regression set with bounded, exact-answer rubrics. It is not a substitute for blind, representative user tasks.
