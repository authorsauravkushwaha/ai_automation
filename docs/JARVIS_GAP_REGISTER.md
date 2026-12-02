# HINATA J.A.R.V.I.S. capability matrix and gap register

**Historical baseline:** this register began from working tree `arena/cb618032-ai-automation`,
base `ea3eb9b505df742b382010a67dfa98b5116ad068` (2026-11-15 UTC).

**Current reconciliation (2026-11-30 UTC):** reviewed on the active branch
`arena/55d89e34-ai-automation`, HEAD `b74dce9aef4b99020da44f46bbf050178aeaefeb`, which matched
`origin/main` at audit start. The existing uncommitted upgrade work is included in current capability
statements; it is not merged or a production/hardware validation. The original U001–U100 identifiers
remain in `docs/ULTRON_REMEDIATION.md`; older line references and result totals are historical.

This register is intentionally maintained as machine-readable JSON inside this Markdown file. It records what the code actually proves; a manifest, UI panel, mock, or class name is not treated as operational evidence.

## Agent Runtime 2.0 update (2026-11-30)

This update supersedes capability-state and limitation statements below where they conflict.

## Verification pass update (2026-12-01)

Re-verified on `main` (base `bace4e4`) with the 36-probe harness, the full
912-test suite (Qt headless), ruff and mypy. Findings:

- The quality gate was red on `main` (23 ruff + 18 mypy errors); it is now
  green, and the errors exposed **real latent defects** in the iterative
  specialist runtime: `HinataAssistant.execute_plan` had lost the
  `confirmed_plan` keyword the CLI/Web approval paths pass (TypeError on every
  confirmed plan), `AgentRegistry.executor` was never declared (standalone
  registries raised AttributeError instead of failing closed),
  `ResourceLockManager.holder()` did not exist (lock contention crashed), and
  `AgentExecutor`'s report-cleaners were undefined (the real `plan_iteration`
  parsing path raised AttributeError on any model output). All fixed and
  pinned by `tests/test_runtime_v2_regressions.py`, including the first
  end-to-end run of the iterative loop with a real `AgentExecutor` (no
  patching).
- Closed on this branch: **U026** (evidence-gated `TaskScheduler.renew()` +
  CLI), **U087** (`agentic.retention_days` + `hinata maintenance`), **U094**
  (bounded desktop shutdown with explicit force-exit), and the Control Center
  approval-queue / scheduler-status / budget panels (GAP-UX-001 increment).
- A **real-model** acceptance run was executed end-to-end in this sandbox
  (TinyLlama 1.1B Chat IQ2_XXS served loopback by `scripts/local_gguf_server.py`
  through the `openai_compatible` provider): off 0/8, ultra 5/8, honest
  **FAIL** vs the 0.75 gate — proving the acceptance path with real inference
  while making no production-quality claim (report:
  `docs/audits/ultron-real-model-tinyllama-iq2xxs-validation.json`).
- The **low-memory hardware benchmark** (U012) was executed under
  kernel-enforced limits (`scripts/low_memory_acceptance.py`, per-child
  `RLIMIT_AS` + 1-core affinity, real TinyLlama model): host detection returns
  `conservative_cpu` on this 3.8 GB box, conservative (2048 ctx) ran at
  1536/1024 MB while balanced (4096 ctx) failed at 1024 MB — the ladder
  discriminates exactly where the conservative default protects (report:
  `docs/audits/low-memory-acceptance-tinyllama-iq2xxs-2026-12-01.json`).
- The **Windows acceptance scripts** were verified by a cross-platform
  preflight (`scripts/verify_windows_scripts.py`: real PowerShell grammar
  parse, embedded-template parse, live `.wsb` generator, cleanup invariants).
  It caught and fixed three latent defects in
  `windows_isolation_acceptance.ps1` that would have broken the run on the
  target machine (an unbalanced brace, a malformed `.wsb` XML attribute, and
  an `exit` inside an invoked script block). Windows-only execution remains
  NOT_RUN on this Linux box (report:
  `docs/audits/windows-scripts-preflight-2026-12-01.json`).
