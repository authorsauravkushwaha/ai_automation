# HINATA agentic capability report (December 2026)

Companion to [U001_U100_STATUS.md](U001_U100_STATUS.md) and
[JARVIS_GAP_REGISTER.md](JARVIS_GAP_REGISTER.md). Every claim below is tied to
code and tests; where a capability is bounded or unvalidated on this machine,
that is stated instead of implied. A class name, UI button, configuration flag
or documentation sentence is not treated as evidence.

**Validation environment:** Linux, Python 3.11.2, 917-test portable suite
(0 failures, 14 skipped with Qt headless / 69 without), ruff/mypy clean.
The real-model acceptance path and the low-memory hardware benchmark were
**executed** in this environment (real TinyLlama model; reports in
`docs/audits/`). Only the Windows-only *execution* of the isolation and
hardware acceptance scripts remains **NOT_RUN** here; both scripts are
preflight-verified by `scripts/verify_windows_scripts.py` (real PowerShell
grammar) and each is closable with a single documented command on the target
machine (see `docs/OFFLINE_ISOLATION.md`, "Target-machine acceptance").

## Capability inventory

| Capability | Status | Evidence | Boundary / honest limitation |
|---|---|---|---|
| **Objective understanding** | Implemented, tested | `core/planner.py understand_request/build_contract`: typed contract (objective, exclusions, numeric constraints, typed acceptance criteria) persisted with the task | Heuristic + local-model extraction; no guarantee of complete requirement capture — clarification questions are conservative, not a full interactive dialogue |
| **Clarification** | Implemented, tested | Missing-essential-information questions returned to the caller before plan confirmation | Not a continuously interactive dialogue |
| **Planning** | Implemented, tested | Validated dependency DAGs (≤32 steps), topological waves, branch conditions, per-node timeouts | Plan is a proposal; execution authority stays with the permission manager |
| **Task decomposition** | Implemented, tested | Compound parsing with aggregate 4000-char bound, parallel-safe tool sets, parent-shared budgets via `CURRENT_BUDGET` | Only read-only parallel-safe compound sets execute concurrently |
| **Tool execution** | Implemented, tested | 107 manifest tools, per-tool validator schemas, central permission dispatch, per-tool deadlines (`_bounded_tool`), idempotency ledger with atomic effect claims, in-flight duplicate guard | Tool success ≠ objective success (see verification) |
| **Delegation** | Implemented, tested | `AgentRegistry.delegate_subtask` / `delegate_iterative_subtask`: scope manifests, depth/cycle limits, resource locks, per-agent budgets, message bus, persisted iterations | Single-process coordinator, not a distributed team |
| **Multi-iteration execution** | Implemented, tested | Iterative specialist loop: PROPOSE_ACTIONS → central authorization → observation → reviewer handoff → REVIEW_REJECTED → repair; persisted `agent_assignment_iterations`; duplicate-failed-action non-retry | Repair quality bounded by the configured local model |
| **Observation** | Implemented, tested | Every launched step gets a durable observation/effect state (SUCCEEDED / FAILED / UNKNOWN_OUTCOME) before failure handling stops the parent | Unknown outcomes are parked, never guessed |
| **Independent verification** | Implemented, tested | `ReviewAgent` per-tool evidence contracts (digests, manifests, patch before/after, test transcripts, release signatures); `ObjectiveAcceptanceEngine` typed criteria with conservative model critique that can only downgrade; reviewer rejection feeds corrective iterations | Generic objectives without typed criteria remain human-review territory; uncovered tools report `unknown` |
| **Memory** | Implemented, tested | Categorized SQLite memory, secret blocking, contradiction handling, corpus-wide lexical + semantic retrieval, reflections, full-scope erasure | No OCR for scanned PDFs; large-corpus benchmarking open |
| **Durable recovery** | Implemented, tested | Startup lease sweep, interrupted-task parking, schedule-attempt reconciliation (`recover_interrupted_attempts`, `reconcile_unknown_attempt`), drift-checked pre/post-image compensation for declared reversible effects, resume of verified plan remainders | Compensation covers only declared reversible local file/folder/workspace operations; unknown outcomes require manual reconciliation — never replay |
| **Error correction** | Implemented, tested | Replanning under `max_replans` (0..5, zero honored) with actual observations; bounded one-shot repair in thinking; project-factory iterate/repair rounds with reverification | Bounded iteration counts; convergence not guaranteed |
| **Budget enforcement** | Implemented, tested | One `BudgetTracker` per request shared across model calls, tool calls, iterations, replans and thinking; compound children inherit via ContextVar; scheduled jobs carry stored budgets; machine-wide concurrency limiter | Memory cap is a declared budget, not an OS rlimit on the host process |
| **Permission enforcement** | Implemented, tested | Central `PermissionManager` with argument-aware decisions, ContextVar authorization (no shared depth), PIN/confirmation tiers, lockdown/commander overrides, fail-closed direct dispatch | Single-owner local trust model; cross-process DB sharing is out of the documented threat model |
| **Proactive scheduling** | Implemented, tested | Bounded schedules (max_runs, expiry, budgets), offline parking, fixed-delay recurrence, deadline supervision, unknown-outcome reconciliation, owner renewal (U026), filesystem watch triggers (explicitly enabled) | Foreground `--watch` or owner-installed OS integration required for always-on; no silent service install |
| **Software project completion** | Implemented, tested (bounded) | Project Factory: iterative build/test/repair rounds, polyglot structural checks, reproducible tar + CycloneDX SBOM + Ed25519 provenance, independent verification, gated local or pinned-SSH staging with digest verification, atomic activation, conditional rollback | Initial generation is scaffold/template-based; arbitrary-language compiler coverage and guaranteed repair quality are not provided; public registries/deployment remain owner-approved |
| **Evidence-backed reporting** | Implemented, tested | Outcomes reported as SUCCESS / PARTIAL / FAILED / BLOCKED / UNKNOWN_OUTCOME with checks, task timelines, audit-chain integrity, signed audit checkpoints, and the runtime observability snapshot surfaced in CLI/Web/Control Center | Snapshots are bounded, not a live event stream; no distributed alerting |

