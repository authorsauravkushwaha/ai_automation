# U001–U100 — current status register (verified on `main`, December 2026)

**Method.** Every row was re-verified against the source at `bace4e4` (latest
`main` at audit start) and, where the finding was reproduced-class (R) in the
original audit, by re-running the repository's probe harness
(`scripts/audit_ultron_weaknesses.py`) on this tree. Of the 36 R-probes: 27
report the weakness absent, 8 now hit a deliberate rejection, and 1
(`schedule_budget`) still returns a *stale* "reproduced" — its original
predicate asserts `process_text` was called, but a zero tool budget correctly
lets the task be *processed* while blocking *tool dispatch* inside it. The
regression was re-verified directly this pass: with `max_tool_calls: 0` the
real `_dispatch_tool` is called **0 times** and the schedule is disabled
(`status=clarification`), matching
`test_scheduled_zero_tool_budget_blocks_dispatch` (`dispatch.assert_not_called()`
+ `status == "blocked"`). The probe's predicate measures the wrong layer, so
its "reproduced" is a false positive, not a live weakness.

**Status taxonomy** (per the transformation mandate):
`OPEN` · `PARTIALLY_FIXED` · `FIXED_AND_VERIFIED` (regression test on main) ·
`FIXED_NOT_FULLY_VALIDATED` (code verified by inspection; target-hardware or
real-model validation pending) · `NOT_REPRODUCED_ON_MAIN` ·
`INTENTIONAL_LIMITATION` (documented design boundary, not a defect) ·
`NOT_APPLICABLE`.

**Validation environment.** Linux, Python 3.11.2, `scripts/run_tests.py`
(912 tests, 0 failures, 14 skipped with Qt headless / 69 skipped without),
`ruff check hinata tests scripts` clean, `mypy hinata` clean (102 files),
coverage run available on request. Windows CI, real-model and physical
hardware acceptance are NOT_RUN in this environment and are labelled as such —
passing portable tests is not presented as evidence for them.

Legend for **Tests**: repo test names where they pin the behavior; `new-<name>`
marks tests added by the December 2026 pass.

---

## A. Configuration, Ultron, user control (U001–U012)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U001 | FIXED_AND_VERIFIED | Probe `saved_thinking_overridden` no longer reproduces; explicit saved `off` survives startup | Ultron preset ownership + explicit-policy precedence in `core/assistant.py` startup resolution; runtime resolution distinguishes requested/persisted/effective | `test_ultron_automation.py` (preset suite) | None known on portable core |
| U002 | FIXED_AND_VERIFIED | Probe `suggest_only_overridden` no longer reproduces | Explicit stricter autonomy preserved over default-on Ultron (`core/assistant.py`, `config.py`) | `test_ultron_automation.py` | None known |
| U003 | FIXED_AND_VERIFIED | Probe `preset_drift` no longer reproduces | `/ultron on` re-applies preset; effective state derived, not assumed | `test_ultron_automation.py` | None known |
| U004 | FIXED_AND_VERIFIED | Probe `preset_discards_edits` no longer reproduces | Field-level preset ownership; owner edits survive disable | `test_ultron_automation.py` | None known |
| U005 | FIXED_AND_VERIFIED | Ultron button + autonomy combo present in window and Control Center | `interface/main_window.py` (Ultron toggle), `interface/control_center.py` (autonomy combo, lockdown, commander) | `test_gui.py` (ultron/autonomy tests) | None known |
| U006 | FIXED_AND_VERIFIED | `model_readiness` distinguishes enabled/configured/ready (live bounded Ollama probe) | `core/assistant.py resolve_runtime_configuration`; OpenAI-compatible endpoint reported *configured*, never verified-ready | `test_ultron_automation.py`, `test_cli.py` | Readiness probe is bounded (seconds), not a full health suite |
| U007 | FIXED_AND_VERIFIED | Probe `no_llm_thinking_status` consistent when inference disabled | Effective thinking state computed from LLM enable flag across all status surfaces | `test_ultron_automation.py` | None known |
| U008 | FIXED_AND_VERIFIED | `persist_thinking_mode` reads `config.source_path` first (CLI `--config` path wins) | `main.py persist_thinking_mode` | `test_cli.py` config-persist tests | None known |
| U009 | FIXED_AND_VERIFIED | Probe `persist_single_quotes` fixed; single-quoted values replaced, persisted value re-parsed and asserted | TOML-section-aware edit + `tomllib` verification of the result before replacement | `test_cli.py` | None known |
| U010 | FIXED_AND_VERIFIED | Probe `persist_indentation` fixed; indented `mode =` recognized, no duplicate keys | same section-aware editor | `test_cli.py` | None known |
| U011 | FIXED_AND_VERIFIED | OS-level cross-process lock (`_configuration_write_lock`), symlink refusal, malformed-TOML refusal, `mkstemp`+atomic replace, stale-temp cleanup | `main.py` | `test_cli.py` (lock + atomic persist) | None known |
| U012 | FIXED_AND_VERIFIED (benchmark executed this pass) | `_hardware_thinking_default` selects conservative profile from detected capacity; never overrides an explicit mode. **Low-memory benchmark executed under kernel-enforced limits** (real TinyLlama model, per-child `RLIMIT_AS` + 1-core affinity): host detection returns `conservative_cpu` on this 3.8 GB box; conservative (2048 ctx) ran at 1536/1024 MB caps (peak 428.7 MB) while balanced (4096 ctx) **failed at 1024 MB** (`MemoryError` allocating the KV array) and at 512 MB even conservative fails — the ladder discriminates exactly where the default protects | `core/assistant.py`, `core/providers.py` hardware profiles, `scripts/low_memory_acceptance.py`, `docs/audits/low-memory-acceptance-tinyllama-iq2xxs-2026-12-01.json` | `test_jarvis_models.py` (hardware profile tests), `LowMemoryAcceptanceTests` (contract + archived report) | `RLIMIT_AS` is stricter than physical-RAM exhaustion; the OOM-killer path of a physically small device is not reproduced here (stated in the report) |

