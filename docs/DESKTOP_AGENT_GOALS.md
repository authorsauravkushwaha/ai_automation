# Desktop agent goals

HINATA's existing Agent Runtime V2 now has a direct desktop entry point. This is
not another LLM or a claim of unrestricted autonomy. It is explicit access to the
existing durable plan/execute/review/replan machinery, with normal permission,
path, PIN, offline and cancellation policies still enforced.

## Use it

1. Launch HINATA normally (or `python -m hinata --fast gui`).
2. Click **Run goal…** beside **Send**. An existing draft is copied into the
   goal editor, not executed or removed from chat.
3. Describe a concrete outcome, destination and constraints. For example:
   `create folder Documents/project-notes and check that it exists`.
4. Leave **Approve plans first** selected, or explicitly select automatic
   low-risk/offline steps. Set the goal-cycle limit (1–5, including the first attempt), then **Start goal**.
5. Inspect the selected run's live state, summary and persisted task steps/evidence.
   Inference and tool work run on the existing background worker, not the Qt thread.
6. When a plan is awaiting approval, select **Review and approve plan** and inspect
   **Show Details** before explicitly choosing Yes (default: No). **Deny plan**
   declines it without execution. Refreshing/polling never grants approval.

The runtime checks postconditions and goal acceptance; it can persist a repair
plan within configured limits. It must not mark a result verified merely because
a model said it succeeded. Ambiguity is recorded as clarification evidence: read
the questions, revise the objective and start a new goal. There is no automatic
continuation from an unreviewed clarification answer in this UI.

## Controls and boundaries

- **Cancel selected** requests cooperative cancellation of an active selected run.
  An already-running native action may finish. Review its evidence afterward.
- **Emergency stop** invokes HINATA's existing global cancellation/speech-stop path.
- Closing the goal dialog stops its timer, **not background work**. Reopen it to
  select persisted recent runs. Application shutdown requests worker cancellation;
  interrupted work is not automatically replayed on restart.
- Plans awaiting approval cannot execute just because their window was opened.
  PIN/action-specific gates cannot be converted to blanket plan approval here;
  use the normal action/PIN flow for those operations. The panel does not collect
  a PIN or grant a Commander Lease.
- The runtime's configured limits cap each execution phase, including approved
  resume phases. User-supplied goal limits can lower, not raise, those ceilings.
  Lower limits and selected goal-cycle caps persist through plan approval.
  This is cooperative process budgeting, not OS resource isolation; it is not a
  claim of one cumulative wall-clock budget across time spent awaiting an owner.
- Run/task details are displayed as plain text with normal redaction, not interpreted
  as HTML or instructions. Actual task/tool authorization remains in the backend.
- Only supplied goals start agents. Normal chat is still single-pass by default;
  this change does not enable unsolicited background actions or add model training.
- A capable configured local model is still needed for novel plans. Scripted-model
  tests prove control flow/permissions, not real-model task quality.

Equivalent existing CLI controls:

```sh
python -m hinata goal "create folder Documents/project-notes and check that it exists" --background --autonomy APPROVED_PLAN
python -m hinata goal-runs list
python -m hinata goal-runs status --run-id RUN_ID
python -m hinata goal-runs approve --run-id RUN_ID
python -m hinata goal-runs deny --run-id RUN_ID
python -m hinata goal-runs cancel --run-id RUN_ID
```

`RUN_ID` means the actual ID returned by the runtime, not literal text.

## Regression coverage

`tests/test_agent_goal_ui.py` exercises explicit startup, no implicit replay,
model-disabled/invalid goals, approval refusal, confirmed approval, PIN-gate
non-bypass, denial, selected-run cancellation, timer lifecycle and global stop.
`tests/test_agent_goal_limits.py` checks numeric caps, secret redaction, invalid
budget rejection before queueing, and preservation of quotas/cycles on resume.
The existing Agent Runtime V2 integration tests exercise actual authorized tool
execution, evidence verification and persisted approvals with controlled plans.
The Complete test coverage workflow still requires every discovered test ID to
pass on a suitable host and rejects any reported failure.
