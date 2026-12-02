# E2E scenarios A–G

End-to-end scenarios for HINATA 2.0, each mapped to (a) the real command that
drives it, (b) the regression tests that pin it, and (c) the evidence captured
on this machine (Linux, Python 3.11.2). Live runs were executed in isolated
temp data dirs / against the real in-process security functions; nothing here
requires network. Scenarios whose target is the Windows desktop or a real local
model are marked **NOT_RUN** on this machine rather than implied.

**Shared evidence:** full portable suite green this pass — **917 tests, 0
failures, 14 skipped** (Qt headless). `ruff` 0, `mypy` 0 (102 files).

---

## A — Offline first-run and honest status

**Proves:** the app boots offline, reports *requested vs effective* state, and
never overstates model readiness.

**Drive it:** `hinata status` (read-only).

**Captured live (this pass):**
```
hinata --no-llm status
{ "version": "0.1.0", "schema_version": 9,
  "autonomy_mode": "LOW_RISK_AUTONOMY",
  "thinking": { "mode": "quick", "label": "Quick", ... },
  "allowed_roots": ["/home/user/Desktop", "/home/user/Documents", "/home/user/Downloads"], ... }
```
Status surfaces requested/persisted/effective thinking and autonomy separately,
and `model_readiness` distinguishes *configured* from *probed-ready* (a live
bounded Ollama probe) — an endpoint is never reported ready without a probe.

**Pinned by:** `tests/test_cli.py`, `tests/test_ultron_automation.py`
(model-readiness + explicit-policy precedence).

**Boundary:** readiness probe is bounded (seconds), not a full health suite.

## B — Approved bounded plan execution

**Proves:** a plan is a proposal; execution authority stays with the permission
manager; approval is bound to the exact displayed steps and cannot be reused or
applied to a modified plan.

**Drive it:** `hinata goal "..."` (propose) → owner approves the exact steps →
orchestrator runs the DAG → independent reviewer verifies.

**Pinned by:** `tests/test_task_checkpoints.py`
- `test_approval_checkpoints_and_replay_prevention` — atomic claim, same task ID not reusable.
- `test_modified_plan_cannot_claim_approval` — approval bound to displayed steps.
- `test_expired_approval_blocks_resume`, `test_failure_stops_subsequent_steps_and_records_failure`.
- `tests/test_dispatch_authorization.py` — generated plans never self-authorize; ContextVar scope.

**Captured:** suite green this pass.

**Boundary:** consequential actions pause for the owner under the default
`LOW_RISK_AUTONOMY`; only declared safe tools auto-run.

## C — Bounded schedule lifecycle

**Proves:** schedules are bounded (runs, expiry, budgets), tick durably, and
renewal is evidence-gated (an `unknown_outcome` is refused until the owner
reconciles).

**Drive it:** `hinata schedule --add NAME --request "..."`, `--tick`, `--renew ID`.

**Captured live (this pass, isolated temp DB):**
```
1. schedule --add "probe job" --request "system info"
   → { "schedule_id": "b5b20aa8b9b1", "title": "probe job" }        (SUGGEST_ONLY)
2. schedule --tick
   → executed_jobs: [ { "schedule_id": "b5b20aa8b9b1",
                        "status": "completed", "task_id": "" } ]    (no tool dispatch)
3. schedule  (state after tick)
   → run_count: 1, enabled: 1, interval_seconds: 300, max_runs: 10,
     expires_epoch: <now + 30d>, requires_online: 0
```
The zero-tool-budget variant blocks real dispatch entirely
(`status=blocked`, `_dispatch_tool` called 0×) — see U013.

**Pinned by:** `tests/test_ultron_remediation.py`
(`test_scheduled_zero_tool_budget_blocks_dispatch`, deadline-park, false-success
no-renew), `tests/test_scheduler_renew_retention_shutdown.py` (evidence-gated
`renew()`, retention purge).

**Boundary:** always-on requires foreground `--watch` or an owner-installed OS
integration; no silent service install.

## D — Bounded iterative specialist with independent reviewer

**Proves:** delegation is bounded (scope, depth, budget), actions are
centrally authorized, and a reviewer can reject and force bounded repair —
success is never reported as objective success.

**Drive it:** `hinata specialist "..."`.

**Pinned by:**
- `tests/test_agent_runtime_v2.py` — registry, depth/cycle limits, per-agent budgets, persisted iterations, reviewer handoff.
- `tests/test_agents_and_verification.py` — per-tool evidence contracts, `REVIEW_REJECTED` → repair, `ObjectiveAcceptanceEngine` (downgrades only).
- `tests/test_agent_goals.py` — typed objective acceptance.