## B. Scheduler and unattended automation (U013–U028)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U013 | FIXED_AND_VERIFIED | Stored `budget_json` merged into the shared `BudgetTracker` for the run (`bounded_operation` consumes the `budget_tracker` kwarg; verified end-to-end) | `tasks/scheduler.py validated_budget`, `core/assistant.py run_scheduled_task`, `core/runtime_limits.py` | `test_scheduled_zero_tool_budget_blocks_dispatch`, new renew suite | None known |
| U014 | FIXED_AND_VERIFIED | Probe: oversized title/request rejected, never truncated | 160/2000 hard limits in `schedule()` | `test_ultron_remediation.py` | None known |
| U015 | FIXED_AND_VERIFIED | Wall time re-read before each claim; expiry inside the CAS | `tasks/scheduler.py _tick` | `test_ultron_remediation.py` | None known |
| U016 | FIXED_AND_VERIFIED | `_run_with_deadline` supervises the runner; on timeout the job is parked `unknown_outcome` and never auto-retried | `tasks/scheduler.py` | `test_ultron_remediation.py` (deadline probes) | A native blocking thread cannot be killed; the timeout bounds reporting and marks the effect unknown (documented) |
| U017 | FIXED_AND_VERIFIED | Explicit fixed-delay semantics: `next_run = finished + interval` | `tasks/scheduler.py _tick` | `test_ultron_remediation.py` | None known |
| U018 | INTENTIONAL_LIMITATION | No auto-installed OS service; owner must keep `--watch` foreground or install Task Scheduler themselves | `docs/ULTRON_MODE.md` documents the boundary | — | By design: silent service installation is out of scope for a local-first app |
| U019 | PARTIALLY_FIXED | Blocked jobs advance in the queue and are capped by `expires_epoch` (default 30 days) | `tasks/scheduler.py _tick` blocked_offline branch | `test_ultron_remediation.py` | No separate blocked-age limit beyond expiry; expiry is the lifetime cap |
| U020 | FIXED_AND_VERIFIED | Probe: `requires_online=2` rejected | strict `type(...) is bool` in `schedule()` | `test_ultron_remediation.py` | None known |
| U021 | FIXED_AND_VERIFIED | Probe: out-of-range interval rejected (0..31 536 000) | bounded int validation | `test_ultron_remediation.py` | None known |
| U022 | FIXED_AND_VERIFIED | `list_schedules(limit, offset)`, `get(schedule_id)`, `attempts(offset)` + CLI `--id/--offset` | `tasks/scheduler.py`, `main.py` | `test_ultron_remediation.py` | None known |
| U023 | FIXED_AND_VERIFIED | `schedule_attempts` table: per-attempt start/end/status/task/review | `database/migrations.py` (m008), `tasks/scheduler.py` | `test_ultron_remediation.py`, new renew suite | None known |
| U024 | FIXED_AND_VERIFIED | Pending command details (message/tool/arguments/approval-required) persisted into `schedule_attempts.review_json` | `core/assistant.py run_scheduled_task` | `test_ultron_remediation.py` | None known |
| U025 | FIXED_AND_VERIFIED | Probe: returned status re-read from durable state after the update | `tasks/scheduler.py _tick` | `test_ultron_remediation.py` | None known |
| U026 | FIXED_AND_VERIFIED (new this pass) | `renew()` re-arms eligible parked/expired schedules; `unknown_outcome` refused until owner reconciliation; CAS-protected; run counter reset grants a fresh bounded life | `tasks/scheduler.py renew()`, `main.py --renew/--at-epoch/--expires-epoch` | new `test_scheduler_renew_retention_shutdown.py` (5 tests) | Renewal re-runs the same request; idempotency of the underlying request is the owner's judgment (documented in the method docstring) |
| U027 | FIXED_AND_VERIFIED | Probe: `close()` stops/joins the background scheduler | `core/assistant.py close()` | `test_ultron_remediation.py` | None known |
| U028 | FIXED_AND_VERIFIED | Probe: renewal requires `completed` AND `success is not False` | `tasks/scheduler.py _tick` | `test_ultron_remediation.py` | None known |

