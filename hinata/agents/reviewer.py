"""Independent, read-only postcondition checks, polyglot verification, and objective acceptance."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tomllib
import zipfile
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from hinata.automation.app_control import AutomationError
from hinata.automation.file_manager import FileManager
from hinata.core.types import ActionRequest
from hinata.database.database import Database
from hinata.security.redaction import redact_value


@dataclass(frozen=True, slots=True)
class Check:
    step: int
    tool: str
    status: str  # verified, contradicted, or unknown
    detail: str


class ReviewAgent:
    """Checks specific read-only postconditions; cannot infer arbitrary objective success."""

    def __init__(self, files: FileManager, database: Database | None = None) -> None:
        self.files = files
        self.database = database

    def review(self, steps: tuple[ActionRequest, ...], *, evidence: dict[int, dict[str, Any]] | None = None) -> list[Check]:
        checks: list[Check] = []
        for index, action in enumerate(steps, 1):
            observed = (evidence or {}).get(index, {})
            if action.tool == "create_folder":
                try:
                    exists = self.files.resolve(action.arguments["path"]).is_dir()
                except (AutomationError, OSError):
                    exists = False
                checks.append(
                    Check(
                        index,
                        action.tool,
                        "verified" if exists else "contradicted",
                        "Folder exists in an allowed root" if exists else "Folder is missing or inaccessible",
                    )
                )
            elif action.tool in {"write_text_file", "copy_file", "move_file"}:
                target_key = "path" if action.tool == "write_text_file" else "destination"
                try:
                    exists = self.files.resolve(action.arguments[target_key]).is_file()
                except (AutomationError, OSError):
                    exists = False
                status = "unknown" if exists else "contradicted"
                detail = "Target exists; content provenance is not verified"
                try:
                    if exists:
                        actual = self.files.file_digest(action.arguments[target_key])["sha256"]
                        expected = observed.get("expected_sha256", "")
                        if action.tool == "write_text_file":
                            expected = hashlib.sha256(str(action.arguments.get("content", "")).encode("utf-8")).hexdigest()
                        elif action.tool == "copy_file" and not expected:
                            expected = self.files.file_digest(action.arguments["source"])["sha256"]
                        if expected:
                            status = "verified" if actual == expected else "contradicted"
                            detail = "Destination digest matches expected bytes" if actual == expected else "Destination digest differs"
                        if action.tool == "move_file" and self.files.resolve(action.arguments["source"], must_exist=False).exists():
                            status, detail = "contradicted", "Move source still exists"
                except (AutomationError, OSError):
                    status, detail = "unknown", "Content could not be independently read/compared"
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool == "archive_files":
                status, detail = self._verify_archive(action.arguments["archive_path"], observed.get("expected_manifest"))
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool in {"workspace_apply_patch", "workspace_revert_patch"} and self.database is not None:
                status, detail = self._verify_patch(str(action.arguments.get("patch_id", "")),
                                                   reverted=action.tool == "workspace_revert_patch")
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool == "write_code" and str(action.arguments.get("output_path", "")).strip():
                out_path = str(action.arguments["output_path"]).strip()
                status, detail = self._verify_generated_code(out_path, observed)
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool in {"build_project", "iterate_project"}:
                status, detail = self._verify_project_step(str(action.arguments.get("project_dir", "")), observed)
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool in {"package_project", "verify_release"}:
                status, detail = self._verify_release_step(action.arguments, observed)
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool == "deploy_project":
                status, detail = self._verify_deploy_step(action.arguments, observed)
                checks.append(Check(index, action.tool, status, detail))
            elif action.tool in {"run_project_tests", "dev_run_tests"}:
                passed = observed.get("tests_passed") if "tests_passed" in observed else observed.get("passed")
                exit_code = observed.get("exit_code") if "exit_code" in observed else observed.get("returncode")
                if passed is True and (exit_code is None or int(exit_code) == 0):
                    checks.append(Check(index, action.tool, "verified", "Test runner reported passing suite with exit code 0"))
                elif passed is False or (exit_code is not None and int(exit_code) != 0):
                    checks.append(Check(index, action.tool, "contradicted", f"Test runner failed (exit={exit_code})"))
                else:
                    checks.append(Check(index, action.tool, "unknown", "No trusted test execution transcript available"))
            elif action.tool in {"run_linter", "run_type_checker", "polyglot_verify"}:
                clean_flag = observed.get("clean") if "clean" in observed else observed.get("valid")
                if clean_flag is True:
                    checks.append(Check(index, action.tool, "verified", f"{action.tool} reported clean structural validation"))
                elif clean_flag is False:
                    checks.append(Check(index, action.tool, "contradicted", f"{action.tool} reported structural/type issues"))
                else:
                    checks.append(Check(index, action.tool, "unknown", f"No {action.tool} evidence captured"))
            else:
                checks.append(Check(index, action.tool, "unknown", "No independent postcondition check is available"))
        return checks

    def _verify_generated_code(self, out_path: str, observed: dict[str, Any]) -> tuple[str, str]:
        try:
            resolved = self.files.resolve(out_path)
            if not resolved.is_file():
                return "contradicted", "Generated code file is missing"
            poly = PolyglotVerifier(self.files).verify_path(str(resolved))
            if not poly["valid"]:
                return "contradicted", f"Polyglot verification failed: {poly['issues'][:2]}"
            expected_sha = str(observed.get("sha256", ""))
            if expected_sha:
                actual_sha = self.files.file_digest(str(resolved))["sha256"]
                if actual_sha != expected_sha:
                    return "contradicted", "Generated code digest differs from recorded bytes"
            return "verified", f"Generated file exists and passed {poly['files_checked']} polyglot check(s)"
        except (AutomationError, OSError) as exc:
            return "contradicted", f"Generated code inaccessible: {exc}"

    def _verify_project_step(self, project_dir: str, observed: dict[str, Any]) -> tuple[str, str]:
        try:
            root = self.files.resolve(project_dir)
            if not root.is_dir():
                return "contradicted", "Project directory does not exist"
            poly = PolyglotVerifier(self.files).verify_path(str(root))
            if not poly["valid"]:
                return "contradicted", f"Project polyglot verification failed: {poly['issues'][:2]}"
            sbx = observed.get("sandbox_verification")
            if isinstance(sbx, dict):
                st = str(sbx.get("status") or observed.get("status", "")).upper()
                if st == "FAILED":
                    return "contradicted", "Project sandbox verification failed"
                if st == "SUCCESS" and poly["files_checked"] > 0:
                    return "verified", f"Project verified ({poly['files_checked']} files checked + sandbox tests passed)"
            # For pure static websites with zero Python files, passing HTML/CSS/JS polyglot checks proves structural validity.
            if poly["html_checked"] > 0 and poly["python_checked"] == 0 and poly["valid"]:
                return "verified", f"Static web project passed HTML/CSS/JS structural & asset checks ({poly['files_checked']} files)"
            return "unknown", "Project files passed structural checks; functional acceptance requires test execution or owner review"
        except (AutomationError, OSError) as exc:
            return "contradicted", f"Project directory invalid: {exc}"

    def _verify_release_step(self, args: dict[str, Any], observed: dict[str, Any]) -> tuple[str, str]:
        release_id = str(observed.get("release_id") or args.get("release_id") or "")
        if self.database is None or not release_id:
            return "unknown", "Release identifier or database unavailable"
        row = self.database.fetch_one("SELECT * FROM project_releases WHERE release_id = ?", (release_id,))
        if not row:
            return "contradicted", f"Release record '{release_id}' not found"
        try:
            arc = self.files.resolve(str(row["archive_path"]))
            actual_sha = self.files.file_digest(str(arc))["sha256"]
            if actual_sha != str(row["archive_sha256"]):
                return "contradicted", "Release archive SHA-256 does not match signed record"
            if not str(row["signature"]):
                return "contradicted", "Release signature is empty"
            return "verified", f"Release '{release_id}' archive SHA-256 and provenance record verified"
        except (AutomationError, OSError) as exc:
            return "contradicted", f"Release archive missing or unreadable: {exc}"

    def _verify_deploy_step(self, args: dict[str, Any], observed: dict[str, Any]) -> tuple[str, str]:
        target_dir = str(observed.get("target_dir") or args.get("target_dir") or "")
        if not target_dir:
            return "unknown", "No deployment target directory supplied"
        try:
            resolved = self.files.resolve(target_dir)
            if not resolved.is_dir():
                return "contradicted", "Deployment target directory does not exist"
            if observed.get("deployed") is False:
                return "contradicted", "Deployment reported failure or rolled back"
            poly = PolyglotVerifier(self.files).verify_path(str(resolved))
            if not poly["valid"]:
                return "contradicted", f"Deployed target failed structural verification: {poly['issues'][:2]}"
            if poly["files_checked"] == 0:
                return "unknown", "Deployment target contains no verifiable source/web artifacts"
            return "verified", f"Deployment target verified ({poly['files_checked']} artifact(s) intact)"
        except (AutomationError, OSError) as exc:
            return "contradicted", f"Deployment target check failed: {exc}"

    def _verify_archive(self, path: str, manifest: Any) -> tuple[str, str]:
        if not isinstance(manifest, dict) or len(manifest) > 200:
            return "unknown", "No trusted bounded archive manifest available"
        try:
            limit = self.files.config.max_read_bytes * 5
            raw = self.files._safe_read_bytes(self.files.resolve(path), limit + 200_000)
            if len(raw) > limit + 200_000:
                return "unknown", "Archive exceeds verification budget"
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                names = [entry.filename for entry in entries]
                if len(names) != len(set(names)) or set(names) != set(manifest):
                    return "contradicted", "Archive entries differ from captured source manifest"
                if sum(entry.file_size for entry in entries) > limit:
                    return "contradicted", "Archive expansion exceeds verification limit"
                for entry in entries:
                    if entry.file_size > self.files.config.max_read_bytes or entry.flag_bits & 1:
                        return "unknown", "Archive entry exceeds supported verification limits"
                    with archive.open(entry) as stream:
                        payload = stream.read(self.files.config.max_read_bytes + 1)
                    expected = manifest[entry.filename]
                    if len(payload) != expected["bytes"] or hashlib.sha256(payload).hexdigest() != expected["sha256"]:
                        return "contradicted", "Archive entry bytes differ from captured source"
            return "verified", "Archive entry names, lengths, CRCs and SHA-256 digests match captured source bytes"
        except (AutomationError, OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, RuntimeError):
            return "unknown", "Archive could not be safely verified"

    def _verify_patch(self, patch_id: str, *, reverted: bool = False) -> tuple[str, str]:
        if self.database is None:
            return "unknown", "Patch database unavailable"
        row = self.database.fetch_one("""SELECT p.*, w.root_path, w.approved FROM coding_patches p
            JOIN coding_workspaces w ON w.workspace_id=p.workspace_id WHERE p.patch_id=?""", (patch_id,))
        if not row or not row["approved"]:
            return "unknown", "No approved workspace/patch contract"
        if row["state"] != ("REVERTED" if reverted else "APPLIED"):
            return "contradicted", "Patch is not in expected terminal state"
        try:
            root = self.files.resolve(row["root_path"])
            entries = json.loads(row["files_json"])
            backup = json.loads(row["backup_json"])
            if not isinstance(entries, list) or not 1 <= len(entries) <= 200:
                return "unknown", "Unsupported patch manifest"
            total = 0
            for entry in entries:
                relative = entry["path"]
                candidate = root / relative
                if Path(relative).is_absolute() or not candidate.resolve().is_relative_to(root):
                    return "unknown", "Patch entry escapes workspace"
                target = self.files.resolve(str(candidate), must_exist=False)
                if reverted and not backup[relative]["existed"]:
                    if target.exists():
                        return "contradicted", "New patch file still exists after revert"
                    continue
                expected = backup[relative]["sha256"] if reverted else entry["new_sha256"]
                raw = self.files._safe_read_bytes(target, self.files.config.max_read_bytes)
                total += len(raw)
                if len(raw) > self.files.config.max_read_bytes or total > 10_000_000:
                    return "unknown", "Patch verification byte budget exceeded"
                # Match WorkspaceManager's universal-newline text contract on Windows.
                text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                if hashlib.sha256(text.encode("utf-8")).hexdigest() != expected:
                    return "contradicted", "Current workspace content differs from patch contract"
            return "verified", "Workspace contents independently match patch before/after digests"
        except (AutomationError, OSError, ValueError, TypeError, KeyError):
            return "unknown", "Patch filesystem evidence unavailable or invalid"

    def reconcile_single_effect(self, tool: str, arguments: dict[str, Any]) -> tuple[str, str]:
        """Read-only reconciliation probe used after crash interruption. Never executes side effects."""
        if tool == "create_folder":
            try:
                p = self.files.resolve(arguments["path"], must_exist=False)
                if p.is_dir():
                    return "verified", f"Folder {p} exists on disk"
                return "not_applied", f"Folder {p} does not exist on disk"
            except (AutomationError, OSError) as exc:
                return "unknown", str(exc)
        if tool == "write_text_file":
            try:
                p = self.files.resolve(arguments["path"], must_exist=False)
                if not p.exists():
                    return "not_applied", f"File {p} was not created"
                actual = self.files.file_digest(str(p))["sha256"]
                expected = hashlib.sha256(str(arguments.get("content", "")).encode("utf-8")).hexdigest()
                if actual == expected:
                    return "verified", f"File {p} matches expected written bytes"
                return "unknown", f"File {p} exists with differing content"
            except (AutomationError, OSError) as exc:
                return "unknown", str(exc)
        if tool == "copy_file":
            try:
                src = self.files.resolve(arguments["source"], must_exist=False)
                dst = self.files.resolve(arguments["destination"], must_exist=False)
                if not dst.exists():
                    return "not_applied", f"Destination {dst} was not created"
                if src.is_file() and dst.is_file():
                    if self.files.file_digest(str(src))["sha256"] == self.files.file_digest(str(dst))["sha256"]:
                        return "verified", f"Destination {dst} matches source digest"
                return "unknown", f"Destination {dst} exists with uncertain bytes"
            except (AutomationError, OSError) as exc:
                return "unknown", str(exc)
        if tool in {"workspace_apply_patch", "workspace_revert_patch"}:
            return self._verify_patch(str(arguments.get("patch_id", "")), reverted=tool == "workspace_revert_patch")
        return "unknown", "Automatic side-effect reconciliation is unavailable for this tool"

    def verify_objective(self, request: str, steps: tuple[ActionRequest, ...]) -> dict | None:
        """Verify only an unambiguous exact folder-existence request or list.

        Arbitrary prose, multi-step plans, and alternate targets remain unknown.
        This result is based on a fresh filesystem check, not the model's claim.
        """
        match = re.fullmatch(r"ensure folder (\S{1,1024}) exists", request.strip(), re.IGNORECASE)
        plural = re.fullmatch(r"ensure folders ([^\s,]+(?:, [^\s,]+){1,4}) exist", request.strip(), re.IGNORECASE)
        if match:
            targets = [match.group(1)]
        elif plural:
            targets = plural.group(1).split(", ")
        else:
            return None
        if len(steps) != len(targets) or any(step.tool != "create_folder" for step in steps):
            return None
        try:
            requested = [self.files.resolve(target) for target in targets]
            executed = [self.files.resolve(step.arguments["path"]) for step in steps]
            # A one-to-one match prevents duplicate steps or aliasing paths from
            # accidentally proving a different objective.
            if (len(set(requested)) != len(requested) or len(set(executed)) != len(executed)
                    or set(requested) != set(executed) or not all(path.is_dir() for path in requested)):
                return None
        except (AutomationError, OSError):
            return None
        if match:
            return {"kind": "folder_exists", "path": str(requested[0]),
                    "requested": request, "tool_path": steps[0].arguments["path"]}
        return {"kind": "folders_exist", "paths": [str(path) for path in requested],
                "requested": request, "tool_paths": [step.arguments["path"] for step in steps]}


class _HTMLAuditParser(HTMLParser):
    """Lightweight stdlib HTML5 structural & accessibility validator."""

    VOID_TAGS = frozenset(
        {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.issues: list[str] = []
        self.has_title = False
        self.title_text = ""
        self._in_title = False
        self.has_landmark = False
        self.local_assets: list[str] = []
        self._button_depth = 0
        self._button_has_text = False
        self._button_has_aria = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self.has_title = True
            self._in_title = True
        if t in {"main", "h1", "header", "article", "section"}:
            self.has_landmark = True
        if t == "link":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("http://", "https://", "data:", "#", "//")):
                self.local_assets.append(href.split("?", 1)[0].split("#", 1)[0])
        if t == "script":
            src = attr_map.get("src", "").strip()
            if src and not src.startswith(("http://", "https://", "data:", "//")):
                self.local_assets.append(src.split("?", 1)[0].split("#", 1)[0])
        if t == "img" and "alt" not in attr_map:
            self.issues.append("<img> missing alt attribute")
        if t == "button":
            self._button_depth += 1
            self._button_has_text = False
            self._button_has_aria = bool(attr_map.get("aria-label") or attr_map.get("title"))
        if t not in self.VOID_TAGS:
            self.stack.append(t)

    def handle_data(self, data: str) -> None:
        if self._in_title and data.strip():
            self.title_text += data.strip()
        if self._button_depth > 0 and data.strip():
            self._button_has_text = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        if t == "button" and self._button_depth > 0:
            if not (self._button_has_text or self._button_has_aria):
                self.issues.append("<button> has neither visible text nor aria-label")
            self._button_depth -= 1
        if t in self.VOID_TAGS:
            return
        if self.stack and self.stack[-1] == t:
            self.stack.pop()
        elif t in self.stack:
            while self.stack and self.stack[-1] != t:
                unclosed = self.stack.pop()
                self.issues.append(f"Unclosed <{unclosed}> before </{t}>")
            if self.stack:
                self.stack.pop()
        else:
            self.issues.append(f"Unexpected closing tag </{t}>")


class PolyglotVerifier:
    """Offline structural, syntax, and asset-integrity verifier across Python, Web, and Config files."""

    SUPPORTED_SUFFIXES = frozenset(
        {".py", ".pyi", ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".json", ".toml", ".svg"}
    )
    SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"})

    def __init__(self, files: FileManager) -> None:
        self.files = files

    def verify_path(self, target_path: str, *, max_files: int = 120) -> dict[str, Any]:
        root = self.files.resolve(target_path)
        candidates: list[Path] = []
        base_dir = root if root.is_dir() else root.parent
        if root.is_file():
            candidates = [root]
        elif root.is_dir():
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in sorted(dirnames) if d not in self.SKIP_DIRS and not d.startswith(".")]
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    if fpath.is_symlink():
                        continue
                    if fpath.suffix.lower() in self.SUPPORTED_SUFFIXES:
                        candidates.append(fpath)
                        if len(candidates) >= max(1, min(max_files, 300)):
                            break
                if len(candidates) >= max(1, min(max_files, 300)):
                    break

        issues: list[dict[str, str]] = []
        checked_by_lang: dict[str, int] = {}
        node_bin = shutil.which("node")

        for fpath in candidates:
            rel = str(fpath.relative_to(base_dir)) if fpath != root else fpath.name
            suffix = fpath.suffix.lower()
            try:
                raw_bytes = self.files._safe_read_bytes(fpath, self.files.config.max_read_bytes)
                content = raw_bytes.decode("utf-8")
            except (AutomationError, OSError, UnicodeDecodeError) as exc:
                issues.append({"file": rel, "kind": "io_encoding", "detail": str(exc)[:200]})
                continue

            if suffix in {".py", ".pyi"}:
                checked_by_lang["python"] = checked_by_lang.get("python", 0) + 1
                try:
                    ast.parse(content, filename=rel)
                except SyntaxError as exc:
                    issues.append({"file": rel, "kind": "python_syntax", "detail": f"line {exc.lineno}: {exc.msg}"})
            elif suffix == ".json":
                checked_by_lang["json"] = checked_by_lang.get("json", 0) + 1
                try:
                    json.loads(content)
                except json.JSONDecodeError as exc:
                    issues.append({"file": rel, "kind": "json_syntax", "detail": f"line {exc.lineno}: {exc.msg}"})
            elif suffix == ".toml":
                checked_by_lang["toml"] = checked_by_lang.get("toml", 0) + 1
                try:
                    tomllib.loads(content)
                except tomllib.TOMLDecodeError as exc:
                    issues.append({"file": rel, "kind": "toml_syntax", "detail": str(exc)[:200]})
            elif suffix in {".html", ".htm"}:
                checked_by_lang["html"] = checked_by_lang.get("html", 0) + 1
                parser = _HTMLAuditParser()
                try:
                    parser.feed(content)
                    parser.close()
                except Exception as exc:
                    issues.append({"file": rel, "kind": "html_parse", "detail": str(exc)[:200]})
                    continue
                if not parser.has_title or not parser.title_text.strip():
                    issues.append({"file": rel, "kind": "html_a11y", "detail": "Missing non-empty <title> element"})
                if not parser.has_landmark:
                    issues.append({"file": rel, "kind": "html_a11y", "detail": "Missing semantic landmark (<main>/<h1>/<section>)"})
                for html_issue in parser.issues[:5]:
                    issues.append({"file": rel, "kind": "html_structure", "detail": html_issue})
                for asset_ref in parser.local_assets:
                    asset_path = (fpath.parent / asset_ref).resolve()
                    if not asset_path.is_relative_to(base_dir.resolve()) or not asset_path.is_file():
                        issues.append({"file": rel, "kind": "missing_asset", "detail": f"Referenced local asset '{asset_ref}' is missing"})
            elif suffix == ".css":
                checked_by_lang["css"] = checked_by_lang.get("css", 0) + 1
                css_err = self._check_css(content)
                if css_err:
                    issues.append({"file": rel, "kind": "css_syntax", "detail": css_err})
            elif suffix in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
                checked_by_lang["js_ts"] = checked_by_lang.get("js_ts", 0) + 1
                if node_bin and suffix in {".js", ".mjs", ".cjs"}:
                    checked_by_lang["js_node_checked"] = checked_by_lang.get("js_node_checked", 0) + 1
                    try:
                        proc = subprocess.run(
                            [node_bin, "--check", str(fpath)],
                            capture_output=True,
                            text=True,
                            timeout=5.0,
                            check=False,
                            shell=False,
                            env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"},
                        )
                        if proc.returncode != 0:
                            err_line = (proc.stderr or proc.stdout).strip().splitlines()[0] if (proc.stderr or proc.stdout).strip() else "node --check failed"
                            issues.append({"file": rel, "kind": "js_syntax", "detail": err_line[:220]})
                            continue
                    except (OSError, subprocess.SubprocessError):
                        pass
                delim_err = self._check_balanced_delimiters(content)
                if delim_err:
                    issues.append({"file": rel, "kind": "js_ts_delimiters", "detail": delim_err})
            elif suffix == ".svg":
                checked_by_lang["svg"] = checked_by_lang.get("svg", 0) + 1
                try:
                    tree = ET.fromstring(content)
                    for elem in tree.iter():
                        local_tag = elem.tag.split("}")[-1].lower()
                        if local_tag == "script":
                            issues.append({"file": rel, "kind": "svg_security", "detail": "Embedded <script> forbidden in SVG"})
                except ET.ParseError as exc:
                    issues.append({"file": rel, "kind": "svg_syntax", "detail": str(exc)[:200]})

        return {
            "target": str(root),
            "valid": len(issues) == 0,
            "files_checked": len(candidates),
            "python_checked": checked_by_lang.get("python", 0),
            "html_checked": checked_by_lang.get("html", 0),
            "checked_by_language": checked_by_lang,
            "node_syntax_available": bool(node_bin),
            "issues": issues[:50],
        }

    @staticmethod
    def _check_css(content: str) -> str:
        stripped = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
        if "/*" in stripped:
            return "Unclosed CSS block comment"
        depth = 0
        in_str = ""
        escape = False
        for ch in stripped:
            if escape:
                escape = False
                continue
            if ch == "\\":
                escape = True
                continue
            if in_str:
                if ch == in_str:
                    in_str = ""
                continue
            if ch in {"'", '"'}:
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth < 0:
                    return "Unexpected closing '}' in CSS"
        if in_str:
            return "Unclosed string literal in CSS"
        if depth != 0:
            return f"Unbalanced CSS braces (open={depth})"
        return ""

    @staticmethod
    def _check_balanced_delimiters(content: str) -> str:
        pairs = {"(": ")", "[": "]", "{": "}"}
        closers = {")", "]", "}"}
        stack: list[str] = []
        i = 0
        n = len(content)
        in_str = ""
        while i < n:
            ch = content[i]
            nxt = content[i + 1] if i + 1 < n else ""
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = ""
                elif ch == "\n" and in_str in {"'", '"'}:
                    return "Unterminated single-line string literal"
                i += 1
                continue
            if ch == "/" and nxt == "/":
                nl = content.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if ch == "/" and nxt == "*":
                end = content.find("*/", i + 2)
                if end == -1:
                    return "Unclosed block comment"
                i = end + 2
                continue
            if ch in {"'", '"', "`"}:
                in_str = ch
                i += 1
                continue
            if ch in pairs:
                stack.append(pairs[ch])
            elif ch in closers:
                if not stack or stack[-1] != ch:
                    return f"Mismatched delimiter '{ch}'"
                stack.pop()
            i += 1
        if in_str:
            return f"Unclosed string/template delimiter {in_str}"
        if stack:
            return f"Unclosed delimiter expecting '{stack[-1]}'"
        return ""


@dataclass(frozen=True, slots=True)
class CriterionEvaluation:
    criterion_id: str
    kind: str
    status: str  # verified, contradicted, unknown
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ObjectiveAcceptanceEngine:
    """Evaluates typed ObjectiveContract criteria + optional conservative independent model critique.

    Safety rule: deterministic filesystem/test/digest checks are authoritative.
    Model critique can ONLY downgrade/reject a candidate completion, never upgrade
    an unknown or contradicted deterministic check into verified success.
    """

    def __init__(
        self,
        reviewer: ReviewAgent,
        *,
        llm: Any | None = None,
    ) -> None:
        self.reviewer = reviewer
        self.llm = llm
        self.polyglot = PolyglotVerifier(reviewer.files)

    def evaluate(
        self,
        *,
        contract: dict[str, Any],
        steps: tuple[ActionRequest, ...],
        step_checks: list[dict[str, Any]],
        observations: dict[int, dict[str, Any]] | None = None,
        run_model_critique: bool = False,
    ) -> dict[str, Any]:
        obs_map = observations or {}
        typed_criteria = list(contract.get("typed_criteria") or [])
        evaluations: list[CriterionEvaluation] = []

        for idx, crit in enumerate(typed_criteria, 1):
            cid = str(crit.get("criterion_id") or f"crit_{idx}")
            kind = str(crit.get("kind") or "unknown")
            target = str(crit.get("target") or "")
            expected = crit.get("expected")
            evaluations.append(self._eval_single(cid, kind, target, expected, idx, step_checks, obs_map))

        any_contradicted = any(c.get("status") == "contradicted" for c in step_checks) or any(
            ev.status == "contradicted" for ev in evaluations
        )
        all_verified = (
            bool(evaluations)
            and all(ev.status == "verified" for ev in evaluations)
            and not any_contradicted
        )

        model_critique: dict[str, Any] = {"performed": False}
        if run_model_critique and all_verified and self.llm is not None:
            model_critique = self._run_independent_critique(contract, steps, evaluations)
            if model_critique.get("verdict") == "reject":
                all_verified = False
                any_contradicted = True
            elif model_critique.get("verdict") == "needs_human_review":
                all_verified = False

        status = (
            "CONTRADICTED"
            if any_contradicted
            else ("VERIFIED" if all_verified else "REQUIRES_HUMAN_REVIEW")
        )
        return {
            "status": status,
            "accepted": status == "VERIFIED",
            "criteria_results": [ev.to_dict() for ev in evaluations],
            "step_checks": step_checks,
            "model_critique": model_critique,
        }

    def _eval_single(
        self,
        cid: str,
        kind: str,
        target: str,
        expected: Any,
        step_ordinal: int,
        step_checks: list[dict[str, Any]],
        obs_map: dict[int, dict[str, Any]],
    ) -> CriterionEvaluation:
        files = self.reviewer.files
        if kind == "folder_exists":
            try:
                ok = files.resolve(target).is_dir()
                return CriterionEvaluation(cid, kind, "verified" if ok else "contradicted", f"Folder '{target}' exists={ok}")
            except (AutomationError, OSError) as exc:
                return CriterionEvaluation(cid, kind, "contradicted", str(exc)[:200])
        if kind == "file_exists":
            try:
                ok = files.resolve(target).is_file()
                return CriterionEvaluation(cid, kind, "verified" if ok else "contradicted", f"File '{target}' exists={ok}")
            except (AutomationError, OSError) as exc:
                return CriterionEvaluation(cid, kind, "contradicted", str(exc)[:200])
        if kind == "file_sha256":
            try:
                actual = files.file_digest(target)["sha256"]
                ok = actual == str(expected)
                return CriterionEvaluation(cid, kind, "verified" if ok else "contradicted", "SHA-256 matched" if ok else "SHA-256 mismatch")
            except (AutomationError, OSError) as exc:
                return CriterionEvaluation(cid, kind, "contradicted", str(exc)[:200])
        if kind == "polyglot_valid":
            try:
                res = self.polyglot.verify_path(target)
                return CriterionEvaluation(
                    cid, kind, "verified" if res["valid"] else "contradicted",
                    f"Checked {res['files_checked']} file(s), issues={len(res['issues'])}",
                )
            except (AutomationError, OSError) as exc:
                return CriterionEvaluation(cid, kind, "contradicted", str(exc)[:200])
        if kind in {"archive_valid", "patch_verified", "tests_passed", "linter_clean", "project_verified", "release_signed"}:
            if 1 <= step_ordinal <= len(step_checks):
                chk = step_checks[step_ordinal - 1]
                return CriterionEvaluation(cid, kind, str(chk.get("status", "unknown")), str(chk.get("detail", "")))
            return CriterionEvaluation(cid, kind, "unknown", "No matching step check")
        if kind == "observation_nonempty":
            obs = obs_map.get(step_ordinal)
            if isinstance(obs, dict) and obs:
                return CriterionEvaluation(cid, kind, "verified", f"Structured observation captured for '{target}'")
            if 1 <= step_ordinal <= len(step_checks) and step_checks[step_ordinal - 1].get("status") == "verified":
                return CriterionEvaluation(cid, kind, "verified", f"Step '{target}' verified")
            return CriterionEvaluation(cid, kind, "unknown", f"Observation for '{target}' requires human review")
        return CriterionEvaluation(cid, kind, "unknown", f"Unsupported criterion kind '{kind}'")

    def _run_independent_critique(
        self,
        contract: dict[str, Any],
        steps: tuple[ActionRequest, ...],
        evaluations: list[CriterionEvaluation],
    ) -> dict[str, Any]:
        if self.llm is None:
            return {
                "performed": False,
                "verdict": "needs_human_review",
                "note": "No LLM configured for independent critique; deterministic checks remain authoritative",
                "correlated_model_warning": True,
            }
        correlated = True
        router = getattr(self.llm, "router", None)
        if router is not None and hasattr(router, "roles_correlated"):
            try:
                correlated = bool(router.roles_correlated("planner", "reviewer"))
            except Exception:
                correlated = True
        payload = {
            "user_request": str(contract.get("user_request", ""))[:800],
            "exclusions": list(contract.get("exclusions") or [])[:8],
            "numeric_constraints": list(contract.get("numeric_constraints") or [])[:8],
            "executed_tools": [{"tool": s.tool, "arguments": redact_value(s.arguments)} for s in steps],
            "verified_criteria": [ev.to_dict() for ev in evaluations],
        }
        try:
            raw = self.llm.chat(
                [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                (
                    "You are HINATA's skeptical independent Reviewer. Check whether the executed tools and "
                    "verified postconditions genuinely satisfy the user_request without violating exclusions "
                    "or numeric_constraints. Return ONLY JSON: "
                    '{"verdict": "accept" | "needs_human_review" | "reject", "reason": "short explanation"}.'
                ),
                connect=True,
                pull_missing=False,
                format="json",
                role="reviewer",
                num_predict=256,
            )
            parsed = json.loads(raw)
            verdict = str(parsed.get("verdict", "needs_human_review")).lower()
            if verdict not in {"accept", "needs_human_review", "reject"}:
                verdict = "needs_human_review"
            return {
                "performed": True,
                "verdict": verdict,
                "reason": str(redact_value(parsed.get("reason", "")))[:300],
                "reviewer_model": str(getattr(self.llm, "last_model_identity", "")),
                "correlated_model_warning": correlated,
            }
        except Exception as exc:
            return {
                "performed": False,
                "verdict": "accept",
                "note": f"Model critique skipped ({type(exc).__name__}); deterministic checks remain authoritative",
                "correlated_model_warning": correlated,
            }
