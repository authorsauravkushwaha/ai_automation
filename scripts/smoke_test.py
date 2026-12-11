"""Cross-platform smoke test for HINATA (no model required).

Runs a small set of real checks and prints a report. Exit code is non-zero
if any required check fails.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=REPO_ROOT, text=True, capture_output=True, **kwargs)


def main() -> int:
    results: list[dict[str, object]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        results.append({"check": name, "ok": ok, "detail": detail.strip()})
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}")
        if detail.strip():
            for line in detail.strip().splitlines()[:8]:
                print(f"  {line}")

    print("HINATA smoke test")
    print(f"Platform: {platform.platform()}")
    print(f"Python: {sys.version.split()[0]}")
    print(f"Repo: {REPO_ROOT}")
    print()

    # Version
    p = run([sys.executable, "-m", "hinata", "--version"])
    record("cli --version", p.returncode == 0 and "HINATA" in p.stdout, (p.stdout + p.stderr).strip())

    # Status
    p = run([sys.executable, "-m", "hinata", "status", "--no-model-check"])
    ok = p.returncode == 0
    detail = (p.stdout + p.stderr).strip()
    if ok:
        try:
            payload = json.loads(p.stdout)
            detail = f"version={payload.get('version')} keys={len(payload)}"
        except Exception as exc:
            ok = False
            detail = f"invalid JSON: {exc}"
    record("cli status --no-model-check", ok, detail)

    # Doctor (exit 2 = issues found, which is a valid diagnostic result)
    p = run([sys.executable, "-m", "hinata", "doctor"])
    doctor_ok = p.returncode in (0, 2) and "HINATA" in (p.stdout + p.stderr)
    record("cli doctor (diagnostic report produced)", doctor_ok, "\n".join((p.stdout + p.stderr).strip().splitlines()[:5]))

    # No-model hero demo
    p = run([sys.executable, "scripts/demo_hero_workflow.py"], timeout=120)
    ok = p.returncode == 0 and "Demo complete." in p.stdout and "Grounded local answer" in p.stdout
    record("hero workflow demo (no model)", ok, "\n".join((p.stdout + p.stderr).strip().splitlines()[-5:]))

    # Deterministic help
    code = r'''
import tempfile
from pathlib import Path
from hinata.config import load_config
from hinata.core.assistant import HinataAssistant
tmp = Path(tempfile.mkdtemp())
docs = tmp / 'Documents'
docs.mkdir()
cfg = load_config()
cfg.data_dir = tmp / '.hinata'
cfg.security.allowed_roots = [docs]
cfg.ensure_private_directories()
cfg.ollama.enabled = False
a = HinataAssistant(cfg, llm_enabled=False)
try:
    r = a.process_text('help')
    assert r.status == 'completed'
    assert 'HINATA' in r.text
    print('ok')
finally:
    a.close()
'''
    p = run([sys.executable, "-c", code], timeout=120)
    record("deterministic help command", p.returncode == 0 and "ok" in p.stdout, (p.stdout + p.stderr).strip())

    # Web UI build
    code = r'''
import tempfile
from pathlib import Path
from hinata.config import load_config
from hinata.core.assistant import HinataAssistant
from hinata.web.server import build_server
tmp = Path(tempfile.mkdtemp())
docs = tmp / 'Documents'
docs.mkdir()
cfg = load_config()
cfg.data_dir = tmp / '.hinata'
cfg.security.allowed_roots = [docs]
cfg.ensure_private_directories()
cfg.ollama.enabled = False
a = HinataAssistant(cfg, llm_enabled=False)
try:
    server = build_server(a, host='127.0.0.1', port=0)
    print('ok')
finally:
    a.close()
'''
    p = run([sys.executable, "-c", code], timeout=120)
    record("web UI server builds", p.returncode == 0 and "ok" in p.stdout, (p.stdout + p.stderr).strip())

    # Eval harness self-test (mock only, NOT model quality)
    eval_out = Path(tempfile.mkdtemp()) / "mock-eval.json"
    p = run([sys.executable, "scripts/evaluate_ultron_local.py", "--mock", "--repeat", "1", "--corpus", "evals/ultron-local-v1.json", "--output", str(eval_out)], timeout=120)
    ok = p.returncode == 0 and "MOCK HARNESS SELF-TEST" in p.stdout and eval_out.exists()
    detail = "\n".join((p.stdout + p.stderr).strip().splitlines()[-3:])
    shutil.rmtree(eval_out.parent, ignore_errors=True)
    record("eval harness self-test (mock, not model quality)", ok, detail)

    # Release artifact build
    p = run([sys.executable, "scripts/build_release_artifacts.py", "--version", "0.0.0-smoke"], timeout=120)
    # clean up created dist
    dist = REPO_ROOT / "dist"
    sums = dist / "SHA256SUMS.txt"
    ok = p.returncode == 0 and sums.exists()
    if ok:
        shutil.rmtree(dist, ignore_errors=True)
    record("release artifacts build", ok, (p.stdout + p.stderr).strip())

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    print()
    print(f"Result: {passed}/{total} checks passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
