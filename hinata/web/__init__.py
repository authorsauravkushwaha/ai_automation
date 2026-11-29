"""HINATA browser interface (stdlib-only, loopback-first).

``hinata web`` serves the same assistant core as the desktop window to a local
browser tab. Permission gates, approvals, and PIN checks are unchanged.
"""

from hinata.web.server import build_server, run_web

__all__ = ["build_server", "run_web"]
