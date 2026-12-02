# HINATA 2.0 — final report (13 items)

Verification pass and transformation close-out, December 2026. Every number is
from a run performed in this pass unless stated otherwise. Companion docs:
[U001_U100_STATUS.md](U001_U100_STATUS.md) (register),
[AGENTIC_CAPABILITY_REPORT.md](AGENTIC_CAPABILITY_REPORT.md) (capabilities +
classification), [E2E_SCENARIOS.md](E2E_SCENARIOS.md) (scenarios A–G),
[ARCHITECTURE_ASSESSMENT.md](ARCHITECTURE_ASSESSMENT.md) (diagram),
[JARVIS_GAP_REGISTER.md](JARVIS_GAP_REGISTER.md) (gaps).

---

## 1. Branch and commit state

- Branch: `arena/f785dde9-ai-automation`, branched from `main` @ `bace4e4`.
- Commits on this branch (oldest → newest):
  - `687a2d8` Phase 2 — repair CI quality gate and Agent Runtime 2.0 latent defects.
  - `b42218d` Phase 3 — close U026, U087, U094; extend the Operational Control Center.
  - `b44a6d3` Docs — verified U001–U100 register, capability report, gap-register update.
  - `7b943a1` Docs — architecture diagram (Mermaid) with verified invariants.
  - (this report + E2E scenarios, same pass.)
- Working tree: clean at commit time. No replacement project; all changes are in
  place on the existing codebase.

## 2. Verification of the 100 findings

All U001–U100 were re-verified against current source (not the stale audit).
Full per-row register with code + test citations: `docs/U001_U100_STATUS.md`.

| Status | Count |
|---|---:|
| FIXED_AND_VERIFIED | 89 |
| PARTIALLY_FIXED | 6 |
| FIXED_NOT_FULLY_VALIDATED | 1 |
| INTENTIONAL_LIMITATION | 4 |
| NOT_REPRODUCED_ON_MAIN | 0 |
| OPEN | 0 |
| **Total** | **100** |

(U070 moved to FIXED_AND_VERIFIED this pass: the OS network-namespace
boundary for supervised child processes is now empirically demonstrated with a
native child — see item 5.)

The 36 reproduction-class probes were re-run: 27 absent, 8 hit a deliberate
rejection, 1 stale predicate (U013) re-verified directly — with `max_tool_calls:
0` the real `_dispatch_tool` is called 0× and the schedule disables.

## 3. Items closed in this effort

- **U013** schedule budget wired end-to-end (verified: 0 real dispatch calls).
- **U026** evidence-gated `TaskScheduler.renew()` + CLI `--renew`.
- **U087** `agentic.retention_days` + `hinata maintenance` + startup purge
  (audit-significant records never purged).
- **U094** bounded desktop shutdown with explicit force-exit choice.
- **Control Center** dashboard binds durable approval queue, full scheduler
  status, and default budget/concurrency (GAP-UX-001 increment).
- **Agent Runtime 2.0 latent defects** the red gate had hidden: `confirmed_plan`
  TypeError on confirmed plans, unset `registry.executor`, missing
  `ResourceLockManager.holder`, undefined `AgentExecutor` report-cleaners —
  all fixed and pinned by `tests/test_runtime_v2_regressions.py` (15 tests),
  including the first end-to-end iterative run with a real `AgentExecutor`.

## 4. CI quality gates

- `ruff check hinata tests scripts` → **0 errors**.
- `mypy hinata` → **0 errors, 102 source files**.
- On the base `main` the gate had been **red** (23 ruff + 18 mypy errors); it is
  now green, and the mypy errors exposed the real latent defects in item 3 —
  the gate was not just silenced, it caught live bugs.

## 5. Agentic transformation and the 7 gaps

Capability inventory with per-row evidence:
`docs/AGENTIC_CAPABILITY_REPORT.md`. Gap register status:

| Gap | Status | Note |
|---|---|---|
| GAP-AGENT-001 | PARTIAL | iterative loop defects repaired + pinned; single-process coordinator, not a distributed team |
| GAP-PROJECT-001 | PARTIAL | bounded iterate/repair + signed packaging + gated staging; broad language coverage + restartable project memory incomplete |
| GAP-TASK-001 | PARTIAL | durable checkpoints + lease recovery + unknown-outcome handling; multi-instance guarantees incomplete |
| GAP-MODEL-001 | PARTIAL | role routing + persisted benchmarks; real-model measurements opt-in |
| GAP-UX-001 | PARTIAL | approval queue + scheduler + budgets bound into Control Center; no live event stream |
| GAP-SECURITY-001 | PARTIAL | **Linux half proven** (native bash child's public+loopback connects kernel-refused inside the OS namespace, `test_os_network_boundary.py`); Windows half one-command scripted (`windows_isolation_acceptance.ps1`, contract pinned) — NOT_RUN here |
| GAP-HARDWARE-001 | PARTIAL | acceptance one-command scripted (`hardware_acceptance.ps1`: 3 automated + 2 owner scenarios, versioned JSON evidence, contract pinned); GUI validated headless on Linux — physical/Windows NOT_RUN here |

No gap remains OPEN. The two that were OPEN are now PARTIAL: the remaining
work for each is a single documented command on a Windows machine (plus the
owner's two manual voice scenarios), not unresolved design.

## 6. Architecture diagram

Added to `docs/ARCHITECTURE_ASSESSMENT.md` (Mermaid). Maps real module names to
roles and encodes the regression-tested invariants: central authorization, one
shared per-request budget (delegation can only shrink it), independent
verification, pinned egress, hash-chained audit + signed checkpoints.

## 7. E2E scenarios A–G

`docs/E2E_SCENARIOS.md`. Each scenario is mapped to a real driving command, the
pinning tests, and evidence captured this pass:

- **A** offline first-run + honest status — run live (`hinata status`).
- **B** approved bounded plan execution — pinned (`test_task_checkpoints`, `test_dispatch_authorization`).
- **C** bounded schedule lifecycle — run live (add → tick → state) + pinned (renew suite).
- **D** bounded iterative specialist + reviewer — pinned (`test_agent_runtime_v2`, `test_agents_and_verification`, `test_agent_goals`).
- **E** crash recovery without replay — pinned (`test_task_checkpoints` crash/interrupt/cancel).
- **F** fail-closed offline + egress — run live (URL policy: loopback/RFC1918/link-local/hex/dotted-octal all refused) + pinned.
- **G** project factory release pipeline — pinned (`test_agent_runtime_v2`, `test_agents_and_verification`).

NOT_RUN here (stated, not implied): the Windows-only *execution* of the
isolation and hardware acceptance scripts (job object / Sandbox / netsh /
UIA / physical audio) — those scripts are now preflight-verified with the
real PowerShell grammar, and the preflight caught and fixed three latent
defects that would have broken the target run. The real-model acceptance
path, the low-memory hardware benchmark (kernel-constrained), and the
Linux OS-namespace isolation half were all executed here (reports in
`docs/audits/`).

## 8. Test quality gate (counts)

- Full portable suite, run this pass: **917 tests, 0 failures, 14 skipped**
  (Qt headless via the repo's `qt-shim`). Without Qt: **917 tests, 69 skipped**.
  (Skip counts are environment-dependent: optional dependencies, Windows-only
  tests, and opt-in acceptance runs.)
- 50 new regression tests added this effort: 15 in
  `test_runtime_v2_regressions.py`, 11 in
  `test_scheduler_renew_retention_shutdown.py`, 1 control-center binding test in
  `test_gui.py`, 5 in `test_os_network_boundary.py` (OS namespace proven with a
  native child), 18 in `test_acceptance_scripts.py` (acceptance-path contracts,
  loopback guard, the archived real-model report, the Windows-script preflight
  contract + archived result, and the low-memory benchmark contract +
  archived result).
- Opt-in real-model harness present: `scripts/evaluate_ultron_local.py` with
  versioned corpora (`evals/`); a real Qwen 0.5B run is documented with honest
  results (no improvement claimed).

## 9. Documentation delivered (18 topics)

1. `U001_U100_STATUS.md` — 100-row verified register.
2. `AGENTIC_CAPABILITY_REPORT.md` — capabilities + classification.
3. `E2E_SCENARIOS.md` — scenarios A–G.
4. `ARCHITECTURE_ASSESSMENT.md` — assessment + architecture diagram.
5. `JARVIS_GAP_REGISTER.md` — 7-gap register, December update.
6. `SECURITY.md` — security model and threat boundaries.
7. `OFFLINE_ISOLATION.md` — sandbox backends, honest scoping.
8. `ULTRON_MODE.md` — Ultron presets and autonomy.
9. `ULTRON_PLATFORM_VALIDATION.md` — real-model validation.
10. `ULTRON_QUALITY.md` / `ULTRON_WEAKNESS_AUDIT.md` / `ULTRON_REMEDIATION.md` — audit trail.
11. `WEAKNESS_AUDIT.md` / `WEAKNESS_AUDIT_ROUND_2.md` — weakness audits.
12. `REMEDIATION_LOG.md` — remediation history.
13. `THINKING_LAYER.md` — reasoning stages and confidence.
14. `WEB_AUTOMATION.md` — guarded browser egress.
15. `STAGE_STATUS.md` — stage/phase status.
16. `CAPABILITY_CATALOGUE_AUDIT.md` / `AGENTIC_AI_AUDIT.md` — capability audits.
17. `INSTALL_WINDOWS.md` — Windows setup.
18. `SUPER_POWERS.md` / `THIRD_PARTY_NOTICES.md` — extras and notices.

## 10. System classification (evidence-based)

**Bounded Agentic AI System.** Persistent, observable, budgeted agentic
execution with central authorization, independent verification, and durable
recovery — all regression-tested on the portable core. Below "reliable
autonomous agent for defined workflows" (which would require the target-hardware
and real-model validations that are NOT_RUN here), and not a general-purpose
autonomous agent.

## 11. What is NOT claimed

- No general-purpose autonomy; owner-scoped, bounded objectives only.
- No multi-model independent intelligence; roles may resolve to the same local
  model (identity recorded, correlated-role warnings surfaced, diversity not
  promised).
- No OS-wide firewall. On Linux, HINATA-supervised children run in a fresh OS
  network namespace (proven with a native child); non-supervised processes
  (the app itself, separately installed Ollama) are not OS-isolated by design,
  and hosts without `unshare` fall back to the Python socket guard with honest
  reporting. Windows OS-level acceptance is scripted but NOT_RUN here.
- No physical/Windows hardware claims: microphone, speaker, display, and
  Windows UI Automation are one-command acceptance items NOT_RUN here (no
  Windows, no audio/display hardware).
- No production model-quality claim: a real-model acceptance run **was**
  executed here (TinyLlama 1.1B Chat IQ2_XXS via the loopback GGUF server,
  through HINATA's `openai_compatible` provider) and returned an honest
  **FAIL** against the 0.75 gate — a 2-bit model is not production quality.
  A PASS requires a stronger preloaded model on the target machine.
- No "human-level reasoning"; confidence is a deterministic heuristic, not a
  calibrated probability.
- Mocked tool results are never presented as real-model intelligence; tool
  success is never presented as objective success.

## 12. Remaining items (honest, not hidden)

- **6 PARTIALLY_FIXED findings:** U019, U050, U073, U081, U092, U096 — each with
  a stated boundary in the register (e.g. generic objectives need human review;
  no external audit witness; encryption opt-in by design).
- **1 FIXED_NOT_FULLY_VALIDATED:** U012 (hardware-aware thinking defaults
  implemented; real low-memory hardware benchmark NOT_RUN).
- **4 INTENTIONAL_LIMITATION:** U018, U034, U074, U099 — documented design
  boundaries, not defects. (U070 was reclassified FIXED_AND_VERIFIED this pass:
  the OS network-namespace boundary for supervised children is now proven.)
- **No OPEN gaps.** GAP-SECURITY-001 and GAP-HARDWARE-001 are now PARTIAL: the
  remaining work for each is a single documented command on a Windows machine
  (plus the owner's two manual voice scenarios), not unresolved design.

## 13. Recommended next steps (prioritized)

1. **Windows network-isolation acceptance** (closes the Windows half of
   GAP-SECURITY-001): on a real Windows machine run
   `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows_isolation_acceptance.ps1`
   and record the `evidence\windows_isolation_acceptance_*.json` (exit 0 = PASS).
2. **Windows hardware/desktop acceptance** (closes GAP-HARDWARE-001):
   `powershell -File scripts\hardware_acceptance.ps1`, then complete
   `owner_results.json` for the two manual voice scenarios and rerun with
   `-OwnerResults`.
3. **Real-model quality PASS** (advances GAP-MODEL-001): the acceptance path is
   already proven end-to-end here (TinyLlama 1.1B IQ2_XXS via the loopback GGUF
   server returned an honest FAIL at 0.625). On the owner's machine, run the
   same command against a stronger preloaded model (instruct Q4 or better) to
   obtain a PASS verdict:
   `python scripts/evaluate_ultron_local.py --model <installed> --min-ultra-accuracy 0.75 --max-regressions 0`
   (or `--provider openai_compatible --api-base-url http://127.0.0.1:11435`
   after `python scripts/local_gguf_server.py --model <gguf>`; exit 0/1/2;
   `hinata.ultron-local-acceptance/v1` JSON).
4. **Multi-instance scheduling guarantees** (advances GAP-TASK-001): close
   cross-process claim/reconciliation gaps.
5. **Broaden project-factory language coverage + restartable project memory**
   (advances GAP-PROJECT-001).
6. **Live event streaming** for the Control Center if a live (not snapshot)
   surface is desired (advances GAP-UX-001) — out of scope by design.