- Every U001–U100 row was re-verified against this tree; see
  [U001_U100_STATUS.md](U001_U100_STATUS.md) for the full register (90
  fixed-and-verified, 6 partially fixed, 0 fixed-not-fully-validated, 4
  intentional limitations, 0 open) and
  [AGENTIC_CAPABILITY_REPORT.md](AGENTIC_CAPABILITY_REPORT.md) for the
  capability evidence and classification.

## Agent Runtime 2.0 update (2026-11-30)

This update supersedes capability-state and limitation statements below where they conflict.
The repository now includes persistent iterative specialist assignments, bounded autonomous
execute-observe-review-replan cycles, startup crash reconciliation, drift-checked file
compensation, dependency waits, bounded filesystem watch triggers, benchmark persistence and
routing, and the Project Factory release path. These closures are code-level implementations;
they do not claim production-scale autonomy or hardware validation.

| Capability | Current disposition | Evidence / boundary |
|---|---|---|
| Closed-loop autonomous goals | Implemented, bounded | `hinata/agents/mission.py`; task checkpoints, independent `ObjectiveAcceptanceEngine`, reviewer rejection repair; only low-risk tools may auto-run, and unverified/general effects pause for humans. |
| Iterative specialists | Implemented, policy-gated | `AgentRegistry.delegate_iterative_subtask`, persisted `agent_assignment_iterations`, testing specialist; proposals pass central authorization and reviewer contradictions feed another iteration. Synthesis can use local Ollama or an explicitly configured OpenAI-compatible endpoint. |
| Recovery and compensation | Implemented, conservative | startup lease sweep and schedule-attempt parking; `UNKNOWN_OUTCOME` is not replayed or rolled back. Compensation is limited to declared reversible local file/folder/workspace operations with drift checks. |
| Project Factory and release | Implemented, bounded | iterative tests/polyglot repair, reproducible tar + CycloneDX SBOM + Ed25519 provenance, independent verification, local smoke-tested staging, or pinned-SSH remote staging with digest verification, atomic activation, constrained health probing, and conditional rollback. SSH staging does not execute app-supplied commands. |
| Benchmarks and routing | Implemented, measured locally | SQLite benchmark history informs unpinned local role selection; model benchmark execution still requires a running compatible Ollama model and results are not a general quality score. |
| Runtime visibility and audit checkpoint | Implemented, surfaced | CLI runtime snapshot, Web API goal/specialist/runtime/checkpoint routes, Control Center runtime panels. The web UI shows bounded snapshot data; it is not a distributed live event stream. |
| Proactive watches | Partial | Persistent triggers can run automatically in a bounded background polling loop when `agentic.watch_triggers_enabled = true`; OS-native event notifications and service installation remain out of scope. |

### Current audit evidence and limits

- The original U001–U100 identifiers are retained in `docs/ULTRON_REMEDIATION.md`; its 100-row matrix records 62 implemented, 27 partial, and 11 open at the latest documented review. These are working-tree dispositions, not claims that every item is fixed on `main` or production-validated.
- At the current branch baseline, `HEAD` is `b74dce9aef4b99020da44f46bbf050178aeaefeb`, identical to `origin/main`; the active checkout already contains 43 modified/untracked paths from prior upgrade work. Those changes are preserved and must be assessed as the current candidate implementation, not discarded or duplicated.
- Candidate-tree validation: `scripts/run_tests.py` passed 856 tests with 70 skipped; `compileall` and `git diff --check` passed. This is Linux portable-suite evidence only. Ruff and mypy are configured in CI but unavailable in this sandbox, and CI/Windows/hardware/live-model runs were not performed as part of this audit.
- The historical U001–U100 source audit predates this base. Its reproduction labels and line references are not assumed to describe current `HEAD`; the remediation matrix is the working-tree crosswalk. Residual rows remain explicitly partial/open above and in the original-ID matrix.

## Capability matrix