**Captured:** suite green this pass.

**Boundary:** single-process coordinator, not a distributed team; repair quality
bounded by the configured local model; generic objectives without typed
criteria remain human-review territory.

## E — Crash recovery without replay

**Proves:** a crash mid-execution parks uncertain state, verified steps are
skipped, unverified remainders are not replayed, and unknown outcomes require
owner reconciliation.

**Drive it:** `hinata reconcile` (park interrupted schedules/tasks) and
`hinata compensate TASK_ID` (drift-checked, declared-reversible effects only).

**Pinned by:** `tests/test_task_checkpoints.py`
- `test_process_crash_after_side_effect_keeps_uncertain_checkpoint`
- `test_interrupted_running_step_never_replayed_on_restart`
- `test_verified_interrupted_step_is_skipped_and_approved_remainder_runs`
- `test_reconciled_not_applied_deduplicated_step_is_safely_retried`
- `test_stop_during_final_action_is_cancelled_even_if_action_succeeds`

**Captured:** suite green this pass.

**Boundary:** compensation covers only declared reversible local file/folder/
workspace operations; unknown outcomes are never auto-replayed.

## F — Fail-closed offline and egress hardening

**Proves:** public egress is pinned (DNS answered once, validated whole,
numeric connect, no ambient proxy, redirect re-validation), private/loopback is
refused, browser egress is same-origin and budgeted, and dev-tool test runs are
sandboxed.

**Drive it:** any public web search/fetch, `hinata web`, or a dev `run_tests`.

**Captured live (this pass, real `is_safe_public_url` / loopback check, no network):**
```
public https        safe_public=True   loopback=False
loopback (refuse)   safe_public=False  loopback=True
private RFC1918     safe_public=False  loopback=False
link-local (meta)   safe_public=False  loopback=False
hex-IP spelling     safe_public=False  loopback=False
dotted-octal        safe_public=False  loopback=False
```
Cloud-metadata (169.254.169.254) and non-decimal IP spellings are refused —
the classic SSRF/rebinding vectors.

**OS-level boundary, proven live (this pass):** a *native* (non-Python) bash
child supervised by `IsolatedSandboxRunner` — so the Python socket guard cannot
explain the result — gets its TCP connects refused by the kernel:
```
backend:  linux_user_net_namespace+rlimit+socket_guard
scope:    OS namespace
stdout:   bash: connect: Network is unreachable
          bash: line 1: /dev/tcp/1.1.1.1/53: Network is unreachable
          BLOCKED
```
Public (1.1.1.1:53) and loopback (127.0.0.1:9) are both kernel-unroutable in
the fresh namespace; the same test also proves the honest fallback reporting on
hosts without `unshare`.

**Pinned by:** `tests/test_os_network_boundary.py` (new: 5 tests — native
bash public/loopback refusal, `verify_network_blocked` hard-unroutable,
backend reporting, fallback honesty), `tests/test_offline_linux.py` (socket
guard, bounded rings), `tests/test_coding_rag_and_security.py` (pinned connect,
no proxy), `tests/test_web_automation_parsing.py` (DNS pinning),
`tests/test_hands_free_and_browser.py` + opt-in `tests/test_real_guarded_browser.py`
(same-origin `guarded_page`), `tests/test_code_inspection.py` (sandboxed
`run_tests`, traversal bounds).

**Windows acceptance (one command, NOT_RUN here):**
`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows_isolation_acceptance.ps1`
— job object + Windows Sandbox + scoped firewall probes with versioned JSON
evidence; its contract (schema, targets, cleanup, no installs) is pinned by
`tests/test_acceptance_scripts.py`.

**Boundary:** namespace isolation covers HINATA-supervised processes; non
supervised processes (the app itself, separately installed Ollama) are not
OS-isolated by design; page-level browser containment is separate from OS
firewalling; hosts without `unshare` fall back to the Python guard and say so.

## G — Project factory release pipeline

**Proves:** a bounded project is scaffolded, built/tested/iterated, and shipped
as a reproducible, signed, SBOM-attested artifact with gated staging and
conditional rollback.

**Drive it:** `hinata project ...`.

**Pinned by:** `tests/test_agent_runtime_v2.py` (project factory iterate/repair
rounds, reproducible tar, CycloneDX SBOM, Ed25519 provenance),
`tests/test_agents_and_verification.py` (release signature verification, gated
local or pinned-SSH staging, digest-verified activation, rollback).

**Captured:** suite green this pass.

