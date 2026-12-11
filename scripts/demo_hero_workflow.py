"""Reproducible no-model hero workflow demo.

Runs a local docs indexing/search flow using a temporary data directory.
No model, no network, no external services.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hinata.config import load_config
from hinata.core.assistant import HinataAssistant


def main() -> int:
    repo = Path(__file__).resolve().parent.parent
    sample_src = repo / "examples" / "sample_workspace"

    tmp = Path(tempfile.mkdtemp(prefix="hinata-demo-"))
    docs = tmp / "Documents"
    docs.mkdir()
    sample = docs / "sample_workspace"
    shutil.copytree(sample_src, sample)

    cfg = load_config()
    cfg.data_dir = tmp / ".hinata"
    cfg.security.allowed_roots = [docs]
    cfg.ollama.enabled = False
    cfg.ensure_private_directories()

    a = HinataAssistant(cfg, llm_enabled=False)
    try:
        print("HINATA hero workflow demo (no model)")
        print("=" * 40)
        print()
        print("1) Index sample workspace")
        pending = a.process_text(f"index folder {sample}")
        print(f"Request: index folder {sample}")
        print(f"Response: {pending.text}")
        if pending.action is not None:
            result = a.resume(pending.action)
            print(f"Confirmed: {result.text}")
        print()

        print("2) List indexed knowledge")
        listed = a.process_text("list knowledge")
        print("Request: list knowledge")
        print(f"Response: {listed.text}")
        print()

        print("3) Search for onboarding checklist")
        search = a.process_text("search knowledge for onboarding checklist")
        print("Request: search knowledge for onboarding checklist")
        print(f"Response: {search.text}")
        print()

        print("4) Search for backup retention policy")
        search2 = a.process_text("search knowledge for backup retention policy")
        print("Request: search knowledge for backup retention policy")
        print(f"Response: {search2.text}")
        print()

        print("5) Ask knowledge (no-model grounded fallback)")
        answer = a.process_text("ask knowledge what is the backup policy?")
        print("Request: ask knowledge what is the backup policy?")
        print(f"Response: {answer.text}")
        print()

        print("6) Ask a plain question (smart no-model fallback)")
        plain = a.process_text("what is the backup policy?")
        print("Request: what is the backup policy?")
        print(f"Response: {plain.text}")
        print()

        print("Demo complete. Data was stored in a temporary directory and not kept.")
        return 0
    finally:
        a.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