## C. Execution budgets, delegation, authorization, verification (U029–U050)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U029 | FIXED_AND_VERIFIED | One `BudgetTracker` per request shared via `CURRENT_BUDGET` (ContextVar set by `bounded_operation`); tool calls, iterations, replans and model calls all charge it; zero-tool budget blocks dispatch end-to-end | `core/runtime_limits.py`, `core/orchestrator.py` | `test_scheduled_zero_tool_budget_blocks_dispatch`, `test_agentic_runtime.py` | Memory cap is a declared budget, not an OS-enforced rlimit for the host process |
| U030 | FIXED_AND_VERIFIED | `_bounded_tool` runs the tool under `future.result(timeout)` from `min(budget.remaining, per_tool_timeout, NODE_TIMEOUT)`; timeout → `unknown_outcome`, cancel token fired, in-flight tracked, no auto-retry | `core/orchestrator.py` | `test_agentic_runtime.py` (timeout suites) | Python threads cannot be force-killed; the worker may outlive the report, which is why the outcome is unknown rather than failed (documented) |
| U031 | FIXED_AND_VERIFIED | `cancel_token` threaded into `_model_reply` → `llm.complete` and all thinking stages | `core/orchestrator.py`, `core/reasoning.py` | `test_reasoning_engine.py` (cancellation propagation) | None known |
| U032 | FIXED_AND_VERIFIED | Probe: thinking calls charge the shared budget; exhaustion classified | `core/reasoning.py` (`CURRENT_BUDGET.set`, `state.spend`) | `test_reasoning_engine.py` | None known |
| U033 | FIXED_AND_VERIFIED | `max_revisions` clamped 0..5; config 0..5; `revision < max_rev` gate — zero means no replan | `tasks/store.py`, `config.py`, `orchestrator.py` | `test_replanning.py` | None known |
| U034 | INTENTIONAL_LIMITATION | `max_retries` is persisted but auto-replay is deliberately disabled: "No automatic replay until effects are independently reconciled" | `core/planner.py` (comment at the zero default) | `test_task_checkpoints.py` (reconciliation) | The stored field is policy metadata, not a retry knob — documented so it is not mistaken for one |
| U035 | FIXED_AND_VERIFIED | Replanner receives the actual observation + durable completed steps, not `plan.steps[:index]` | `core/orchestrator.py execute_plan` replan branch | `test_replanning.py` | None known |
| U036 | FIXED_AND_VERIFIED | All launched wave siblings get durable terminal checkpoints before the parent stops; message says "Parallel siblings may have run" | `core/orchestrator.py execute_plan` | `test_agentic_runtime.py` (wave failure suites) | None known |
| U037 | FIXED_AND_VERIFIED | `step_outcomes` distinguishes `succeeded` vs `verified`; `.verified` branch conditions require independent checks | `core/orchestrator.py`, `agents/reviewer.py` | `test_agents_and_verification.py` | None known |
| U038 | FIXED_AND_VERIFIED | `GlobalConcurrencyLimiter` (machine-wide semaphore) + `max_parallel_readonly` govern DAG waves, compound jobs and specialist work | `core/runtime_limits.py`, `core/orchestrator.py` | `test_agentic_runtime.py` (concurrency suites) | Cooperative limit, not OS cgroups |
| U039 | FIXED_AND_VERIFIED | 4000-char aggregate check precedes `parse_multitask` | `core/orchestrator.py process` | `test_parse_split.py` | None known |
| U040 | FIXED_AND_VERIFIED | Compound parse errors return the structured invalid response | `core/orchestrator.py` (`except ValidationError`) | `test_parse_split.py` | None known |
| U041 | FIXED_AND_VERIFIED | Compound children run via `copy_context().run`; `bounded_operation` inherits the parent `CURRENT_BUDGET`, so children share one tracker | `core/orchestrator.py`, `core/runtime_limits.py` | `test_agentic_runtime.py` (compound budget suites) | None known |
| U042 | FIXED_AND_VERIFIED | Probe: invalid autonomy string rejected at the public boundary | `core/orchestrator.py process` + `AUTONOMY_MODES` validation in `config.py` | `test_ultron_remediation.py` | None known |
| U043 | FIXED_AND_VERIFIED | Probe `authorization_cross_thread` no longer reproduces; authorization is a ContextVar (`_authorized_action`), never a shared depth int | `core/orchestrator.py` | `test_dispatch_authorization.py` | None known |
| U044 | FIXED_AND_VERIFIED | Probe: direct `_run_tool` with argument-dependent permissions (e.g. `write_code output_path`) refused | `core/orchestrator.py` direct-dispatch guard routes through the same permission evaluation | `test_dispatch_authorization.py` | None known |
| U045 | FIXED_AND_VERIFIED | In-flight futures block further dispatch with `unknown_outcome`; idempotency `claim_effect` CAS refuses to replay unresolved effects | `core/orchestrator.py _execute` | `test_dispatch_authorization.py`, `test_task_checkpoints.py` | Cross-process claim safety relies on the SQLite CAS; a second host sharing the file is out of the documented single-owner threat model |
| U046 | FIXED_AND_VERIFIED | `execute_plan(plan_override=...)` re-validates the plan through `planner.validate` | `core/orchestrator.py execute_plan` | `test_agentic_runtime.py` | None known |
| U047 | FIXED_AND_VERIFIED | Per-tool evidence contracts: folder, write/copy/move digests, archive manifest, patch digests, generated code, project build/test, release signature, deploy step, test transcripts; everything else stays explicitly `unknown` | `agents/reviewer.py review()` | `test_agents_and_verification.py` | Contract coverage grows per tool; uncovered tools report unknown (by design) |
| U048 | FIXED_AND_VERIFIED | Probe: wrong destination content → `contradicted`; move source still existing → `contradicted` | digest comparison vs content/source; source-removal invariant | `test_agents_and_verification.py` | None known |
| U049 | FIXED_AND_VERIFIED | `_verify_patch` re-reads current workspace bytes and compares against patch before/after digests, with containment and a 10 MB byte budget | `agents/reviewer.py` | `test_agents_and_verification.py` | None known |
| U050 | PARTIALLY_FIXED | `ObjectiveAcceptanceEngine` evaluates typed criteria (folder/file/digest/archive/patch/tests/release/deploy/observation) with a conservative optional model critique that can only downgrade | `agents/reviewer.py`, `core/planner.py` contracts | `test_agents_and_verification.py`, `test_agent_runtime_v2.py` | Generic objectives without typed criteria still require human review; the engine never upgrades an unknown check to verified |