```json
{
  "audited_base_commit": "ea3eb9b505df742b382010a67dfa98b5116ad068",
  "working_tree_branch": "arena/cb618032-ai-automation",
  "working_tree_changes_included": true,
  "audited_on": "2026-11-15",
  "states": [
    "IMPLEMENTED_AND_TESTED",
    "IMPLEMENTED_NOT_HARDWARE_VALIDATED",
    "PARTIAL",
    "NOT_IMPLEMENTED"
  ],
  "capabilities": [
    {
      "id": "CAP-AGENT-RUNTIME",
      "request_path": "planner -> orchestrator -> AgentRegistry -> AgentExecutor -> central permission manager -> tool worker -> observation -> persisted report",
      "state": "IMPLEMENTED_AND_TESTED",
      "evidence": ["hinata/agents/runtime.py", "hinata/agents/registry.py", "hinata/core/orchestrator.py", "tests/test_agentic_runtime.py"],
      "validation": ["strict mocked model report", "tool-scope rejection", "report persistence", "delegation cycle/depth/lock checks"],
      "limitation": "Specialists now run persisted bounded iterations with reviewer handoff; effective repair quality depends on the configured local model and central policy can still pause side effects."
    },
    {
      "id": "CAP-OBJECTIVE-CONTRACT",
      "request_path": "natural-language request -> Planner.understand_request/build_contract -> persisted contract_json -> plan preview",
      "state": "IMPLEMENTED_AND_TESTED",
      "evidence": ["hinata/core/planner.py", "hinata/tasks/store.py"],
      "validation": ["contract fields are serialized with tasks", "confirmed/inferred/observed fields remain distinct"],
      "limitation": "Clarification remains conservative heuristic questions returned to the caller; it is not a continuously interactive dialogue or a guarantee of complete requirements capture."
    },
    {
      "id": "CAP-DURABLE-TASK-LIFECYCLE",
      "request_path": "plan -> TaskStore lease/checkpoints -> observations/effect states -> verification -> UI/CLI report",
      "state": "PARTIAL",
      "evidence": ["hinata/tasks/store.py", "hinata/database/migrations.py", "tests/test_task_checkpoints.py"],
      "validation": ["atomic claim", "crash uncertainty", "idempotency ledger", "pause/resume/reconciliation tests"],
      "limitation": "Startup reconciliation and drift-checked compensation are wired; compensation covers only declared reversible effects, and unknown outcomes always require manual reconciliation rather than replay."
    },
    {
      "id": "CAP-TRUTHFUL-PROJECT-VERIFICATION",
      "request_path": "build_project -> isolated test discovery -> evidence-bearing result -> ActionResult/status -> task record",
      "state": "IMPLEMENTED_AND_TESTED",
      "evidence": ["hinata/core/jarvis_models.py", "hinata/core/orchestrator.py", "tests/test_jarvis_models.py"],
      "validation": ["passing tests", "zero-test suite", "missing verification", "controlled failing test", "deterministic scaffold remains PARTIAL"],
      "limitation": "The builder still has two initial templates and is not yet the iterative software factory described below."
    },
    {
      "id": "CAP-PERSISTENT-PROJECT-REGISTRY",
      "request_path": "project build -> project_records/project_iterations SQLite migrations -> project status and checks",
      "state": "PARTIAL",
      "evidence": ["hinata/database/migrations.py", "hinata/core/jarvis_models.py", "tests/test_jarvis_models.py"],
      "validation": ["status and verification records persist in SQLite"],
      "limitation": "The persistent project registry and release records exist; project understanding and resume remain bounded local workflows rather than broad portfolio-scale project memory."
    },
    {
      "id": "CAP-INCREMENTAL-SOFTWARE-FACTORY",
      "request_path": "discover/specify/architect/plan/implement/build/test/debug/review/package",
      "state": "PARTIAL",
      "evidence": ["hinata/automation/workspace.py", "hinata/core/jarvis_models.py"],
      "validation": ["bounded patch staging", "pre-image hashes", "rollback", "offline sandbox"],
      "limitation": "Iterative patch/test/polyglot repair is bounded and local; arbitrary-language compiler coverage and guaranteed repair quality are not provided."
    },
    {
      "id": "CAP-MODEL-FLEET-ROUTING",
      "request_path": "hardware profile/model inventory -> role router -> local Ollama request",
      "state": "PARTIAL",
      "evidence": ["hinata/core/providers.py", "hinata/core/llm_manager.py", "tests/test_agentic_runtime.py"],
      "validation": ["role selection", "strict pin/no silent fallback", "hardware profile unit tests"],
      "limitation": "Measured local latency/throughput and JSON validity are persisted and can rank unpinned role choices; benchmark scores do not establish model correctness or general capability."
    },
    {
      "id": "CAP-PACKAGE-RELEASE-SUPPLY-CHAIN",
      "request_path": "verified project -> reproducible package -> signed artifact -> owner-approved publish/deploy",
      "state": "IMPLEMENTED_NOT_HARDWARE_VALIDATED",
      "evidence": ["hinata/agents/project_factory.py", "hinata/database/migrations.py", "tests/test_agent_runtime_v2.py"],
      "validation": ["reproducible archive and SBOM", "Ed25519 signature verification", "local staging smoke checks", "pinned-SSH remote digest verification, atomic pointer switch, constrained health probe, and conditional rollback"],
      "limitation": "Remote health verification requires an explicitly configured HTTPS endpoint on the SSH host or HTTP loopback endpoint; the deployer does not run arbitrary application commands. Public transparency, external artifact registries, and independent production security review are not provided."
    },
    {
      "id": "CAP-VOICE-VISION-DESKTOP",
      "request_path": "approved microphone/screenshot -> local adapter -> policy-controlled action -> visible state",
      "state": "IMPLEMENTED_NOT_HARDWARE_VALIDATED",
      "evidence": ["hinata/speech/", "hinata/speech/multimodal.py", "hinata/automation/", "hinata/interface/"],
      "validation": ["mocked barge-in", "capability gating", "path/window policy tests"],
      "limitation": "Physical microphone, speaker, display, browser accessibility tree, grounded coordinates, and Windows UI Automation remain target-hardware checks."
    },
    {
      "id": "CAP-OFFLINE-BOUNDARY",
      "request_path": "OfflineGuard + child environment + sandbox backend + optional Windows Sandbox configuration",
      "state": "PARTIAL",
      "evidence": ["hinata/security/offline_guard.py", "hinata/automation/workspace.py", "docs/OFFLINE_ISOLATION.md", "tests/test_offline_linux.py"],
      "validation": ["Python socket guard", "sandbox child guard", "loopback allow", "environment sanitization"],
      "limitation": "Python interception is not an OS firewall; Windows Firewall/Sandbox and native-process escape tests are not run in this Linux audit."
    },
    {
      "id": "CAP-DELIBERATE-REASONING",
      "request_path": "model draft -> ThinkingEngine (recon, critique, revise, verify, reflect) -> validated parser/planner -> owner approval",
      "state": "IMPLEMENTED_AND_TESTED",
      "evidence": ["hinata/core/reasoning.py", "hinata/core/orchestrator.py", "tests/test_reasoning_engine.py", "docs/THINKING_LAYER.md"],
      "validation": ["profile gating (off/quick/balanced/deep/ultra)", "critique acceptance gate", "unsafe-claim revision rejection", "cancellation propagation", "model-call and wall-clock ceilings", "reflection redaction and persistence", "plan approval is never bypassed"],
      "limitation": "Critique and revision use the same local model in a stricter role, so quality is bounded by that model; confidence is a deterministic heuristic over requirement coverage, self-consistency and risk flags, not a calibrated probability. No chain-of-thought is exposed. Latency grows with profile."
    },
    {
      "id": "CAP-MEMORY-RAG",
      "request_path": "local documents/conversations -> structured memory/index -> cited retrieval -> redacted persistence",
      "state": "IMPLEMENTED_AND_TESTED",
      "evidence": ["hinata/core/memory.py", "hinata/knowledge/index.py", "tests/test_coding_rag_and_security.py", "tests/test_semantic_knowledge.py"],
      "validation": ["secret blocking", "contradiction handling", "hybrid retrieval", "citation validation", "incremental index tests"],
      "limitation": "Large-corpus benchmarking, OCR for scanned PDFs, and independent security review remain open."
    },
    {
      "id": "CAP-PROACTIVE-AUTOMATION",
      "request_path": "owner-approved trigger -> scheduler -> bounded task -> notification/audit",
      "state": "PARTIAL",
      "evidence": ["hinata/tasks/scheduler.py", "hinata/tasks/playbooks.py", "tests/test_agentic_runtime.py"],
      "validation": ["offline schedule blocking", "run caps", "playbook validation"],
      "limitation": "Bounded local filesystem watches with cooldown and fire caps can be polled; no always-on OS event watcher is started by default."
    },
    {
      "id": "CAP-OPERATIONAL-CONTROL-CENTER",
      "request_path": "runtime records -> desktop control center panels",
      "state": "PARTIAL",
      "evidence": ["hinata/interface/control_center.py", "hinata/interface/main_window.py"],
      "validation": ["offscreen GUI construction tests"],
      "limitation": "Runtime state is visible through bounded snapshots and signed checkpoints; no distributed streaming dashboard or production alerting is claimed."
    }
  ]
}
```

