"""Portable test runner: python scripts/run_tests.py"""

import compileall
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Prevent GUI tests from popping up desktop windows or failing without a display during setup.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if not compileall.compile_dir(ROOT / "hinata", quiet=1):
    raise SystemExit("Python compilation failed")
suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(0 if result.wasSuccessful() else 1)
