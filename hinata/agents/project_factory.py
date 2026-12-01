"""Stateful Project Factory 2.0, iterative repair loop, reproducible release packaging, and gated local staging deploy."""

from __future__ import annotations

import gzip
import hashlib
import hmac
import io
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hinata.agents.reviewer import PolyglotVerifier
from hinata.core.errors import CancellationToken
from hinata.database.database import Database
from hinata.security.redaction import redact_text, redact_value
from hinata.security.subprocess_guard import clean_subprocess_env

PROJECT_STATES = frozenset(
    {
        "SCAFFOLDED",
        "TESTING",
        "REPAIRING",
        "VERIFIED",
        "FAILED",
        "PACKAGED",
        "DEPLOYED",
    }
)

_EXCLUDED_DIR_NAMES = frozenset(
    {".git", "__pycache__", ".venv", "venv", "node_modules", ".mypy_cache", ".ruff_cache", ".pytest_cache", "dist", "build"}
)
_EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo", ".env", ".pem", ".key"})


@dataclass(slots=True)
class RepairIterationRecord:
    round_index: int
    tests_ok: bool
    polyglot_ok: bool
    diagnosis: str
    patched_files: list[str] = field(default_factory=list)
    failure_excerpt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "round_index": self.round_index,
            "tests_ok": self.tests_ok,
            "polyglot_ok": self.polyglot_ok,
            "diagnosis": self.diagnosis,
            "patched_files": self.patched_files,
            "failure_excerpt": self.failure_excerpt,
        }


