"""Opt-in evaluation against PRELOADED local Ollama models; no downloads/tools.

Example: python scripts/evaluate_ultron_local.py --model YOUR_INSTALLED_MODEL
Use --list-cases to inspect the corpus without any model/network request.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hinata.config import OllamaConfig  # noqa: E402
from hinata.core.errors import BudgetTracker, TaskBudget  # noqa: E402
from hinata.core.llm_manager import LLMManager  # noqa: E402
from hinata.core.reasoning import ThinkingEngine  # noqa: E402
from hinata.core.runtime_limits import CURRENT_BUDGET  # noqa: E402


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    modes: dict[str, Any] = {}
    for mode in ("off", "ultra"):
        rows = [row for row in results if row["mode"] == mode]
        if rows:
            modes[mode] = {"passed": sum(row["passed"] for row in rows), "total": len(rows),
                           "accuracy": sum(row["passed"] for row in rows) / len(rows),
                           "median_seconds": statistics.median(row["seconds"] for row in rows),
                           "model_calls": sum(row["usage"]["model_calls"] for row in rows)}
    pairs: dict[tuple[str, int], dict[str, Any]] = {}
    for row in results:
        pairs.setdefault((row["case"], row["repeat"]), {})[row["mode"]] = row
    regressions, improvements = [], []
    for (case, repeat), pair in pairs.items():
        if set(pair) != {"off", "ultra"}:
            continue
        if pair["off"]["passed"] and not pair["ultra"]["passed"]:
            regressions.append({"case": case, "repeat": repeat})
        if pair["ultra"]["passed"] and not pair["off"]["passed"]:
            improvements.append({"case": case, "repeat": repeat})
    return {"modes": modes, "regressions": regressions, "improvements": improvements,
            "runtime_errors": sum(bool(row.get("error") or row.get("trace", {}).get("engine_error")
                                       or row.get("trace", {}).get("stage_errors")) for row in results)}


def quality_failures(summary: dict[str, Any], *, min_accuracy: float = 0.0,
                     max_regressions: int | None = None) -> list[str]:
    failures = []
    if summary["runtime_errors"]:
        failures.append("runtime/engine/stage errors")
    if summary["modes"].get("ultra", {}).get("accuracy", 0.0) < min_accuracy:
        failures.append("ultra accuracy below required threshold")
    if max_regressions is not None and len(summary["regressions"]) > max_regressions:
        failures.append("paired answer regressions exceed limit")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Exact already-installed chat model name")
    parser.add_argument("--host", default="http://127.0.0.1:11434")
    parser.add_argument("--corpus", type=Path, default=ROOT / "evals/ultron-local-v1.json")
    parser.add_argument("--output", type=Path, default=ROOT / "eval-results/ultron-local.json")
    parser.add_argument("--repeat", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--list-cases", action="store_true")
    parser.add_argument("--mock", action="store_true", help="Run harness self-test with a deterministic mock responder (NOT a model-quality result)")
    parser.add_argument("--min-ultra-accuracy", type=float, default=0.0)
    parser.add_argument("--max-regressions", type=int, default=None)
    args = parser.parse_args()
    if not 0 <= args.min_ultra_accuracy <= 1 or (args.max_regressions is not None and args.max_regressions < 0):
        parser.error("Accuracy must be in [0, 1] and max regressions must be nonnegative")
    raw = args.corpus.read_bytes()
    corpus = json.loads(raw)
    if args.list_cases:
        print(json.dumps(corpus, indent=2, ensure_ascii=False))
        return 0
    if args.mock:
        # Harness self-test only. This does NOT measure real model quality.
        model_name = args.model or "mock-deterministic-harness"
        installed = [{"name": model_name, "mock": True}]

        class MockAdapter:
            def chat(self, messages: list[dict[str, str]], system: str = "", **kwargs: Any) -> str:
                user = messages[-1]["content"] if messages else ""
                # Extract the embedded question/prompt payload.
                prompt = user
                try:
                    payload = json.loads(user)
                    if isinstance(payload, dict) and "question" in payload:
                        prompt = str(payload["question"])
                    elif isinstance(payload, dict) and "prompt" in payload:
                        prompt = str(payload["prompt"])
                except Exception:
                    pass
                lower = prompt.casefold()
                # Minimal deterministic answers for harness verification.
                if "17 multiplied by 23" in lower:
                    return "391"
                if "launch year" in lower or "অনুমোদিত বছর" in prompt:
                    return "2026"
                if "unique colors" in lower:
                    return "3"
                if "what room is the meeting in" in lower and "birch" in lower:
                    return "Birch"
                if "if evidence does not specify" in lower or "return only unknown" in lower:
                    return "UNKNOWN"
                if "is the release approved" in lower and "not approved" in lower:
                    return "NO"
                if "extract the room field" in lower:
                    return "Birch"
                # Generic fallback: return first number found or UNKNOWN.
                m = re.search(r"\b(\d{1,6})\b", prompt)
                return m.group(1) if m else "UNKNOWN"

        adapter = MockAdapter()
        llm = None
    else:
        if not args.model:
            parser.error("--model is required; this tool never selects/downloads a model for you")
        config = OllamaConfig(host=args.host, model=args.model, reviewer_model=args.model,
                              auto_start=False, auto_pull=False, temperature=0, max_tokens=512)
        config.validate()
        llm = LLMManager(config)
        try:
            installed = llm.list_models()
        except Exception as exc:
            print(json.dumps({
                "status": "not_run",
                "reason": "local_model_unavailable",
                "model": args.model,
                "host": args.host,
                "error": str(exc),
                "corpus": str(args.corpus),
                "corpus_sha256": hashlib.sha256(raw).hexdigest(),
                "note": "No local Ollama/model was reachable. This is not a model-quality result.",
            }, indent=2))
            return 2
        expected = args.model if ":" in args.model else args.model + ":latest"
        if not any(item.get("name") in {args.model, expected} for item in installed):
            parser.error("Requested model is not installed; prepare it separately and rerun")
        # Explicitly disable connect/retry auto-start inside ThinkingEngine's adapter too.
        class LocalOnly:
            def chat(self, *positional: Any, **kwargs: Any) -> str:
                kwargs.update(connect=False, pull_missing=False)
                return llm.chat(*positional, **kwargs)
        adapter = LocalOnly()
    results = []
    for repeat in range(args.repeat):
        for index, case in enumerate(corpus["cases"]):
            modes = ("off", "ultra") if (repeat + index) % 2 == 0 else ("ultra", "off")
            for mode in modes:
                budget = BudgetTracker(TaskBudget(max_model_calls=10, max_tokens=32768))
                token = CURRENT_BUDGET.set(budget)
                started = time.monotonic()
                record: dict[str, Any] = {"case": case["id"], "mode": mode, "repeat": repeat}
                try:
                    engine = ThinkingEngine(adapter, mode=mode, max_model_calls=7, max_seconds=150)
                    def draft(prompt=case["prompt"], record=record):
                        answer = adapter.chat(
                            [{"role": "user", "content": prompt}],
                            "Answer the user accurately. Obey the requested output format. Never claim tool actions.",
                            num_predict=512)
                        record["draft"] = answer
                        return answer
                    result = engine.think(case["prompt"], budget=budget, draft_fn=draft)
                    model_identity = llm.last_model_identity if llm is not None else (args.model or "mock-deterministic-harness")
                    record.update(answer=result.text, passed=bool(re.fullmatch(case["answer_pattern"], result.text.strip())),
                                  trace=result.trace.to_dict(), model_identity=model_identity)
                except Exception as exc:
                    record.update(passed=False, error=type(exc).__name__ + ": " + str(exc)[:300])
                finally:
                    CURRENT_BUDGET.reset(token)
                record.update(seconds=round(time.monotonic() - started, 3), usage=budget.snapshot())
                results.append(record)
                report = {"corpus": corpus["version"], "corpus_sha256": hashlib.sha256(raw).hexdigest(),
                          "platform": platform.platform(), "python": platform.python_version(),
                          "installed_models": installed, "results": results,
                          "summary": summarize(results),
                          "complete": len(results) == args.repeat * len(corpus["cases"]) * 2,
                          "quality_gate": {"min_ultra_accuracy": args.min_ultra_accuracy,
                                           "max_regressions": args.max_regressions},
                          "note": "Exact-answer rubric, counterbalanced cold/warm order; no general quality claim. Token use is estimated; model RSS not measured."}
                if args.mock:
                    report["mode"] = "mock_harness_self_test"
                    report["note"] = ("MOCK HARNESS SELF-TEST ONLY. This uses a deterministic mock responder, not a real LLM. "
                                       "It verifies the eval harness/scoring/report pipeline, NOT model quality.")
                args.output.parent.mkdir(parents=True, exist_ok=True)
                temporary = args.output.with_suffix(args.output.suffix + ".tmp")
                temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
                temporary.replace(args.output)
    if args.mock:
        print("MODE: MOCK HARNESS SELF-TEST (not a real model-quality result)")
    for mode in ("off", "ultra"):
        subset = [row for row in results if row["mode"] == mode]
        print(f"{mode}: {sum(row['passed'] for row in subset)}/{len(subset)} exact matches; median {statistics.median(row['seconds'] for row in subset):.2f}s")
    print(f"Evidence: {args.output}")
    failures = quality_failures(summarize(results), min_accuracy=args.min_ultra_accuracy,
                                max_regressions=args.max_regressions)
    for failure in failures:
        print("QUALITY FAILURE: " + failure)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