**Boundary:** initial generation is scaffold/template-based; public
registry/deploy remains owner-approved; arbitrary-language compiler coverage is
not guaranteed.

---

## Not runnable on this machine (NOT_RUN, stated not implied)

| Item | Why | Where it is validated (one command each) |
|---|---|---|
| Windows network isolation (job object / Sandbox / firewall) | requires a Windows machine (script now preflight-verified — see note below) | `powershell -File scripts\windows_isolation_acceptance.ps1` → `evidence\windows_isolation_acceptance_*.json` (GAP-SECURITY-001) |
| Windows UI Automation / desktop control + physical audio | requires Windows + a logged-in desktop + audio hardware (script now preflight-verified — see note below) | `powershell -File scripts\hardware_acceptance.ps1` (+ `owner_results.json` for the two manual scenarios) → `evidence\hardware_acceptance_*.json` (GAP-HARDWARE-001) |
| Real-model **PASS** gate (a stronger model clearing 0.75) | requires a stronger preloaded model on the target | same command with the owner's model; a real 2-bit TinyLlama run already executed here returned an honest FAIL (see note below) |
| OOM-killer path of a *physically* low-RAM device (U012 residual) | requires a physically small device; the kernel-constrained benchmark was executed here (see note below) | `python scripts\low_memory_acceptance.py --model-file <gguf>` on the target device |

**Real-model path — executed here (2026-12-01), not NOT_RUN:** the acceptance
path itself was run end-to-end in this sandbox with a real model. TinyLlama
1.1B Chat IQ2_XXS was assembled from two npm data parts (SHA-256
`9ee11adf…b61add0`), served loopback-only by `scripts/local_gguf_server.py`
(llama.cpp via `llama-cpp-python`, 2-core AVX2 CPU), and driven through
HINATA's `openai_compatible` provider:
```
off:   0/8 exact matches; median 1.76s
ultra: 5/8 exact matches; median 3.74s
VERDICT: FAIL   (ultra accuracy 0.625 < 0.75 gate; exit 1)
```
This proves the plumbing (real inference, budgets, per-case model identity,
verdict, exit contract) with a real model. It is an honest gate result for a
2-bit model, **not** a production quality pass — that is exactly the
distinction the acceptance contract exists to keep.

**Windows acceptance scripts — preflight-verified here (2026-12-01), not
NOT_RUN:** `scripts/verify_windows_scripts.py` parsed both `.ps1` scripts with
the real PowerShell grammar (tree-sitter-powershell; two documented grammar
limitations on valid constructs are live-verified per instance, every other
span must parse clean), extracted and parsed all three embedded templates
(PowerShell probe / Python driver / `.wsb` XML) after the same rendering the
scripts apply, executed the shipped `.wsb` generator and XML-validated its
output, and asserted the cleanup/schema/ASCII invariants. It found and
**fixed three latent defects in `windows_isolation_acceptance.ps1`** that
would have broken the target run: an unbalanced brace (the script was
unparseable), a malformed `.wsb` Launch attribute (unescaped quotes/ampersand
+ misplaced closing quote + missing scriptblock brace), and a probe template
whose `exit` sat inside an invoked script block and could never print its
evidence. Report: `docs/audits/windows-scripts-preflight-2026-12-01.json`.
What remains NOT_RUN is only the Windows-only execution itself.

**Low-memory hardware benchmark (U012) — executed here (2026-12-01), not
NOT_RUN:** `scripts/low_memory_acceptance.py` ran the profile ladder under
kernel-enforced limits (fresh child per cell, `RLIMIT_AS` cap + 1-core
affinity, real TinyLlama model, one short completion):
```
host detection: 3.8 GB / 2 CPUs -> conservative_cpu  (correct on a low-RAM host)
1536 MB:  conservative PASS (peak 428.7 MB)   balanced  PASS (peak 480.9 MB)
1024 MB:  conservative PASS (peak 428.7 MB)   balanced  FAIL (MemoryError, 500 MiB KV alloc)
 512 MB:  conservative FAIL (allocator abort)  balanced  FAIL (llama_context creation)
```
The conservative default — the profile detection actually picks on this
low-RAM host — is exactly the profile that survives where the aggressive one
dies. Honest boundary (also in the report): `RLIMIT_AS` is stricter than
physical-RAM exhaustion, and a physically small device's OOM-killer path is
not reproduced here. Report:
`docs/audits/low-memory-acceptance-tinyllama-iq2xxs-2026-12-01.json`.

Passing the portable suite is presented as evidence for the portable core
only; it is not presented as evidence for the NOT_RUN rows above.