## Cross-cutting guarantees (regression-tested)

1. **No self-authorization.** Generated plans never grant permissions; every
   consequential action passes the central permission manager with argument
   context. U043/U044 probes fixed; `test_dispatch_authorization.py`.
2. **No false success.** Tool success is never reported as objective success;
   unverified objectives return `verification_required`. Pinned in
   `test_runtime_v2_regressions.py` and the reviewer suite.
3. **No blind replay.** Unknown outcomes (crashed runs, timed-out tools,
   uncertain schedules) are parked and require owner reconciliation or
   renewal; idempotency claims are CAS-protected.
4. **No budget escape.** Delegation creates child budgets that can only shrink
   the parent allocation; the parent's tracker is shared, never reset.
5. **Truthful status surfaces.** Requested / persisted / effective settings,
   model readiness (configured vs probed-ready), isolation backend and
   submission evidence are reported as distinct states.

## What is NOT claimed

- General-purpose autonomy: HINATA executes bounded, owner-scoped objectives
  with durable state — not unrestricted goal pursuit.
- Multi-model independent intelligence: roles may resolve to the same local
  model; per-pass model identity is recorded and correlated-role warnings are
  surfaced, and diversity is not promised.
- OS-level isolation: on Linux, every HINATA-supervised child process runs in a
  fresh user + network namespace, proven with a native (non-Python) child whose
  public and loopback connects the kernel refuses (`tests/test_os_network_boundary.py`).
  Non-supervised processes (the app itself, separately installed Ollama) are NOT
  OS-isolated by design, and hosts without `unshare` fall back to the Python
  socket guard with honest reporting. Windows OS-level acceptance is one-command
  scripted but NOT_RUN here. Nothing claims an OS-wide firewall.
- Physical / Windows hardware: microphone, speaker, display, and Windows UI
  Automation are one-command target-machine acceptance items
  (`scripts/hardware_acceptance.ps1`, `scripts/windows_isolation_acceptance.ps1`)
  and are NOT_RUN here (no Windows, no audio/display hardware).
- Real-model quality: a real-model acceptance run **was executed** in this
  sandbox — TinyLlama 1.1B Chat IQ2_XXS served loopback by
  `scripts/local_gguf_server.py`, driven through HINATA's `openai_compatible`
  provider (off 0/8, ultra 5/8, verdict **FAIL** vs the 0.75 gate — an honest
  result for a 2-bit model, not a quality pass). No production-model quality
  claim is made; a PASS requires a stronger preloaded model on the target.

## Classification (evidence-based)

On the scale defined by the transformation mandate:

- ~~AI Assistant~~ — exceeded: persistent planning, delegation, verification and recovery exist and are tested.
- ~~Bounded Agentic AI System~~ — **this is the current classification**: bounded, persistent, observable agentic execution with central authorization, budgets, independent verification and durable recovery — all regression-tested on the portable core.
- ~~Reliable Autonomous Agent for Defined Workflows~~ — partially supported for the declared low-risk offline workflow (safe tools auto-run under `LOW_RISK_AUTONOMY`; everything consequential pauses for the owner), but "reliable" would require the target-hardware, real-model and multi-instance validations that are NOT_RUN here.
- ~~General-Purpose Autonomous Agent~~ — not claimed and not supported.

**Classification: Bounded Agentic AI System**, with a documented path toward
the next tier conditional on the NOT_RUN validations (Windows target
acceptance, real-model quality benchmarks on the owner's hardware, and
multi-instance scheduling guarantees).
