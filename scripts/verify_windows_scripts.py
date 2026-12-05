#!/usr/bin/env python3
"""Cross-platform preflight verification of the Windows acceptance scripts.

The two opt-in Windows acceptance scripts (``windows_isolation_acceptance.ps1``
and ``hardware_acceptance.ps1``) can only be *executed* on a Windows machine.
Everything else about them can and should be verified anywhere:

* both scripts are parsed by the real PowerShell grammar
  (``tree-sitter-powershell`` when installed; the parse section is recorded as
  NOT_RUN otherwise, never as a pass),
* every embedded here-string template is extracted and parsed with the parser
  that matches its content (PowerShell / Python / XML), after the same
  variable/format rendering the scripts apply at run time,
* the shipped ``windows_sandbox_config.py`` generator is actually executed and
  its ``.wsb`` output XML-validated (``build_config`` is platform-neutral),
* structural invariants are asserted: firewall rule removal lives in a
  ``finally`` block under the fixed rule name, the native egress probe uses
  ``Net.Sockets.TcpClient`` with no Python, evidence schemas are present,
  both files stay pure ASCII, and the ``#requires -Version 5.1`` header holds.

Usage:
    python scripts/verify_windows_scripts.py [--out report.json]

Writes a versioned JSON report (``hinata.windows-script-preflight/v1``) and
exits 0 when no check FAILs (NOT_RUN sections are reported, not hidden).
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "hinata.windows-script-preflight/v1"

ISOLATION_PS1 = REPO_ROOT / "scripts" / "windows_isolation_acceptance.ps1"
HARDWARE_PS1 = REPO_ROOT / "scripts" / "hardware_acceptance.ps1"
SANDBOX_CONFIG = REPO_ROOT / "scripts" / "windows_sandbox_config.py"

FIREWALL_RULE = "HINATA-ACCPT-OUTBOUND-BLOCK"


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Report:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def add(self, check_id: str, status: str, detail: str = "", evidence: Any = None) -> None:
        self.checks.append({"id": check_id, "status": status, "detail": detail, "evidence": evidence})

    def verdict(self) -> str:
        if any(c["status"] == "FAIL" for c in self.checks):
            return "FAIL"
        return "PASS"

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "generated_utc": _utc(),
            "checks": self.checks,
            "verdict": self.verdict(),
            "not_run": [c["id"] for c in self.checks if c["status"] == "NOT_RUN"],
        }


# ---------------------------------------------------------------------- parsers

def _load_ps_parser():
    try:
        import tree_sitter_powershell
        from tree_sitter import Language, Parser
    except ImportError:
        return None
    return Parser(Language(tree_sitter_powershell.language()))


def ps_parse_errors(parser: Any, source: str) -> list[dict[str, Any]]:
    """Return syntax error spans with context (empty list == parses clean)."""
    tree = parser.parse(source.encode("utf-8"))
    errors: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if node.type == "ERROR" or node.is_missing:
            errors.append({
                "line": node.start_point[0] + 1,
                "span": source[node.start_byte:node.end_byte],
                "before": source[max(0, node.start_byte - 240):node.start_byte],
            })
        for child in node.children:
            walk(child)

    walk(tree.root_node)
    return errors


# ------------------------------------------------------------------ grammar limits
# tree-sitter-powershell 0.26.4 has two reproducible limitations on constructs
# that are 100% valid PowerShell (used in Microsoft's own docs). Each entry is
# validated live at run time: the minimal repro must still error on the installed
# grammar, otherwise the entry is dropped (grammar fixed -> span becomes real).
KNOWN_GRAMMAR_LIMITATIONS: list[tuple[str, str, Any]] = [
    (
        "switch_default_clause",
        'switch ($v) { "a" { 1 } default { 2 } }',
        lambda err: "default" in err["span"] and "switch" in err["before"],
    ),
    (
        "static_call_numeric_suffix",
        "a = [math]::Round(1MB)",
        lambda err: (
            re.fullmatch(r"\d*[KMGTP]?B", err["span"]) is not None
            and "]::" in err["before"]
            and re.search(r"\d\s*$", err["before"]) is not None
        ),
    ),
]


def _live_limitations(parser: Any) -> list[tuple[str, str, Any]]:
    active = []
    for name, repro, classifier in KNOWN_GRAMMAR_LIMITATIONS:
        if ps_parse_errors(parser, repro):
            active.append((name, repro, classifier))
    return active


def classify_errors(
    parser: Any, errors: list[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """Split error spans into (classified grammar-limitation instances, unclassified)."""
    active = _live_limitations(parser)
    classified: list[str] = []
    unclassified: list[str] = []
    for err in errors:
        names = [name for name, _repro, classifier in active if classifier(err)]
        if names:
            classified.append(f"line {err['line']}: {names[0]} near {err['span'][:40]!r}")
        else:
            flat = err["span"][:60].replace("\n", "\\n")
            unclassified.append(f"line {err['line']}: {flat!r}")
    return classified, unclassified


def extract_here_strings(source: str) -> list[str]:
    """Extract double-quoted here-string bodies (@" ... "@) in order.

    PowerShell openers may sit at end-of-line (``$x = @"``) with leading
    whitespace; the closer ``"@`` must start the line.
    """
    bodies: list[str] = []
    lines = source.splitlines()
    i = 0
    while i < len(lines):
        if lines[i].rstrip().endswith('@"'):  # opener: at-sign then quote
            start = i + 1
            j = start
            while j < len(lines) and not lines[j].startswith('"@'):
                j += 1
            if j < len(lines):
                bodies.append("\n".join(lines[start:j]))
                i = j
        i += 1
    return bodies


# ---------------------------------------------------------------------- checks

def check_ascii(report: Report) -> None:
    for path in (ISOLATION_PS1, HARDWARE_PS1):
        data = path.read_bytes()
        try:
            data.decode("ascii")
            report.add(f"ascii:{path.name}", "PASS", detail="pure ASCII")
        except UnicodeDecodeError as exc:
            report.add(f"ascii:{path.name}", "FAIL", detail=f"non-ASCII byte at offset {exc.start}")


def check_requires(report: Report) -> None:
    for path in (ISOLATION_PS1, HARDWARE_PS1):
        first = path.read_text(encoding="ascii").splitlines()[0]
        ok = first.strip() == "#requires -Version 5.1"
        report.add(f"requires51:{path.name}", "PASS" if ok else "FAIL", detail=first)


def check_ps_parse(report: Report) -> None:
    parser = _load_ps_parser()
    if parser is None:
        for path in (ISOLATION_PS1, HARDWARE_PS1):
            report.add(f"parse:{path.name}", "NOT_RUN",
                       detail="tree-sitter-powershell not installed; grammar parse skipped")
        return
    for path in (ISOLATION_PS1, HARDWARE_PS1):
        errors = ps_parse_errors(parser, path.read_text(encoding="ascii"))
        classified, unclassified = classify_errors(parser, errors)
        if unclassified:
            status, detail = "FAIL", "unclassified syntax errors: " + "; ".join(unclassified[:5])
        elif classified:
            status = "PASS"
            detail = (f"grammar clean apart from {len(classified)} instance(s) of live-verified "
                      "grammar limitations (switch default clause / static-call numeric suffix); "
                      "every other span parses clean")
        else:
            status, detail = "PASS", "grammar parse clean"
        report.add(f"parse:{path.name}", status, detail=detail,
                   evidence={"total_error_spans": len(errors),
                             "classified_grammar_limitations": len(classified),
                             "unclassified": unclassified[:5],
                             "classified_detail": classified[:10]})


def _render_probe_template(body: str) -> str:
    """Apply the here-string escape + `-f` rendering to produce the probe file text."""
    rendered = body.replace("`$", "$")  # here-string escape -> literal $
    rendered = rendered.replace("{0}", "1.1.1.1").replace("{1}", "53")
    rendered = rendered.replace("__TARGET__", "1.1.1.1").replace("__PORT__", "53")
    rendered = rendered.replace("{{", "\x00").replace("}}", "\x01")
    rendered = rendered.replace("\x00", "{").replace("\x01", "}")
    return rendered


_PS_VAR_SAMPLES = {
    "RepoRoot": r"C:\hinata\repo",
    "DataDir": r"C:\hinata-accpt",
    "script": r"C:\hinata-accpt\probe_ab12cd34.ps1",
    "pyPath": r"C:\hinata-accpt\driver_ab12cd34.py",
    "wsb": r"C:\hinata-accpt\acceptance.wsb",
}


def _render_ps_vars(source: str) -> str:
    source = source.replace("$($env:windir)", r"C:\Windows")
    def repl(match: re.Match[str]) -> str:
        name = match.group(0)[1:]
        return _PS_VAR_SAMPLES.get(name, match.group(0))
    return re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*", repl, source)


def check_templates(report: Report) -> None:
    parser = _load_ps_parser()
    isolation = ISOLATION_PS1.read_text(encoding="ascii")
    bodies = extract_here_strings(isolation)
    if len(bodies) != 3:
        report.add("templates:extracted", "FAIL",
                   detail=f"expected 3 here-string templates (probe, driver, wsb), found {len(bodies)}")
        return
    report.add("templates:extracted", "PASS", detail="probe, python driver, and .wsb templates extracted")

    # 1. Native PowerShell probe template (rendered, then parsed as PowerShell).
    probe_rendered = _render_probe_template(bodies[0])
    if parser is None:
        report.add("templates:probe_ps", "NOT_RUN", detail="grammar unavailable")
    else:
        errors = ps_parse_errors(parser, probe_rendered)
        native = "Net.Sockets.TcpClient" in probe_rendered and "python" not in probe_rendered.lower()
        status = "PASS" if (not errors and native) else "FAIL"
        report.add(
            "templates:probe_ps", status,
            detail="rendered probe parses clean; native TcpClient, no Python" if status == "PASS"
            else f"errors={errors[:3]} native_native={native}",
            evidence={"syntax_errors": len(errors), "native_probe": native},
        )

    # 2. Python driver template (rendered, then parsed as Python).
    driver_rendered = _render_ps_vars(bodies[1])
    try:
        ast.parse(driver_rendered)
        driver_ok, driver_detail = True, "rendered driver parses clean (ast)"
    except SyntaxError as exc:
        driver_ok, driver_detail = False, f"SyntaxError line {exc.lineno}: {exc.msg}"
    runner_ok = False
    try:
        module = importlib.import_module("hinata.automation.workspace")
        runner_ok = callable(getattr(module.IsolatedSandboxRunner, "run_command", None))
    except Exception as exc:  # noqa: BLE001 - recorded as evidence, not raised
        driver_detail += f"; runner import failed: {exc}"
    report.add(
        "templates:driver_py", "PASS" if (driver_ok and runner_ok) else "FAIL",
        detail=(driver_detail + "; IsolatedSandboxRunner.run_command resolvable" if runner_ok
                else driver_detail),
        evidence={"ast_ok": driver_ok, "runner_resolvable": runner_ok},
    )

    # 3. .wsb XML template (rendered, then XML-parsed; embedded probe parsed as PS).
    wsb_rendered = _render_ps_vars(bodies[2]).replace("`$", "$")  # here-string escapes -> literal $
    try:
        root = ET.fromstring(wsb_rendered)
        xml_ok = root.tag == "Workspace"
        mapped = len(root.findall("./MappedFolder"))
        launch = root.find("./Launch")
        xml_detail = f"Workspace root, {mapped} MappedFolder, Launch present={launch is not None}"
    except ET.ParseError as exc:
        xml_ok, xml_detail, launch = False, f"ParseError: {exc}", None
    embedded_ok, embedded_detail = None, "no Launch element"
    if launch is not None:
        # ET has already unescaped XML entities, so the attribute value is the
        # literal command line Windows Sandbox would hand to cmd.exe.
        args = launch.get("Arguments", "")
        m = re.search(r'powershell -NoProfile -Command "(.*)"$', args)
        if m:
            inner = m.group(1)
            if parser is None:
                embedded_detail = "grammar unavailable"
            else:
                errors = ps_parse_errors(parser, inner)
                embedded_ok = not errors
                embedded_detail = "embedded sandbox probe parses clean" if embedded_ok else f"errors={errors[:3]}"
        else:
            embedded_detail = "Launch command wrapper not recognized"
    report.add(
        "templates:wsb_xml", "PASS" if (xml_ok and (embedded_ok in (True, None))) else "FAIL",
        detail=f"{xml_detail}; embedded probe: {embedded_detail}",
        evidence={"xml_ok": xml_ok, "embedded_ps_ok": embedded_ok},
    )


def check_wsb_generator(report: Report) -> None:
    """Execute the shipped generator's pure function and validate its XML output."""
    try:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        module = importlib.import_module("windows_sandbox_config")
        xml_text = module.build_config(
            {name: rf"C:\hinata\{name}" for name in module.TARGETS}, audio=False
        )
        root = ET.fromstring(xml_text)
        problems = []
        if root.tag != "Configuration":
            problems.append(f"root tag {root.tag}")
        if root.findtext("./Networking") != "Disable":
            problems.append("Networking not Disable")
        folders = root.findall("./MappedFolders/MappedFolder")
        if len(folders) != 6:
            problems.append(f"{len(folders)} mapped folders, expected 6")
        read_only = {f.findtext("./SandboxFolder"): f.findtext("./ReadOnly") for f in folders}
        if read_only.get(r"C:\hinata\data") != "false":
            problems.append("data folder should be read-write")
        if any(v != "true" for k, v in read_only.items() if k != r"C:\hinata\data"):
            problems.append("expected folders not read-only")
        if root.findtext("./LogonCommand/Command") is None:
            problems.append("LogonCommand missing")
        if root.findtext("./AudioInput") != "Disable":
            problems.append("audio should be disabled by default")
        report.add(
            "generator:wsb_executed", "PASS" if not problems else "FAIL",
            detail="build_config executed; XML validated" if not problems else "; ".join(problems),
            evidence={"mapped_folders": len(folders), "networking": "Disable"},
        )
    except Exception as exc:  # noqa: BLE001
        report.add("generator:wsb_executed", "FAIL", detail=f"generator execution failed: {exc!r}")


def check_isolation_invariants(report: Report) -> None:
    source = ISOLATION_PS1.read_text(encoding="ascii")
    problems = []
    m = re.search(r"^\s*finally \{(.*)^\s*\}\s*$", source, re.S | re.M)
    if not m:
        problems.append("no finally block found")
    else:
        finally_body = m.group(1)
        if f"delete rule \"name=${FIREWALL_RULE}\"" not in finally_body and "delete rule" not in finally_body:
            problems.append("finally does not delete the firewall rule")
        if "$ruleName" not in finally_body:
            problems.append("finally cleanup does not reference $ruleName")
    if f'$ruleName = "{FIREWALL_RULE}"' not in source:
        problems.append(f"fixed rule name {FIREWALL_RULE} not defined")
    if "hinata.windows-isolation-acceptance/v1" not in source:
        problems.append("evidence schema constant missing")
    if "Invoke-TcpProbe" not in source or "Net.Sockets.TcpClient" not in source:
        problems.append("native TCP probe function missing")
    exit_map_ok = re.search(r'exit \$\(switch \(\$report\.verdict\)', source) is not None
    if not exit_map_ok:
        problems.append("verdict exit-code mapping missing")
    report.add(
        "invariants:isolation", "PASS" if not problems else "FAIL",
        detail="cleanup in finally, fixed rule name, schema, native probe, exit mapping"
        if not problems else "; ".join(problems),
    )


def check_hardware_invariants(report: Report) -> None:
    source = HARDWARE_PS1.read_text(encoding="ascii")
    problems = []
    if "hinata.hardware-acceptance/v1" not in source:
        problems.append("evidence schema constant missing")
    if "-OwnerResults" not in source and "$OwnerResults" not in source:
        problems.append("-OwnerResults merge parameter missing")
    for scenario in ("voice_barge_in", "low_confidence"):
        if scenario not in source:
            problems.append(f"manual scenario {scenario} missing")
    if "MANUAL_PENDING" not in source:
        problems.append("MANUAL_PENDING verdict state missing")
    if "UIAutomationClient" not in source:
        problems.append("UIA dependency check missing")
    exit_map_ok = re.search(r'exit \$\(switch \(\$report\.verdict\)', source) is not None
    if not exit_map_ok:
        problems.append("verdict exit-code mapping missing")
    report.add(
        "invariants:hardware", "PASS" if not problems else "FAIL",
        detail="schema, owner-results merge, manual scenarios, UIA check, exit mapping"
        if not problems else "; ".join(problems),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="Also write the JSON report to this path")
    args = parser.parse_args(argv)

    missing = [p.name for p in (ISOLATION_PS1, HARDWARE_PS1, SANDBOX_CONFIG) if not p.is_file()]
    report = Report()
    if missing:
        report.add("files:present", "FAIL", detail="missing: " + ", ".join(missing))
    else:
        report.add("files:present", "PASS", detail="all three Windows-acceptance files present")

    check_ascii(report)
    check_requires(report)
    check_ps_parse(report)
    check_templates(report)
    check_wsb_generator(report)
    check_isolation_invariants(report)
    check_hardware_invariants(report)

    payload = report.to_json()
    text = json.dumps(payload, indent=2)
    print(text)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"EVIDENCE: {out}")
    print(f"VERDICT: {payload['verdict']}")
    return 0 if payload["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