class ProjectFactory:
    """Persistent multi-iteration project builder, verifier, packager, and local deployer."""

    _SIGNING_SECRET_NAME = "project_release_signing_key_hex"

    def __init__(
        self,
        database: Database,
        *,
        files: Any,
        llm: Any | None = None,
        secrets_store: Any | None = None,
    ) -> None:
        self.database = database
        self.files = files
        self.llm = llm
        if secrets_store is None:
            from hinata.security.local_protection import LocalVault
            secrets_store = LocalVault(database.path.parent, enabled=True)
        self.secrets_store = secrets_store
        self._fallback_key = secrets.token_bytes(32)

    # ------------------------------------------------- signing key management
    def _signing_seed(self) -> bytes:
        """Derive a stable Ed25519 seed from the owner-only vault master key."""
        if callable(getattr(self.secrets_store, "ensure_key", None)):
            master = self.secrets_store.ensure_key()
            return hmac.new(master, b"hinata-ed25519-release-v1", hashlib.sha256).digest()
        # Duck-typed: only stores that implement get_secret/set_secret reach
        # this branch; LocalVault (ensure_key) is handled above.
        get_secret = getattr(self.secrets_store, "get_secret", None)
        set_secret = getattr(self.secrets_store, "set_secret", None)
        if self.secrets_store is not None and callable(get_secret) and callable(set_secret):
            existing = get_secret(self._SIGNING_SECRET_NAME)
            if existing:
                try:
                    seed = bytes.fromhex(str(existing).strip())
                except ValueError:
                    seed = str(existing).encode("utf-8")
                if len(seed) == 32:
                    return seed
            generated = secrets.token_bytes(32)
            try:
                set_secret(self._SIGNING_SECRET_NAME, generated.hex())
                return generated
            except Exception as exc:
                raise RuntimeError("A persistent private signing key could not be stored") from exc
        return self._fallback_key

    def _signing_key(self) -> bytes:
        """Legacy HMAC key retained for signed audit-checkpoint compatibility."""
        if callable(getattr(self.secrets_store, "ensure_key", None)):
            master = self.secrets_store.ensure_key()
            return hmac.new(master, self._SIGNING_SECRET_NAME.encode("utf-8"), hashlib.sha256).digest()
        return self._signing_seed()

    # ------------------------------------------------- project registry
    def upsert_project(
        self,
        *,
        name: str,
        root_path: Path,
        template: str = "python_cli",
        state: str = "SCAFFOLDED",
        test_status: str = "untested",
        architecture: dict[str, Any] | None = None,
        dependencies: list[str] | None = None,
        acceptance: dict[str, Any] | None = None,
    ) -> str:
        resolved = str(root_path.resolve())
        row = self.database.fetch_one(
            "SELECT project_id FROM project_records WHERE root_path = ? LIMIT 1",
            (resolved,),
        )
        pid = str(row["project_id"]) if row else f"proj-{uuid.uuid4().hex[:12]}"
        arch_json = json.dumps(redact_value(architecture or {}), ensure_ascii=False)[:4000]
        deps_json = json.dumps(redact_value(dependencies or []), ensure_ascii=False)[:2000]
        acc_json = json.dumps(redact_value(acceptance or {}), ensure_ascii=False)[:4000]
        if row:
            self.database.execute(
                """UPDATE project_records
                   SET name = ?, template = ?, state = ?, last_test_status = ?,
                       architecture_json = CASE WHEN ? != '{}' THEN ? ELSE architecture_json END,
                       dependencies_json = CASE WHEN ? != '[]' THEN ? ELSE dependencies_json END,
                       acceptance_json = ?, updated_at = datetime('now')
                   WHERE project_id = ?""",
                (
                    name[:120],
                    template[:64],
                    state[:40],
                    test_status[:80],
                    arch_json,
                    arch_json,
                    deps_json,
                    deps_json,
                    acc_json,
                    pid,
                ),
            )
        else:
            self.database.execute(
                """INSERT INTO project_records(
                    project_id, name, root_path, template, state, last_test_status,
                    architecture_json, dependencies_json, acceptance_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    pid,
                    name[:120],
                    resolved,
                    template[:64],
                    state[:40],
                    test_status[:80],
                    arch_json,
                    deps_json,
                    acc_json,
                ),
            )
        return pid

    def list_projects(self, limit: int = 25) -> list[dict[str, Any]]:
        rows = self.database.fetch_all(
            "SELECT * FROM project_records ORDER BY updated_at DESC LIMIT ?",
            (max(1, min(limit, 100)),),
        )
        return [redact_value(dict(r)) for r in rows]

    # ------------------------------------------------- git safety & test runner
    @staticmethod
    def check_git_clean(project_dir: Path) -> tuple[bool, str]:
        """Inspect git working tree status if project_dir is inside a git repo."""
        git_marker = project_dir / ".git"
        if not git_marker.exists():
            return True, "not_a_git_repo"
        try:
            proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(project_dir),
                env=clean_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if proc.returncode != 0:
                return True, "git_unavailable"
            dirty_lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
            if dirty_lines:
                return False, f"{len(dirty_lines)} uncommitted path(s) in git working tree"
            return True, "clean"
        except (OSError, subprocess.SubprocessError):
            return True, "git_check_skipped"

    @staticmethod
    def run_isolated_tests(project_dir: Path, timeout_seconds: int = 25) -> dict[str, Any]:
        tests_dir = project_dir / "tests"
        has_py_tests = tests_dir.is_dir() and any(tests_dir.rglob("test*.py"))
        if not has_py_tests and not any(project_dir.glob("test_*.py")):
            return {
                "executed": False,
                "passed": True,
                "returncode": 0,
                "output": "No Python unittest suite present; relying on polyglot structural verification.",
            }
        start_dir = "tests" if has_py_tests else "."
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-m", "unittest", "discover", "-s", start_dir, "-t", "."],
                cwd=str(project_dir),
                env=clean_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=max(5, min(int(timeout_seconds), 60)),
                check=False,
            )
            combined = redact_text(((proc.stdout or "") + "\n" + (proc.stderr or "")).strip())[-3000:]
            return {
                "executed": True,
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "output": combined,
            }
        except subprocess.TimeoutExpired:
            return {
                "executed": True,
                "passed": False,
                "returncode": -1,
                "output": f"Test suite timed out after {timeout_seconds}s",
            }

    @staticmethod
    def _collect_project_snapshot(project_dir: Path, max_files: int = 24) -> dict[str, str]:
        files_map: dict[str, str] = {}
        count = 0
        for dirpath, dirnames, filenames in os.walk(project_dir):
            dirnames[:] = [d for d in sorted(dirnames) if d not in _EXCLUDED_DIR_NAMES and not d.startswith(".")]
            for fname in sorted(filenames):
                fp = Path(dirpath) / fname
                if fp.is_symlink() or fp.suffix.lower() in _EXCLUDED_SUFFIXES:
                    continue
                try:
                    if fp.stat().st_size > 65536:
                        continue
                    rel = fp.relative_to(project_dir).as_posix()
                    files_map[rel] = fp.read_text(encoding="utf-8")
                    count += 1
                    if count >= max_files:
                        return files_map
                except (OSError, UnicodeDecodeError):
                    continue
        return files_map

    @staticmethod
    def _validate_and_apply_patches(
        project_dir: Path,
        patches: list[dict[str, Any]],
    ) -> tuple[list[str], dict[str, str | None]]:
        """Validate all candidate file writes stay strictly inside project_dir and capture rollback backup."""
        if not isinstance(patches, list) or not 1 <= len(patches) <= 8:
            raise ValueError("Repair patch batch must contain 1..8 file entries")
        root = project_dir.resolve()
        staged: list[tuple[Path, str, str]] = []
        for item in patches:
            if not isinstance(item, dict):
                raise ValueError("Each patch entry must be an object")
            rel = str(item.get("relative_path", "")).strip().replace("\\", "/").lstrip("/")
            content = item.get("content")
            if not rel or ".." in Path(rel).parts or rel.startswith(".git/") or rel == ".git":
                raise ValueError(f"Forbidden repair path: {rel!r}")
            if not isinstance(content, str) or len(content.encode("utf-8")) > 131072:
                raise ValueError(f"Invalid or oversized repair content for {rel!r}")
            dest = (root / rel).resolve()
            if root not in dest.parents:
                raise ValueError(f"Repair path escapes project root: {rel!r}")
            if dest.exists() and dest.is_symlink():
                raise ValueError(f"Refusing symlink target in repair patch: {rel!r}")
            staged.append((dest, rel, content))

        backups: dict[str, str | None] = {}
        patched_rels: list[str] = []
        for dest, rel, content in staged:
            backups[rel] = dest.read_text(encoding="utf-8") if dest.is_file() else None
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            patched_rels.append(rel)
        return patched_rels, backups

    @staticmethod
    def _restore_backups(project_dir: Path, backups: dict[str, str | None]) -> None:
        root = project_dir.resolve()
        for rel, original in backups.items():
            target = (root / rel).resolve()
            if root not in target.parents:
                continue
            if original is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(original, encoding="utf-8")

    def _propose_repair_patches(
        self,
        *,
        project_dir: Path,
        goal: str,
        test_report: dict[str, Any],
        polyglot_report: dict[str, Any],
        round_index: int,
        cancel_token: CancellationToken | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        if self.llm is None:
            return "No coder model configured for autonomous patch synthesis.", []
        snapshot = self._collect_project_snapshot(project_dir)
        prompt = {
            "goal": str(goal)[:800],
            "round_index": round_index,
            "test_failure": redact_value(test_report),
            "polyglot_issues": redact_value(polyglot_report.get("issues", [])),
            "project_files": snapshot,
            "required_json_schema": {
                "diagnosis": "concise root-cause analysis",
                "patches": [{"relative_path": "path/inside/project.py", "content": "full updated file text"}],
            },
        }
        raw = self.llm.complete(
            [{"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}],
            system=(
                "You are HINATA ProjectFactory Repair Engineer. Inspect the failing test output and polyglot issues, "
                "diagnose the exact root cause, and return ONLY valid JSON with 'diagnosis' and 'patches' "
                "(1..8 complete replacement files strictly inside the project). Never include markdown fences or <think> tags."
            ),
            temperature=0.0,
            role="coder",
            json_mode=True,
            cancel_token=cancel_token,
        )
        cleaned = str(raw).strip()
        if "<think>" in cleaned.lower():
            raise ValueError("Reasoning trace leaked into repair patch response")
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("Repair response must be a JSON object")
        diagnosis = str(parsed.get("diagnosis", "Applied model-generated repair patch.")).strip()[:500]
        patches = parsed.get("patches", [])
        if not isinstance(patches, list):
            raise ValueError("Repair 'patches' must be a list")
        return diagnosis, patches

    # ------------------------------------------------- iterative project loop
    def iterate_project(
        self,
        *,
        path: str,
        goal: str = "Verify and repair project until tests and polyglot checks pass",
        patches: list[dict[str, Any]] | None = None,
        max_rounds: int = 3,
        allow_dirty: bool = False,
        cancel_token: CancellationToken | None = None,
    ) -> dict[str, Any]:
        """Run iterative patch -> test -> polyglot verify -> repair loop with rollback safety."""
        project_dir = self.files.resolve(path, must_exist=True)
        if not project_dir.is_dir():
            raise ValueError("Project path must be an existing directory")
        clean_git, git_note = self.check_git_clean(project_dir)
        if not clean_git and not allow_dirty:
            raise PermissionError(
                f"Refusing to modify dirty git repository ({git_note}); commit/stash first or set allow_dirty=true"
            )

        rounds_cap = max(1, min(int(max_rounds), 5))
        initial_backups: dict[str, str | None] = {}
        applied_initial: list[str] = []
        if patches:
            applied_initial, initial_backups = self._validate_and_apply_patches(project_dir, patches)

        history: list[dict[str, Any]] = []
        verified = False
        final_tests: dict[str, Any] = {}
        final_polyglot: dict[str, Any] = {}

        for rnd in range(1, rounds_cap + 1):
            if cancel_token is not None:
                cancel_token.check()
            test_rep = self.run_isolated_tests(project_dir)
            poly_rep = PolyglotVerifier(self.files).verify_path(str(project_dir))
            final_tests = test_rep
            final_polyglot = poly_rep

            if test_rep["passed"] and poly_rep["valid"]:
                verified = True
                history.append(
                    RepairIterationRecord(
                        round_index=rnd,
                        tests_ok=True,
                        polyglot_ok=True,
                        diagnosis="All isolated tests and polyglot checks passed.",
                        patched_files=applied_initial if rnd == 1 else [],
                    ).to_dict()
                )
                break

            failure_excerpt = (
                str(test_rep.get("output", ""))[:400]
                if not test_rep["passed"]
                else "; ".join(
                    str(issue.get("detail", issue)) if isinstance(issue, dict) else str(issue)
                    for issue in poly_rep.get("issues", [])[:4]
                )
            )
            if rnd == rounds_cap:
                history.append(
                    RepairIterationRecord(
                        round_index=rnd,
                        tests_ok=bool(test_rep["passed"]),
                        polyglot_ok=bool(poly_rep["valid"]),
                        diagnosis="Exhausted repair rounds with remaining verification failures.",
                        failure_excerpt=failure_excerpt,
                    ).to_dict()
                )
                break

            try:
                diagnosis, candidate_patches = self._propose_repair_patches(
                    project_dir=project_dir,
                    goal=goal,
                    test_report=test_rep,
                    polyglot_report=poly_rep,
                    round_index=rnd,
                    cancel_token=cancel_token,
                )
                if not candidate_patches:
                    history.append(
                        RepairIterationRecord(
                            round_index=rnd,
                            tests_ok=bool(test_rep["passed"]),
                            polyglot_ok=bool(poly_rep["valid"]),
                            diagnosis=diagnosis,
                            failure_excerpt=failure_excerpt,
                        ).to_dict()
                    )
                    break
                patched_files, round_backups = self._validate_and_apply_patches(project_dir, candidate_patches)
                for k, v in round_backups.items():
                    initial_backups.setdefault(k, v)
                history.append(
                    RepairIterationRecord(
                        round_index=rnd,
                        tests_ok=bool(test_rep["passed"]),
                        polyglot_ok=bool(poly_rep["valid"]),
                        diagnosis=diagnosis,
                        patched_files=patched_files,
                        failure_excerpt=failure_excerpt,
                    ).to_dict()
                )
            except Exception as exc:
                if cancel_token is not None and cancel_token.is_cancelled:
                    if initial_backups:
                        self._restore_backups(project_dir, initial_backups)
                    raise
                history.append(
                    RepairIterationRecord(
                        round_index=rnd,
                        tests_ok=bool(test_rep["passed"]),
                        polyglot_ok=bool(poly_rep["valid"]),
                        diagnosis=f"Repair synthesis aborted: {str(exc)[:220]}",
                        failure_excerpt=failure_excerpt,
                    ).to_dict()
                )
                break

        rolled_back = False
        if not verified and initial_backups:
            self._restore_backups(project_dir, initial_backups)
            rolled_back = True

        project_id = self.upsert_project(
            name=project_dir.name,
            root_path=project_dir,
            state="VERIFIED" if verified else "FAILED",
            test_status="passed" if verified else "failed",
            acceptance={
                "verified": verified,
                "rounds_executed": len(history),
                "tests_passed": bool(final_tests.get("passed")),
                "polyglot_passed": bool(final_polyglot.get("valid")),
            },
        )
        return {
            "project_id": project_id,
            "path": str(project_dir),
            "verified": verified,
            "rolled_back_unverified_repairs": rolled_back,
            "git_status": git_note,
            "rounds": history,
            "tests": final_tests,
            "polyglot": final_polyglot,
        }

    # ------------------------------------------------- reproducible release & SBOM
    @staticmethod
    def _extract_dependencies(project_dir: Path) -> list[dict[str, str]]:
        deps: list[dict[str, str]] = []
        pkg_json = project_dir / "package.json"
        if pkg_json.is_file():
            try:
                data = json.loads(pkg_json.read_text(encoding="utf-8"))
                for sec in ("dependencies", "devDependencies"):
                    for name, ver in sorted((data.get(sec) or {}).items()):
                        deps.append({"ecosystem": "npm", "name": str(name), "version": str(ver)})
            except (OSError, json.JSONDecodeError):
                pass
        req_txt = project_dir / "requirements.txt"
        if req_txt.is_file():
            try:
                for line in req_txt.read_text(encoding="utf-8").splitlines():
                    s = line.strip()
                    if s and not s.startswith("#"):
                        deps.append({"ecosystem": "pypi", "name": s, "version": "pinned_or_spec"})
            except OSError:
                pass
        pyproj = project_dir / "pyproject.toml"
        if pyproj.is_file():
            try:
                import tomllib

                pdata = tomllib.loads(pyproj.read_text(encoding="utf-8"))
                for item in (pdata.get("project", {}).get("dependencies") or []):
                    deps.append({"ecosystem": "pypi", "name": str(item), "version": "pyproject"})
            except Exception:
                pass
        return deps

    def package_project(
        self,
        *,
        path: str,
        version: str = "0.1.0",
        output_dir: str = "",
        require_verified: bool = True,
    ) -> dict[str, Any]:
        """Build a reproducible .tar.gz archive + SBOM + HMAC-SHA256 signed provenance manifest."""
        project_dir = self.files.resolve(path, must_exist=True)
        if not project_dir.is_dir():
            raise ValueError("Project path must be an existing directory")
        clean_version = "".join(ch for ch in version.strip() if ch.isalnum() or ch in {".", "-", "_"})[:40]
        if not clean_version:
            raise ValueError("Release version must be non-empty alphanumeric/semver")

        poly_rep = PolyglotVerifier(self.files).verify_path(str(project_dir))
        test_rep = self.run_isolated_tests(project_dir)
        if require_verified and (not poly_rep["valid"] or not test_rep["passed"]):
            raise RuntimeError(
                "Refusing to package unverified project: isolated tests or polyglot verification failed"
            )

        out_root = (
            self.files.resolve(output_dir, must_exist=False)
            if output_dir.strip()
            else (project_dir / "releases")
        )
        out_root.mkdir(parents=True, exist_ok=True)

        # Collect deterministic sorted file inventory (excluding releases/output_dir itself)
        file_entries: list[dict[str, Any]] = []
        raw_files: list[tuple[str, Path]] = []
        out_resolved = out_root.resolve()
        for dirpath, dirnames, filenames in os.walk(project_dir):
            cur_dir = Path(dirpath).resolve()
            if cur_dir == out_resolved or out_resolved in cur_dir.parents:
                dirnames[:] = []
                continue
            dirnames[:] = [
                d for d in sorted(dirnames)
                if d not in _EXCLUDED_DIR_NAMES and d != "releases" and not d.startswith(".")
            ]
            for fname in sorted(filenames):
                fp = Path(dirpath) / fname
                if fp.is_symlink() or fp.suffix.lower() in _EXCLUDED_SUFFIXES:
                    continue
                rel = fp.relative_to(project_dir).as_posix()
                raw_files.append((rel, fp))

        raw_files.sort(key=lambda item: item[0])
        if not raw_files:
            raise ValueError("Cannot package an empty project directory")

        slug = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in project_dir.name).strip("_") or "app"
        archive_name = f"{slug}-{clean_version}.tar.gz"
        archive_path = out_root / archive_name
        sbom_path = out_root / f"{slug}-{clean_version}.sbom.json"
        manifest_path = out_root / f"{slug}-{clean_version}.provenance.json"

        # Build deterministic tar stream with mtime=0, uid=0, gid=0, gzip mtime=0
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            for rel, fp in raw_files:
                payload = fp.read_bytes()
                digest = hashlib.sha256(payload).hexdigest()
                file_entries.append({"path": rel, "size": len(payload), "sha256": digest})
                info = tarfile.TarInfo(name=rel)
                info.size = len(payload)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o755 if os.access(fp, os.X_OK) else 0o644
                tf.addfile(info, io.BytesIO(payload))

        gz_buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, mtime=0) as gz:
            gz.write(tar_buf.getvalue())
        archive_bytes = gz_buf.getvalue()
        archive_sha256 = hashlib.sha256(archive_bytes).hexdigest()
        archive_path.write_bytes(archive_bytes)

        dependencies = self._extract_dependencies(project_dir)
        sbom = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "version": 1,
            "metadata": {
                "component": {
                    "type": "application",
                    "name": slug,
                    "version": clean_version,
                    "hashes": [{"alg": "SHA-256", "content": archive_sha256}],
                }
            },
            "components": dependencies,
            "files": file_entries,
        }
        sbom_bytes = json.dumps(sbom, indent=2, sort_keys=True).encode("utf-8")
        sbom_sha256 = hashlib.sha256(sbom_bytes).hexdigest()
        sbom_path.write_bytes(sbom_bytes)

        unsigned_manifest = {
            "schema": "hinata.release.provenance.v1",
            "project_name": slug,
            "version": clean_version,
            "archive_file": archive_path.name,
            "archive_sha256": archive_sha256,
            "archive_size": len(archive_bytes),
            "sbom_file": sbom_path.name,
            "sbom_sha256": sbom_sha256,
            "file_count": len(file_entries),
            "files": file_entries,
            "verification": {
                "tests_passed": bool(test_rep["passed"]),
                "polyglot_passed": bool(poly_rep["valid"]),
                "checked_files": int(poly_rep["files_checked"]),
            },
        }
        from hinata.security.release_signing import public_key, sign

        unsigned_manifest["public_key"] = public_key(self._signing_seed())
        canonical_payload = json.dumps(unsigned_manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signature = sign(canonical_payload, self._signing_seed())
        signature_scheme = "ed25519-openssl-v1"
        signed_manifest = {
            **unsigned_manifest,
            "signature_scheme": signature_scheme,
            "signature": signature,
        }
        manifest_path.write_text(json.dumps(signed_manifest, indent=2, sort_keys=True), encoding="utf-8")

        project_id = self.upsert_project(
            name=slug,
            root_path=project_dir,
            state="PACKAGED",
            test_status="passed" if test_rep["passed"] else "unverified",
            dependencies=[f"{d['ecosystem']}:{d['name']}" for d in dependencies],
            acceptance=unsigned_manifest["verification"],
        )
        release_id = f"rel-{uuid.uuid4().hex[:12]}"
        self.database.execute(
            """INSERT INTO project_releases(
                release_id, project_id, version, archive_path, archive_sha256,
                sbom_path, manifest_path, manifest_json, signature_scheme, signature, verified
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (
                release_id,
                project_id,
                clean_version,
                str(archive_path),
                archive_sha256,
                str(sbom_path),
                str(manifest_path),
                json.dumps(signed_manifest, sort_keys=True),
                signature_scheme,
                signature,
            ),
        )
        return {
            "release_id": release_id,
            "project_id": project_id,
            "version": clean_version,
            "archive_path": str(archive_path),
            "archive_sha256": archive_sha256,
            "sbom_path": str(sbom_path),
            "manifest_path": str(manifest_path),
            "signature_scheme": signature_scheme,
            "signature": signature,
            "public_key": unsigned_manifest["public_key"],
            "file_count": len(file_entries),
        }

    def verify_release(self, *, manifest_path: str, trusted_public_key: str = "") -> dict[str, Any]:
        """Independently verify provenance signature, SBOM digest, archive SHA-256, and member digests."""
        mpath = self.files.resolve(manifest_path, must_exist=True)
        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"verified": False, "reason": f"Invalid provenance JSON: {exc}"}
        if not isinstance(manifest, dict) or manifest.get("schema") != "hinata.release.provenance.v1":
            return {"verified": False, "reason": "Unsupported provenance schema"}

        sig = str(manifest.get("signature", ""))
        scheme = str(manifest.get("signature_scheme", ""))
        if not sig:
            return {"verified": False, "reason": "Missing signature"}

        unsigned = {k: v for k, v in manifest.items() if k not in {"signature", "signature_scheme"}}
        canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if scheme == "ed25519-openssl-v1":
            from hinata.security.release_signing import public_key, verify
            supplied_key = str(manifest.get("public_key", ""))
            pinned_key = trusted_public_key.strip() or public_key(self._signing_seed())
            if not hmac.compare_digest(supplied_key, pinned_key):
                return {"verified": False, "reason": "Release public key does not match the supplied/pinned trust anchor"}
            if not verify(canonical, sig, supplied_key):
                return {"verified": False, "reason": "Ed25519 release signature verification failed"}
        elif scheme == "hmac-sha256-v1":
            expected_sig = hmac.new(self._signing_key(), canonical, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected_sig):
                return {"verified": False, "reason": "Legacy HMAC release signature mismatch"}
        else:
            return {"verified": False, "reason": "Missing or unsupported signature_scheme"}

        archive_path = self.files.resolve(str(mpath.parent / str(manifest.get("archive_file", ""))), must_exist=False)
        sbom_path = self.files.resolve(str(mpath.parent / str(manifest.get("sbom_file", ""))), must_exist=False)
        if not archive_path.is_file() or not sbom_path.is_file():
            return {"verified": False, "reason": "Referenced archive or SBOM file is missing"}

        actual_archive_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        if actual_archive_sha != str(manifest.get("archive_sha256", "")):
            return {"verified": False, "reason": "Archive SHA-256 digest mismatch"}

        actual_sbom_sha = hashlib.sha256(sbom_path.read_bytes()).hexdigest()
        if actual_sbom_sha != str(manifest.get("sbom_sha256", "")):
            return {"verified": False, "reason": "SBOM SHA-256 digest mismatch"}

        expected_files = {
            str(entry["path"]): str(entry["sha256"])
            for entry in (manifest.get("files") or [])
            if isinstance(entry, dict) and "path" in entry and "sha256" in entry
        }
        seen_files: dict[str, str] = {}
        try:
            with tarfile.open(archive_path, mode="r:gz") as tf:
                for member in tf.getmembers():
                    norm = member.name.replace("\\", "/").lstrip("/")
                    if not norm or ".." in Path(norm).parts or not member.isfile():
                        return {"verified": False, "reason": f"Unsafe or non-regular tar entry: {member.name}"}
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        return {"verified": False, "reason": f"Unreadable tar member: {norm}"}
                    seen_files[norm] = hashlib.sha256(extracted.read()).hexdigest()
        except (tarfile.TarError, OSError) as exc:
            return {"verified": False, "reason": f"Corrupt release archive: {exc}"}

        if seen_files != expected_files:
            return {"verified": False, "reason": "Archive member digests do not match signed manifest"}

        return {
            "verified": True,
            "project_name": manifest.get("project_name"),
            "version": manifest.get("version"),
            "archive_path": str(archive_path),
            "archive_sha256": actual_archive_sha,
            "file_count": len(seen_files),
        }

    # ------------------------------------------------- gated local staging deploy
    def deploy_project(
        self,
        *,
        manifest_path: str,
        staging_dir: str,
    ) -> dict[str, Any]:
        """Deploy a verified release into a sandboxed local staging directory with smoke-check & rollback."""
        ver = self.verify_release(manifest_path=manifest_path)
        if not ver.get("verified"):
            raise PermissionError(f"Refusing to deploy unverified release: {ver.get('reason')}")

        stage_root = self.files.resolve(staging_dir, must_exist=False)
        stage_root.mkdir(parents=True, exist_ok=True)
        pointer_file = stage_root / "current_release.json"
        previous_pointer: str | None = (
            pointer_file.read_text(encoding="utf-8") if pointer_file.is_file() else None
        )

        version = str(ver["version"])
        slot_dir = (stage_root / "slots" / f"{ver['project_name']}-{version}-{int(time.time())}").resolve()
        if stage_root.resolve() not in slot_dir.parents:
            raise ValueError("Invalid staging slot path")
        slot_dir.mkdir(parents=True, exist_ok=True)

        archive_path = Path(str(ver["archive_path"]))
        with tarfile.open(archive_path, mode="r:gz") as tf:
            for member in tf.getmembers():
                rel = member.name.replace("\\", "/").lstrip("/")
                dest = (slot_dir / rel).resolve()
                if slot_dir not in dest.parents or not member.isfile():
                    shutil.rmtree(slot_dir, ignore_errors=True)
                    raise ValueError(f"Unsafe archive entry blocked during staging deploy: {member.name}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    dest.write_bytes(src.read())

        # Post-deploy smoke verification
        smoke_poly = PolyglotVerifier(self.files).verify_path(str(slot_dir))
        smoke_tests = self.run_isolated_tests(slot_dir, timeout_seconds=20)
        if not smoke_poly["valid"] or not smoke_tests["passed"]:
            shutil.rmtree(slot_dir, ignore_errors=True)
            if previous_pointer is not None:
                pointer_file.write_text(previous_pointer, encoding="utf-8")
            raise RuntimeError("Staging smoke verification failed; rolled back deployment slot")

        pointer_payload = {
            "active_slot": str(slot_dir),
            "project_name": ver["project_name"],
            "version": version,
            "archive_sha256": ver["archive_sha256"],
            "deployed_at_epoch": round(time.time(), 3),
            "smoke_verified": True,
        }
        pointer_file.write_text(json.dumps(pointer_payload, indent=2, sort_keys=True), encoding="utf-8")
        self.database.execute(
            "UPDATE project_records SET state = 'DEPLOYED', updated_at = datetime('now') WHERE name = ?",
            (str(ver["project_name"]),),
        )
        return {
            "deployed": True,
            "staging_dir": str(stage_root),
            "active_slot": str(slot_dir),
            "pointer_file": str(pointer_file),
            "version": version,
            "smoke_verified": True,
        }

    def deploy_project_ssh(
        self, *, manifest_path: str, ssh_host: str, ssh_user: str, remote_dir: str,
        known_hosts_path: str, health_check_url: str, ssh_port: int = 22,
    ) -> dict[str, Any]:
        """Deploy over pinned SSH, probe a constrained health URL, and restore the prior pointer on failure."""
        import re
        from pathlib import PurePosixPath
        from urllib.parse import urlsplit

        verified = self.verify_release(manifest_path=manifest_path)
        if not verified.get("verified"):
            raise PermissionError(f"Refusing to deploy unverified release: {verified.get('reason')}")
        host = ssh_host.strip().rstrip(".")
        if (not host or len(host) > 253 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host)
                or ".." in host or any(not label or label.startswith("-") or label.endswith("-") for label in host.split("."))):
            raise ValueError("SSH host must be a hostname or IP literal without userinfo or shell characters")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", ssh_user):
            raise ValueError("SSH user contains unsupported characters")
        try:
            health = urlsplit(health_check_url)
            health_host = (health.hostname or "").lower().rstrip(".")
            health_port = health.port
        except (AttributeError, ValueError) as exc:
            raise ValueError("Health check URL is malformed") from exc
        local_hosts = {"localhost", "127.0.0.1"}
        allowed_health = (
            health.scheme == "https" and health_host == host.lower()
        ) or (
            health.scheme == "http" and health_host in local_hosts
        )
        if (not allowed_health or health.username or health.password or health.query or health.fragment
                or any(ord(char) < 32 for char in health_check_url)
                or (health_port is not None and not 1 <= health_port <= 65535)):
            raise ValueError("Health check must be HTTPS on the SSH host, or HTTP on localhost, without credentials, query, or fragment")
        if type(ssh_port) is not int or not 1 <= ssh_port <= 65535:
            raise ValueError("SSH port must be an integer from 1 to 65535")
        if (not remote_dir.startswith("/") or "//" in remote_dir
                or not re.fullmatch(r"/[A-Za-z0-9._/-]{1,500}", remote_dir)
                or any(part in {"", ".", ".."} for part in PurePosixPath(remote_dir).parts[1:])):
            raise ValueError("Remote staging directory must be an absolute normalized POSIX path")
        known_hosts = Path(known_hosts_path).expanduser()
        if known_hosts.is_symlink() or not known_hosts.is_file():
            raise ValueError("A regular, pre-provisioned known_hosts file is required")
        known_hosts = known_hosts.resolve(strict=True)
        ssh = shutil.which("ssh")
        scp = shutil.which("scp")
        if not ssh or not scp:
            raise RuntimeError("OpenSSH ssh and scp clients are required for SSH staging deploy")

        version = str(verified.get("version", ""))
        project = str(verified.get("project_name", ""))
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", project) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version):
            raise ValueError("Release identity contains an unsafe remote path component")
        local_archive = Path(str(verified["archive_path"]))
        digest = str(verified["archive_sha256"])
        slot_name = f"{project}-{version}-{uuid.uuid4().hex[:10]}"
        remote_slot = f"{remote_dir}/slots/{slot_name}"
        remote_upload = f"{remote_dir}/.hinata-upload-{uuid.uuid4().hex}.tar.gz"
        target = f"{ssh_user}@{host}"
        config_null = "NUL" if os.name == "nt" else "/dev/null"
        common = ["-F", config_null, "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                  "-oUserKnownHostsFile=" + str(known_hosts), "-oGlobalKnownHostsFile=" + config_null,
                  "-oCheckHostIP=yes", "-oConnectTimeout=10", "-oForwardAgent=no",
                  "-oClearAllForwardings=yes", "-oPermitLocalCommand=no", "-oProxyCommand=none",
                  "-oProxyJump=none"]
        env = clean_subprocess_env()
        for name in ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "HOME", "USERPROFILE"):
            if os.environ.get(name):
                env[name] = os.environ[name]

        def remote(command: str, *, timeout: float = 45.0) -> str:
            try:
                result = subprocess.run(
                    [ssh, *common, "-p", str(ssh_port), target, command], capture_output=True,
                    text=True, timeout=timeout, check=False, shell=False, env=env,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise RuntimeError(f"SSH staging operation failed: {type(exc).__name__}") from exc
            if result.returncode != 0:
                raise RuntimeError("SSH staging operation failed; the active remote release pointer was not intentionally changed")
            return result.stdout[:4000]

        root_q = shlex.quote(remote_dir)
        upload_q = shlex.quote(remote_upload)
        slot_q = shlex.quote(remote_slot)
        current_q = shlex.quote(remote_dir + "/current")
        remote(f"mkdir -p -- {root_q}/slots", timeout=15)
        marker = "__HINATA_NO_CURRENT__"
        previous_target = remote(
            f"if [ -L {current_q} ]; then readlink -- {current_q}; "
            f"elif [ ! -e {current_q} ]; then printf '{marker}\n'; else exit 44; fi", timeout=15,
        ).strip()
        if previous_target == marker:
            previous_target = ""
        elif previous_target:
            previous_parts = PurePosixPath(previous_target).parts
            expected_prefix = PurePosixPath(remote_dir).parts + ("slots",)
            if (not previous_target.startswith("/") or previous_parts[:len(expected_prefix)] != expected_prefix
                    or len(previous_parts) <= len(expected_prefix)
                    or any(part in {".", ".."} for part in previous_parts)
                    or "\n" in previous_target or "\r" in previous_target):
                raise RuntimeError("Remote current pointer is not a recognized release slot; refusing deployment")
        else:
            raise RuntimeError("Could not determine the existing remote current pointer; refusing deployment")

        try:
            copied = subprocess.run(
                [scp, *common, "-P", str(ssh_port), str(local_archive), f"{target}:{remote_upload}"],
                capture_output=True, text=True, timeout=120.0, check=False, shell=False, env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"SCP upload failed: {type(exc).__name__}") from exc
        if copied.returncode != 0:
            raise RuntimeError("SCP upload failed; no remote activation was attempted")
        digest_output = remote(f"sha256sum -- {upload_q}", timeout=30)
        remote_digest = digest_output.split()[0] if digest_output.split() else ""
        if not hmac.compare_digest(remote_digest, digest):
            remote(f"rm -f -- {upload_q}", timeout=10)
            raise RuntimeError("Remote archive digest mismatch; release was not activated")
        remote(f"mkdir -p -- {slot_q} && tar -xzf {upload_q} -C {slot_q} && test -d {slot_q}", timeout=90)
        try:
            remote(f"rm -f -- {upload_q}", timeout=10)
        except RuntimeError:
            pass

        # Remember the exact previous symlink target before switching; rollback is conditional
        # on current still pointing at this deployment, avoiding clobbering another operator.
        if previous_target:
            expected_current = f"test \"$(readlink -- {current_q})\" = {shlex.quote(previous_target)} && "
        else:
            expected_current = f"test ! -e {current_q} && test ! -L {current_q} && "
        activation = (
            expected_current
            + f"ln -sfn -- {slot_q} {root_q}/current.next && "
            + f"mv -Tf -- {root_q}/current.next {current_q}"
        )
        remote(activation, timeout=20)
        health_command = (
            "curl --silent --show-error --output /dev/null --write-out '%{http_code}' "
            "--connect-timeout 5 --max-time 15 --fail -- " + shlex.quote(health_check_url)
        )
        try:
            health_result = remote(health_command, timeout=25).strip()
            if not re.fullmatch(r"2[0-9][0-9]", health_result):
                raise RuntimeError("health endpoint did not return a successful 2xx status")
        except RuntimeError as health_error:
            if previous_target:
                prior_q = shlex.quote(previous_target)
                rollback = (
                    f"test \"$(readlink -- {current_q})\" = {slot_q} && "
                    f"ln -sfn -- {prior_q} {root_q}/current.rollback && "
                    f"mv -Tf -- {root_q}/current.rollback {current_q}"
                )
            else:
                rollback = f"test \"$(readlink -- {current_q})\" = {slot_q} && rm -f -- {current_q}"
            try:
                remote(rollback, timeout=20)
            except RuntimeError as rollback_error:
                self.database.execute(
                    "UPDATE project_releases SET deploy_target = ?, deploy_status = 'ROLLBACK_UNCONFIRMED' WHERE archive_sha256 = ?",
                    (f"ssh://{ssh_user}@{host}:{ssh_port}{remote_dir}", digest),
                )
                raise RuntimeError(
                    f"Remote health check failed ({health_error}); rollback also failed ({rollback_error}). "
                    "Inspect the remote current symlink before taking further action."
                ) from rollback_error
            self.database.execute(
                "UPDATE project_releases SET deploy_target = ?, deploy_status = 'ROLLED_BACK' WHERE archive_sha256 = ?",
                (f"ssh://{ssh_user}@{host}:{ssh_port}{remote_dir}", digest),
            )
            raise RuntimeError(
                f"Remote health check failed ({health_error}); previous release pointer was restored."
            ) from health_error

        target_name = f"ssh://{ssh_user}@{host}:{ssh_port}{remote_dir}"
        self.database.execute(
            "UPDATE project_releases SET deploy_target = ?, deploy_status = 'DEPLOYED' WHERE archive_sha256 = ?",
            (target_name, digest),
        )
        self.database.execute(
            "UPDATE project_records SET state = 'DEPLOYED', updated_at = datetime('now') WHERE name = ?",
            (project,),
        )
        return {
            "deployed": True, "target": target_name, "active_slot": remote_slot,
            "previous_slot": previous_target or None,
            "version": version, "archive_sha256": digest, "remote_digest_verified": True,
            "smoke_verified": True, "health_check_url": health_check_url,
            "health_check_status": health_result, "activation": "atomic-current-symlink",
            "rollback_available": True,
        }