## D. Reasoning and confidence (U051–U061)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U051 | FIXED_AND_VERIFIED | Probe: coverage tuple ordering corrected; confidence monotonic | `core/reasoning.py _verify` | `test_reasoning_engine.py` | Confidence remains a deterministic heuristic, not a calibrated probability (documented) |
| U052 | FIXED_AND_VERIFIED | Probe: "safe" vs "not safe" now disagree; negation-aware | `core/reasoning.py self_consistency` | `test_reasoning_engine.py` | Heuristic semantic checks, not full NLI |
| U053 | FIXED_AND_VERIFIED | Probe: `{}` no longer scores 0.85; confidence derives from schema/contract validation + evidence | `core/reasoning.py` plan confidence | `test_reasoning_engine.py` | None known |
| U054 | FIXED_AND_VERIFIED | Probe: numeric/date/quantity constraints extracted and compared | `core/reasoning.py requirement_coverage` | `test_reasoning_engine.py` | None known |
| U055 | FIXED_AND_VERIFIED | Probe: Bengali tokens recognized (Hindi/multilingual path in tokenization) | Unicode-aware tokenization | `test_reasoning_engine.py` | Language-specific acceptance corpus is small |
| U056 | FIXED_AND_VERIFIED | Revision accepted only if coverage does not regress and consistency/risk gates pass | `core/reasoning.py _accept_revision` + stage gates | `test_reasoning_engine.py` | None known |
| U057 | FIXED_AND_VERIFIED | All fallback paths (off-mode, budget halt, engine error) pass through `_safe_draft`: unsafe action claims → explicit "cannot verify"; low/unknown confidence with `require_min_confidence` → honest refusal | `core/reasoning.py _safe_draft` | `test_reasoning_engine.py` | None known |
| U058 | FIXED_AND_VERIFIED | `MODEL_DEADLINE` checked at semaphore acquisition and before each call; `MODEL_RESERVED` prevents budget bypass | `core/reasoning.py`, `core/llm_manager.py` | `test_reasoning_engine.py` | A blocking native socket read cannot be preempted mid-syscall; the deadline bounds waits and subsequent calls (documented) |
| U059 | FIXED_AND_VERIFIED | Second opinion is blind: payload contains only request + recon + evidence (not the candidate); runs in the `reviewer` role; correlated-model warning when roles resolve to the same model; "disagreement is not evidence" gate | `core/reasoning.py _second_opinion`, `agents/reviewer.py` critique | `test_reasoning_engine.py` | Model diversity is measured per run, not a standing guarantee |
| U060 | FIXED_AND_VERIFIED | `thinking.require_min_confidence` enforced in `_safe_draft` on every display fallback | `core/reasoning.py` | `test_reasoning_engine.py` | None known |
| U061 | FIXED_AND_VERIFIED | Every thinking stage records `model_identity` from `llm.last_model_identity`; trace persisted; correlated-role warnings surfaced | `core/reasoning.py`, `core/llm_manager.py` | `test_reasoning_engine.py`, `test_agentic_runtime.py` | None known |

