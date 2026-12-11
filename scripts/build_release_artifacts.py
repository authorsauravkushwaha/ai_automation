"""Build simple release artifacts (source archive + SHA256SUMS).

This does NOT publish a release. It prepares local artifacts for review.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".mypy_cache", ".ruff_cache",
    ".pytest_cache", "build", "dist", ".idea", ".vscode", "models", "data",
    ".hinata", "node_modules", "eval-results", "qt-shim",
}
EXCLUDE_FILES = {
    ".DS_Store", "Thumbs.db", ".coverage", "ui-preview.png",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".db", ".db-shm", ".db-wal", ".log"}


def should_include(rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return False
    if rel.name in EXCLUDE_FILES:
        return False
    if rel.suffix in EXCLUDE_SUFFIXES:
        return False
    # Generated sandbox configs contain local host paths.
    if rel.suffix == ".wsb":
        return False
    return True


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build(version: str) -> list[Path]:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    base = f"hinata-local-assistant-{version}"
    zip_path = dist / f"{base}-source.zip"
    tar_path = dist / f"{base}-source.tar.gz"

    files = [p for p in ROOT.rglob("*") if p.is_file() and should_include(p.relative_to(ROOT))]
    files.sort()

    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, f"{base}/{p.relative_to(ROOT).as_posix()}")

    if tar_path.exists():
        tar_path.unlink()
    with tarfile.open(tar_path, "w:gz") as t:
        for p in files:
            t.add(p, f"{base}/{p.relative_to(ROOT).as_posix()}")

    sums = dist / "SHA256SUMS.txt"
    lines = []
    for p in [zip_path, tar_path]:
        lines.append(f"{sha256(p)}  {p.name}")
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [zip_path, tar_path, sums]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="0.1.0")
    args = parser.parse_args()
    artifacts = build(args.version)
    print("Built release artifacts:")
    for p in artifacts:
        print(f"  {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