## Gap register

```json
[
  {
    "id": "GAP-AGENT-001",
    "severity": "medium",
    "affected_files": ["hinata/agents/runtime.py", "hinata/agents/registry.py", "hinata/core/orchestrator.py"],
    "impact": "Persistent, bounded multi-iteration specialist assignments and reviewer handoff now exist, and the iterative loop's runtime defects (missing executor declaration, absent report-cleaners, lock-holder crash) were repaired and pinned by end-to-end tests in the December 2026 pass; this remains a single-process coordinator, not a distributed team or proof of independent model intelligence.",
    "proposed_repair": "Validate long-lived recovery, fair per-agent budget allocation, and reviewer evidence quality; preserve central authorization for every proposed action.",
    "tests": ["model report schema", "scope bypass", "cancellation", "iteration persistence", "reviewer rejection and repair"],
    "status": "PARTIAL"
  },
  {
    "id": "GAP-PROJECT-001",
    "severity": "high",
    "affected_files": ["hinata/core/jarvis_models.py", "hinata/automation/workspace.py"],
    "impact": "A persistent ProjectFactory now supports bounded iteration/repair, verification, signed packaging, and gated local or pinned-SSH staging; full requirements discovery, architecture records, broad language build coverage, and restartable end-to-end project memory remain incomplete.",
    "proposed_repair": "Extend persisted requirements/architecture/file/test history and owner acceptance across restart; keep patch scope, pre-image checks, rollback, and deploy approval enforced.",
    "tests": ["repair convergence", "unrelated Git changes", "package reproducibility", "secret exclusion", "deploy health and rollback"],
    "status": "PARTIAL"
  },
  {
    "id": "GAP-TASK-001",
    "severity": "high",
    "affected_files": ["hinata/tasks/store.py", "hinata/tasks/scheduler.py"],
    "impact": "Durable task/run checkpoints, lease recovery, dependency waits, conservative unknown-outcome handling, and bounded background goals now exist. A complete event reducer, multi-instance scheduling guarantees, and owner-facing reconciliation for every state are not complete.",
    "proposed_repair": "Close remaining state transitions and cross-process claim/reconciliation gaps; never replay uncertain non-idempotent effects without evidence and owner authorization.",
    "tests": ["interrupted run recovery", "dependency wait", "unknown outcome", "lease expiry", "cancel propagation", "cross-process claim"],
    "status": "PARTIAL"
  },
  {
    "id": "GAP-MODEL-001",
    "severity": "medium",
    "affected_files": ["hinata/core/providers.py", "hinata/core/llm_manager.py", "hinata/core/jarvis_models.py"],
    "impact": "Role routing and persisted benchmark history now inform unpinned model selection, while explicit pins remain strict. The real-model acceptance path is now proven end-to-end: a real TinyLlama 1.1B Chat IQ2_XXS run (served loopback by scripts/local_gguf_server.py through the openai_compatible provider) produced a versioned report with the model's SHA-256 digest, per-case model identity, and an honest FAIL verdict at the 0.75 gate. Capability inference and quality evidence are still heuristic and do not fully measure cold/warm latency, throughput, memory, or power.",
    "proposed_repair": "Add reproducible opt-in real-model measurements and persist model digests/capabilities; base recommendations on task-specific results without silently replacing pinned models.",
    "tests": ["real local model opt-in", "capability mismatch", "benchmark persistence", "strict pin fallback"],
    "status": "PARTIAL"
  },
  {
    "id": "GAP-SECURITY-001",
    "severity": "critical",
    "affected_files": ["hinata/security/offline_guard.py", "hinata/automation/workspace.py", "tests/test_os_network_boundary.py", "scripts/windows_isolation_acceptance.ps1", "docs/OFFLINE_ISOLATION.md"],
    "impact": "Linux half now proven: every IsolatedSandboxRunner command runs in a fresh user+network namespace, and tests/test_os_network_boundary.py demonstrates it with a NATIVE (non-Python) bash child whose public AND loopback TCP connects the kernel refuses (ENETUNREACH) — the app-level guard cannot explain that evidence. Fallback hosts report 'Python guard; native egress not guaranteed' instead of implying isolation. Windows half is one-command scripted (scripts/windows_isolation_acceptance.ps1: job object + Windows Sandbox + scoped firewall, versioned JSON evidence, rule cleanup in finally) and now preflight-verified by scripts/verify_windows_scripts.py (real PowerShell grammar parse of the script and all embedded probe/driver/.wsb templates, live .wsb generator, cleanup invariants) — which caught and fixed three latent defects that would have broken the target run (an unbalanced brace making the script unparseable, a malformed .wsb Launch attribute, and an exit-inside-script-block probe that could never print its evidence). Windows-only execution remains NOT_RUN on this Linux box.",
    "proposed_repair": "Run scripts/windows_isolation_acceptance.ps1 on the target Windows machine and record the evidence JSON; keep UI wording scoped to the backend actually active.",
    "tests": ["native child egress (proven on Linux)", "Windows Sandbox (scripted, NOT_RUN here)", "Firewall profile (scripted, NOT_RUN here)", "escape/kill tree", "resource quotas"],
    "status": "PARTIAL"
  },
  {
    "id": "GAP-HARDWARE-001",
    "severity": "high",
    "affected_files": ["hinata/speech/", "hinata/interface/", "hinata/automation/windows_control.py", "scripts/hardware_acceptance.ps1"],
    "impact": "Physical microphone, speaker, display, and Windows desktop behavior are not validated by portable tests. The acceptance path is now one-command scripted (scripts/hardware_acceptance.ps1: automated inventory + UIA window grounding with stale-reference invalidation + resource budget; owner-participation voice barge-in and low-confidence clarification merge in from owner_results.json; versioned JSON evidence) AND cross-platform preflight-verified (scripts/verify_windows_scripts.py: real PowerShell grammar parse of both scripts + every embedded template, live .wsb generator execution, cleanup invariants; the preflight caught and fixed three latent defects in the sibling isolation script that would have broken the target run). GUI behavior is validated headless on Linux (52+ Qt tests). The Windows-only execution of both scripts (job object, Windows Sandbox, netsh, UIA, physical audio/display) remains NOT_RUN on this Linux box.",
    "proposed_repair": "Run scripts/verify_windows_scripts.py (anywhere), then run scripts/hardware_acceptance.ps1 on the target Windows machine, complete owner_results.json for the two manual scenarios, and rerun with -OwnerResults.",
    "tests": ["voice barge-in (manual, scripted)", "low confidence clarification (manual, scripted)", "stale screenshot target (automated)", "window grounding (automated)", "resource budget (automated)"],
    "status": "PARTIAL"
  },
  {
    "id": "GAP-UX-001",
    "severity": "medium",
    "affected_files": ["hinata/interface/control_center.py", "hinata/interface/main_window.py"],
    "impact": "Runtime snapshots, signed checkpoints, durable goal-run status, cancellation, and plan approval are exposed through bounded UI/API surfaces; the December 2026 pass additionally bound the durable approval queue (AWAITING_APPROVAL/VERIFYING/PAUSED/WAITING_FOR_DEPENDENCY), full scheduler status (active + parked + watch triggers), and default budget/concurrency state into the Control Center dashboard. Live event streaming and production alerting remain out of scope.",
    "proposed_repair": "Bind remaining operational panels to durable task/project/agent/scheduler evidence and expose pause/cancel/approval state without presenting snapshots as a live event stream.",
    "tests": ["approval exact parameters", "cancel/pause", "accessibility", "no false completion", "runtime snapshot provenance"],
    "status": "PARTIAL"
  }
]
```

### State definitions

- `IMPLEMENTED_AND_TESTED`: code path is exercised by automated tests in this repository; it does not imply real-model or physical-device validation.
- `IMPLEMENTED_NOT_HARDWARE_VALIDATED`: an operational adapter exists and portable tests cover policy/readiness, but the target hardware or OS is not validated here.
- `PARTIAL`: a useful bounded subset exists, but the requested end-to-end behavior is not complete.
- `NOT_IMPLEMENTED`: no honest operational path exists yet; UI or metadata alone does not count.