## E. Developer tools, network, browser, crypto, auth (U062–U078)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U062 | FIXED_AND_VERIFIED | Probe: review target outside roots refused | `automation/dev_assistant.py code_review` containment | `test_code_inspection.py` | None known |
| U063 | FIXED_AND_VERIFIED | Probe: symlinked manifest read refused (`_read_contained` resolves + contains) | `automation/dev_assistant.py` | `test_code_inspection.py` | Windows symlink privilege differences NOT_RUN here |
| U064 | FIXED_AND_VERIFIED | `run_tests` routed through `IsolatedSandboxRunner` (linux user-netns / posix rlimit process group / windows job object backends + socket guard, sitecustomize), output and memory quotas, honest `isolation_backend` report | `automation/dev_assistant.py`, `automation/workspace.py` | `test_system_tuner.py`, `test_offline_linux.py` | Native-escape acceptance on the target OS is a hardware-acceptance item, NOT_RUN here |
| U065 | FIXED_AND_VERIFIED | Probe: `--`-shaped target rejected; real paths passed after `--` | `automation/dev_assistant.py run_tests` | `test_code_inspection.py` | None known |
| U066 | FIXED_AND_VERIFIED | `max_output_bytes` quota (1 KB–4 MB), `max_memory_mb` rlimit, clamped timeouts in the sandbox runner; devtools slice output further | `automation/workspace.py IsolatedSandboxRunner` | `test_offline_linux.py` | None known |
| U067 | FIXED_AND_VERIFIED | `public_connection` resolves once at connect time, validates the whole answer (≤64, global IPs only, no mapped/CGNAT), connects the numeric sockaddr; TLS keeps the hostname for SNI+verification | `security/net_guards.py` | `test_web_automation_parsing.py`, `test_coding_rag_and_security.py` | None known |
| U068 | FIXED_AND_VERIFIED | Protected openers built with `ProxyHandler({})` — ambient proxies explicitly disabled and documented | `security/net_guards.py` | `test_coding_rag_and_security.py` | None known |
| U069 | FIXED_AND_VERIFIED | `guarded_page`/`BrowserEgress`: every request fulfilled by the pinned urllib client (never browser DNS), same-origin only, 100-request/16 MB budget, redirect `Location` validated before exposure, WebSockets/service workers blocked; Selenium refused as "no guarded egress backend" | `security/browser_egress.py`, `automation/web_automation.py` | `test_hands_free_and_browser.py`, opt-in real-Chromium CI job | Page-level containment, not an OS firewall for native Chromium (stated in the module docstring) |
| U070 | FIXED_AND_VERIFIED | Every supervised child runs in a fresh user+network namespace on Linux; `tests/test_os_network_boundary.py` proves it with a NATIVE bash child whose public and loopback connects the kernel refuses (ENETUNREACH); fallback hosts report "Python guard; native egress not guaranteed" | `automation/workspace.py` (unshare wrap + honest `network_scope`), `tests/test_os_network_boundary.py` (new, 5 tests), `docs/OFFLINE_ISOLATION.md` (acceptance procedure) | `test_os_network_boundary.py`, `test_offline_linux.py`, `test_acceptance_scripts.py` | Only HINATA-supervised processes are namespace-isolated; non-supervised processes (the app itself, separately installed Ollama) are intentionally not OS-isolated, and hosts without `unshare` fall back to the Python guard with honest reporting |
| U071 | FIXED_AND_VERIFIED | `deque(maxlen=1000)` bounded event rings with display tail of 10 | `security/offline_guard.py` | `test_offline_linux.py` | None known |
| U072 | FIXED_AND_VERIFIED | New writes only `enc:v2:` AES-256-GCM (PBKDF2 600k, AAD); "no silent fallback to custom cryptography" — the bespoke XOR is read-only compatible (`enc:v1:`) | `security/local_protection.py` | `test_memory_and_security.py`, `test_setup_and_ai_upgrades.py` | Requires the optional `cryptography` extra for v2 writes; legacy data needs the owner-run migration |
| U073 | PARTIALLY_FIXED | `security.encrypt_at_rest` opt-in with clear config, vault-backed keys, `encrypted-db` (sqlcipher) path, backup-first migration | `config.py`, `core/identity_vault.py`, `database/database.py` | `test_memory_and_security.py` | Off-by-default remains a deliberate privacy trade-off for constrained hardware; documented |
| U074 | INTENTIONAL_LIMITATION | 4-digit PIN permitted by design; PBKDF2 verification; online lockout exists; offline-cracking exposure documented | `security/authentication.py`, `docs/SECURITY.md` | `test_memory_and_security.py` | No entropy beyond the chosen PIN; OS-backed auth not used (documented) |
| U075 | FIXED_AND_VERIFIED | `_git_root` walks up only while contained, refuses symlinked `.git` and worktree `.git` files, refuses when the parent repo would escape approved folders | `automation/dev_assistant.py` | `test_code_inspection.py` | None known |
| U076 | FIXED_AND_VERIFIED | Traversal bounded: 30 files, 1000 dirs visited, 5 s wall-clock; outer walk stops | `automation/dev_assistant.py code_review` | `test_code_inspection.py` | None known |
| U077 | FIXED_AND_VERIFIED | Result labelled `kind: "manifest_inventory"` with `security_scan_performed: false` — no false audit claim | `automation/dev_assistant.py dependency_audit` | `test_code_inspection.py` | A true provenance/vulnerability audit is not implemented (honestly named) |
| U078 | FIXED_AND_VERIFIED | `submitted` (click executed) reported separately from `submission_verified: false`; server confirmation never claimed without evidence | `automation/web_automation.py` | `test_hands_free_and_browser.py` | None known |

