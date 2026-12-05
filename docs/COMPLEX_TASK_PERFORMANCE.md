# Complex-task performance

Complex work keeps its plan/act/check loop and explicit approvals. These optimizations reduce redundant work rather than removing safety checks:

- **Topic comparison:** retrieve evidence for both topics concurrently, then make one bounded comparison synthesis call. Previously the two topic summaries were also synthesized, although the final comparison used only their raw sources (three generation calls total). Per-topic answers in a comparison are now extractive; standalone `deep_research` still produces its usual model summary. All collected sources (up to eight per topic) and their URLs are supplied to the comparison. No sources means no wasted synthesis call. Failed synthesis retains evidence and reports an error.
- **Independent read-only plans:** fill available worker slots even when a specialist appears more than once. Respect each specialist's manifest capacity, the global read worker cap (default two), and exclusive resource keys. The deterministic system monitor permits two reads; model-backed specialist limits are unchanged. Results are processed in plan order. Writes, UI operations, destructive actions, and explicit dependencies stay serialized.
- **Context propagation:** nested research retrieval workers inherit the request context, including the shared budget tracker. Model generation remains serialized by the existing local model manager to avoid memory contention.

The same central authorization, cancellation checks, tool budgets, specialist delegation, durable evidence, and final verification remain active. Independent read siblings may complete even if another sibling fails; no subsequent wave starts after a failure.

`tests/test_complex_performance.py` checks model-call counts, source retention, fallbacks, budget propagation, real overlap using barriers (not fragile latency assertions), worker/resource caps, rejection of mutating nodes, and central-executor integration with a dependent filesystem write. This establishes less redundant generation and actual read overlap, not a universal laptop latency claim. Model size, hardware, network latency and dependency structure still determine end-to-end speed.
