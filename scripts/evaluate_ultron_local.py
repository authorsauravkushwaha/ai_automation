"""Opt-in evaluation against PRELOADED local Ollama models; no downloads/tools.

Example: python scripts/evaluate_ultron_local.py --model YOUR_INSTALLED_MODEL
Use --list-cases to inspect the corpus without any model/network request.

Acceptance contract (one command on a machine with the model preloaded):
  # Ollama:
  python scripts/evaluate_ultron_local.py --model YOUR_INSTALLED_MODEL \
      --min-ultra-accuracy 0.75 --max-regressions 0 --output evidence/ultron-acceptance.json
  # Pre-placed GGUF via a loopback OpenAI-compatible server (no Ollama needed):
  python scripts/local_gguf_server.py --model /path/model.gguf --name NAME &
  python scripts/evaluate_ultron_local.py --provider openai_compatible \
      --api-base-url http://127.0.0.1:11435 --api-model NAME \
      --model-file /path/model.gguf --min-ultra-accuracy 0.75 --max-regressions 0 \
      --output evidence/ultron-acceptance.json
  exit 0 = PASS (complete run, gates satisfied), 1 = FAIL (gate violated),
  2 = NOT_COMPLETE (run interrupted before every case/mode finished).
The report carries schema "hinata.ultron-local-acceptance/v1", the corpus
version + SHA-256, the model name + Ollama digest, per-case traces with model
identity, and the verdict. This is an exact-answer rubric on a versioned
corpus — it measures the selected model on this corpus, not general quality.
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


def acceptance_verdict(failures: list[str], *, complete: bool) -> str:
    """Map quality failures + run completeness to the acceptance verdict.

    FAIL wins over NOT_COMPLETE: an interrupted run that already violated a
    gate is reported as FAIL, never as a neutral NOT_COMPLETE.
    """
    if failures:
        return "FAIL"
    return "PASS" if complete else "NOT_COMPLETE"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Exact already-installed chat model name")
    parser.add_argument("--host", default="http://127.0.0.1:11434")
    parser.add_argument("--provider", choices=["ollama", "openai_compatible"], default="ollama",
                        help="openai_compatible runs a pre-placed model served over a loopback "
                             "OpenAI-compatible endpoint (e.g. scripts/local_gguf_server.py)")
    parser.add_argument("--api-base-url", default="",
                        help="Loopback OpenAI-compatible base URL (no trailing /chat/completions)")
    parser.add_argument("--api-model", default="", help="Model name advertised by the endpoint")
    parser.add_argument("--model-file", type=Path, default=None,
                        help="Local model artifact whose SHA-256 is recorded as the model digest")
    parser.add_argument("--corpus", type=Path, default=ROOT / "evals/ultron-local-v1.json")
    parser.add_argument("--output", type=Path, default=ROOT / "eval-results/ultron-local.json")
    parser.add_argument("--repeat", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--list-cases", action="store_true")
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
    model_digest = None
    if args.model_file:
        model_digest = hashlib.sha256(args.model_file.read_bytes()).hexdigest()
    if args.provider == "openai_compatible":
        import urllib.request
        from urllib.parse import urlsplit

        if not args.api_base_url or not args.api_model:
            parser.error("--api-base-url and --api-model are required for openai_compatible")
        host = (urlsplit(args.api_base_url).hostname or "").lower()
        if host not in {"localhost", "127.0.0.1", "::1"}:
            parser.error("The acceptance harness runs loopback endpoints only (local models)")
        config = OllamaConfig(provider="openai_compatible", api_base_url=args.api_base_url,
                              api_model=args.api_model, temperature=0, max_tokens=512)
        config.validate()
        llm = LLMManager(config, online_mode_enabled=True)
        try:
            with urllib.request.urlopen(args.api_base_url.rstrip("/") + "/models", timeout=5) as resp:
                listed = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            parser.error(f"Cannot reach the local model endpoint at {args.api_base_url}: {exc}")
        names = {item.get("id") for item in listed.get("data", []) if isinstance(item, dict)}
        if args.api_model not in names:
            parser.error(f"Model {args.api_model!r} is not advertised by the endpoint; "
                         f"found {sorted(n for n in names if n)}")
        installed = [{"name": args.api_model, "provider": "openai_compatible"}]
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
            parser.error(f"Cannot reach local Ollama at {args.host}: {exc}. "
                         "Start Ollama with the model preloaded, then rerun.")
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
                    record.update(answer=result.text, passed=bool(re.fullmatch(case["answer_pattern"], result.text.strip())),
                                  trace=result.trace.to_dict(), model_identity=llm.last_model_identity)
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
                args.output.parent.mkdir(parents=True, exist_ok=True)
                temporary = args.output.with_suffix(args.output.suffix + ".tmp")
                temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
                temporary.replace(args.output)
    # ------------------------------------------------------------- acceptance
    # Formal acceptance verdict (one-command contract):
    #   PASS         - complete run, all quality gates satisfied
    #   FAIL         - any quality gate violated
    #   NOT_COMPLETE - run interrupted before every case/mode finished
    summary = summarize(results)
    failures = quality_failures(summary, min_accuracy=args.min_ultra_accuracy,
                                max_regressions=args.max_regressions)
    complete = len(results) == args.repeat * len(corpus["cases"]) * 2
    verdict = "FAIL" if failures else ("PASS" if complete else "NOT_COMPLETE")
    if model_digest is None and args.provider == "ollama":
        model_digest = next((m.get("digest") for m in installed
                             if m.get("name") in {args.model, expected}), None)
    report.update(
        schema="hinata.ultron-local-acceptance/v1",
        model=args.model if args.provider == "ollama" else args.api_model,
        provider=args.provider,
        model_digest=model_digest,
        verdict=verdict,
        complete=complete,
        quality_failures=failures,
        summary=summary,
        results=results,
    )
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(args.output)
    for mode in ("off", "ultra"):
        subset = [row for row in results if row["mode"] == mode]
        if subset:
            print(f"{mode}: {sum(row['passed'] for row in subset)}/{len(subset)} exact matches; median {statistics.median(row['seconds'] for row in subset):.2f}s")
    for failure in failures:
        print("QUALITY FAILURE: " + failure)
    print(f"VERDICT: {verdict}")
    print(f"EVIDENCE: {args.output}")
    return {"PASS": 0, "FAIL": 1}.get(verdict, 2)


if __name__ == "__main__":
    raise SystemExit(main())
