# Release checklist

This project is alpha. Do not publish a release until the checks below are green.

## Before tagging

- [ ] `python scripts/run_tests.py` passes on Linux.
- [ ] `python scripts/smoke_test.py` passes (cross-platform no-model smoke).
- [ ] `ruff check hinata tests scripts` passes.
- [ ] `mypy hinata` passes.
- [ ] Windows smoke run completed on a real Windows 11 machine (`powershell -ExecutionPolicy Bypass -File .\scripts\smoke_windows.ps1`), plus manual checks: startup, `--no-llm`, web UI, one model chat, one approval-gated action.
- [ ] `python -m hinata doctor` output reviewed on target machine.
- [ ] `CHANGELOG.md` updated with the version and date.
- [ ] Version bumped in `pyproject.toml` and `hinata/__init__.py`.
- [ ] No secrets, local DBs, model weights, or user data in the tree.

## Build artifacts

```bash
python scripts/build_release_artifacts.py --version X.Y.Z
```

This creates `dist/` artifacts and `SHA256SUMS.txt`.

## Tag and publish

```bash
git tag -a vX.Y.Z -m "HINATA vX.Y.Z"
git push origin vX.Y.Z
```

Create a GitHub Release with:
- release notes (`docs/RELEASE_NOTES_0.1.0.md` or version-specific copy)
- `SHA256SUMS.txt`
- source zip/tar.gz (and signed binaries only if they were built and tested)

Example (GitHub CLI):

```bash
gh release create vX.Y.Z dist/* --title "HINATA vX.Y.Z" --notes-file docs/RELEASE_NOTES_0.1.0.md
```

## After release

- [ ] Verify the release download/checksums.
- [ ] Smoke test the downloaded artifact on a clean machine.
- [ ] Open/close milestone issues.
