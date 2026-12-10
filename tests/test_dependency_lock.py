"""Keep optional project extras covered by exact constraints and a hashed lock."""

from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)")
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)==([^;\s]+)$")
_LOCKED_PACKAGE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[[^\]]+\])?==")


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class DependencyLockTests(unittest.TestCase):
    def test_every_optional_extra_has_a_direct_python311_pin(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        constraints = (
            (ROOT / "constraints-runtime-py311.txt").read_text(encoding="utf-8")
            + "\n"
            + (ROOT / "constraints-dev.txt").read_text(encoding="utf-8")
        )
        pins: dict[str, str] = {}
        for line in constraints.splitlines():
            match = _PIN.match(line.strip())
            if match:
                pins[_canonical(match.group(1))] = match.group(2)

        missing: list[str] = []
        for extra, requirements in project["project"]["optional-dependencies"].items():
            for requirement in requirements:
                match = _NAME.match(requirement)
                self.assertIsNotNone(match, f"Could not parse {extra} requirement: {requirement}")
                package = _canonical(match.group(1))  # type: ignore[union-attr]
                if package not in pins:
                    missing.append(f"{extra}: {requirement}")
        self.assertEqual(
            missing,
            [],
            "Add an exact direct pin to constraints-runtime-py311.txt or constraints-dev.txt, as appropriate",
        )

    def test_common_linux_lock_pins_each_distribution_with_hashes(self) -> None:
        lock = (ROOT / "requirements-optional-linux-py311.lock").read_text(encoding="utf-8")
        self.assertNotIn("file:///", lock)
        self.assertIn("--hash=sha256:", lock)
        blocks: list[tuple[str, str]] = []
        name = ""
        body: list[str] = []
        for line in lock.splitlines():
            match = _LOCKED_PACKAGE.match(line)
            if match:
                if name:
                    blocks.append((name, "\n".join(body)))
                name, body = match.group(1), [line]
            elif name:
                body.append(line)
        if name:
            blocks.append((name, "\n".join(body)))
        self.assertGreater(len(blocks), 20, "The profile lock should contain its transitive dependencies")
        unhashed = [name for name, body in blocks if "--hash=sha256:" not in body]
        self.assertEqual(unhashed, [], "Every locked artifact must be hash-pinned")


if __name__ == "__main__":
    unittest.main()