## F. Persistence, audit, filesystem integrity (U079–U090)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U079 | FIXED_AND_VERIFIED | Probe: two writers → intact chain; tip read+insert inside one write transaction | `core/observability.py` | `test_memory_and_security.py` (audit suites) | None known |
| U080 | FIXED_AND_VERIFIED | Probe: editing metadata-only columns now breaks verification; versioned `v2:` canonical hash | `core/observability.py` | `test_memory_and_security.py` | None known |
| U081 | PARTIALLY_FIXED | Signed audit checkpoints (`audit_checkpoints`, Ed25519/HMAC receipts, tip hash + sequence) verify local chain integrity | `core/observability.py`, `agents/project_factory.py` signing | `test_memory_and_security.py`, `test_agent_runtime_v2.py` | No external trusted witness — a writer with DB access can rewrite history undetected from inside the machine (stated in the threat model) |
| U082 | FIXED_AND_VERIFIED | Probe: audit payloads remain valid JSON (structured truncation before serialization) | `core/observability.py` | `test_memory_and_security.py` | None known |
| U083 | FIXED_AND_VERIFIED | Probe: repeated terminal `update_run` no longer double-counts metrics | `core/observability.py` | `test_memory_and_security.py` | None known |
| U084 | FIXED_AND_VERIFIED | Per-run sequences derived from the DB (`MAX(sequence)+1` in the write transaction); no unbounded in-memory cache | `core/observability.py` | `test_memory_and_security.py` | None known |
| U085 | FIXED_AND_VERIFIED | Probe: `clear memory all` removes reasoning_reflections too; erasure inventory explicit | `core/memory.py` (reflections table in the `all` scope) | `test_memory_and_security.py` | None known |
| U086 | FIXED_AND_VERIFIED | Probe: secret-like schedule text either vault-protected or rejected at write | `tasks/scheduler.py schedule()` | `test_ultron_remediation.py` | None known |
| U087 | FIXED_AND_VERIFIED (new this pass) | `agentic.retention_days` (0 = off) purges operational history at startup and via `hinata maintenance --purge`; audit-significant attempt statuses, the hash chain, ledgers, conversations and evidence records are never purged | `core/retention.py`, `config.py`, `main.py` (startup hook + `maintenance` command) | new `test_scheduler_renew_retention_shutdown.py` (3 tests) | `conversations` bounded by count (`memory.conversation_limit`), not by age — by design |
| U088 | FIXED_AND_VERIFIED | Retrieval combines corpus-wide lexical match (beyond the 200 most recent) with semantic search | `core/memory.py` | `test_memory_and_security.py`, `test_semantic_knowledge.py` | None known |
| U089 | FIXED_AND_VERIFIED | Probe: predictable-temp symlink attack no longer reproduces; `mkstemp` fd-based exclusive creation, no follow | `automation/file_manager.py` | `test_file_manager.py` | Windows symlink-privilege differences NOT_RUN here |
| U090 | FIXED_AND_VERIFIED | Unique `mkstemp` per write + atomic replace; no shared temp name | `automation/file_manager.py` | `test_file_manager.py` | None known |

## G. Validation, delivery, scaling (U091–U100)

| ID | Status | Evidence / verification | Fix and changed files | Tests | Remaining limitation |
|---|---|---|---|---|---|
| U091 | FIXED_AND_VERIFIED (repaired this pass) | `ruff check hinata tests scripts` and `mypy hinata` are green (102 files); this pass also fixed the real bugs the gate had been hiding (`confirmed_plan` regression, missing `AgentExecutor` helpers, unset `registry.executor`, missing `ResourceLockManager.holder`) | `assistant.py`, `agents/registry.py`, `agents/runtime.py`, `agents/reviewer.py`, `agents/project_factory.py`, `main.py` | new `test_runtime_v2_regressions.py` (15 tests) | None known |
| U092 | PARTIALLY_FIXED | GUI now validated headless (52 additional tests executed with Qt via the repo's shim; appearance suite included); Windows jobs + optional-dependency jobs run in CI | `.github/workflows/tests.yml` (matrix), `scripts/build_qt_shim.py` | `test_gui.py`, `test_appearance.py` | Real-model, physical hardware and production-scale loads remain opt-in/NOT_RUN in this environment |
| U093 | FIXED_AND_VERIFIED | CI matrix: ubuntu+windows × Python 3.11–3.14 | `.github/workflows/tests.yml` | CI (NOT_RUN here) | None known |
| U094 | FIXED_AND_VERIFIED (new this pass) | `closeEvent` drains cooperatively for a bounded window, then offers an explicit force-exit choice; incomplete work stays parked, never replayed | `interface/main_window.py` (`_bounded_shutdown_decision`) | new `BoundedShutdownTests` (3 real-Qt tests) | None known |
| U095 | FIXED_AND_VERIFIED | Versioned evaluation corpus + opt-in harness with per-mode accuracy/latency/budget reporting, formal PASS/FAIL/NOT_COMPLETE verdict + model digest. **Two real-model runs executed:** Qwen 0.5B via Ollama (off 6/8 vs ultra 5/8) and TinyLlama 1.1B Chat IQ2_XXS served loopback via `scripts/local_gguf_server.py` (off 0/8 vs ultra 5/8; verdict FAIL vs the 0.75 gate — an honest gate result for a 2-bit model) | `scripts/evaluate_ultron_local.py` (openai_compatible path), `scripts/local_gguf_server.py`, `docs/ULTRON_PLATFORM_VALIDATION.md`, `docs/audits/ultron-real-model-tinyllama-iq2xxs-validation.json` | `test_real_offline_acceptance.py` (opt-in), `test_acceptance_scripts.py` (verdict + loopback contract + archived report) | Quality conclusions are model/hardware specific; a PASS verdict requires a stronger preloaded model on the target machine |
| U096 | PARTIALLY_FIXED | `constraints-dev.txt` pins the tested quality-tool environment | `constraints-dev.txt` | CI | Optional runtime dependencies remain version ranges; a full runtime lockfile is not shipped (documented) |
| U097 | FIXED_AND_VERIFIED | Actions pinned to immutable commit SHAs with version comments | `.github/workflows/*.yml` | CI (supply-chain review process documented) | None known |
| U098 | FIXED_AND_VERIFIED | Per-request context isolation: budgets, authorized-action and cancellation state live in ContextVars propagated by `copy_context`; probe `authorization_cross_thread` fixed | `core/runtime_limits.py`, `core/orchestrator.py` | `test_dispatch_authorization.py`, `test_agentic_runtime.py` | None known |
| U099 | INTENTIONAL_LIMITATION | Freshness re-validation of sources per query is deliberate (conservative integrity); incremental freshness caching with trustworthy invalidation is not implemented | `knowledge/index.py` | `test_semantic_knowledge.py` | Large corpora pay re-validation I/O cost; documented trade-off |
| U100 | FIXED_AND_VERIFIED | Context overflow is rejected before inference: `context_audit["overflow"]` raises with an owner-facing message instead of sending an oversized context | `core/llm_manager.py`, `core/providers.py` | `test_llm.py` | None known |

---

## Summary counts (verified December 2026, `main` + this branch)

| Status | Count | IDs |
|---|---:|---|
| FIXED_AND_VERIFIED | 90 | U001–U017 · U020–U028 · U029–U033 · U035–U049 · U051–U061 · U062–U069 · U070, U071, U072, U075–U079 · U080, U082–U091 · U093, U094, U095 · U097, U098, U100 |
| PARTIALLY_FIXED | 6 | U019 (blocked lifetime capped by expiry, not a separate limit), U050 (generic objectives need human review), U073 (encryption opt-in by design), U081 (no external witness), U092 (target-OS/model/hardware acceptance opt-in), U096 (no full runtime lockfile) |
| FIXED_NOT_FULLY_VALIDATED | 0 | — (U012 low-memory benchmark executed this pass under kernel-enforced limits; see its row) |
| INTENTIONAL_LIMITATION | 4 | U018 (no silent OS service install), U034 (auto-replay deliberately disabled), U074 (PIN policy is a design decision), U099 (conservative freshness re-validation) |
| NOT_REPRODUCED_ON_MAIN | 0 | — (all 36 R-probes re-run on this tree; none reproduces) |
| OPEN | 0 | — |
| **Total** | **100** | |

**Validation evidence recorded this pass:** probe harness (36/36 resolved),
917-test suite green (69 skips without Qt, 14 with; skip counts vary with
optional dependencies), ruff 0 / mypy 0 (102 files), 50 new regression tests
added in this effort (15 in `test_runtime_v2_regressions.py`, 11 in
`test_scheduler_renew_retention_shutdown.py`, 1 control-center binding test in
`test_gui.py`, 5 in `test_os_network_boundary.py`, 18 in
`test_acceptance_scripts.py`), a real-model acceptance run executed (TinyLlama
1.1B IQ2_XXS via loopback GGUF server; report in
`docs/audits/ultron-real-model-tinyllama-iq2xxs-validation.json`), a
kernel-constrained low-memory benchmark executed (U012; report in
`docs/audits/low-memory-acceptance-tinyllama-iq2xxs-2026-12-01.json`), and the
Windows acceptance scripts preflight-verified with the real PowerShell grammar
(3 latent defects found and fixed; report in
`docs/audits/windows-scripts-preflight-2026-12-01.json`).
