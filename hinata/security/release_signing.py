"""Ed25519 release signing through the system OpenSSL CLI (stdlib-only integration)."""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from hinata.security.subprocess_guard import clean_subprocess_env

_PRIVATE_DER_PREFIX = bytes.fromhex("302e020100300506032b657004220420")
_PUBLIC_DER_PREFIX = bytes.fromhex("302a300506032b6570032100")


class ReleaseSigningError(RuntimeError):
    """Release signing could not be completed safely."""


def _openssl() -> str:
    executable = shutil.which("openssl")
    if not executable:
        raise ReleaseSigningError("OpenSSL is required for Ed25519 release signing; install OpenSSL and retry")
    return executable


def _run(command: list[str], *, timeout: float = 8.0) -> bytes:
    try:
        result = subprocess.run(
            command, capture_output=True, timeout=timeout, check=False, shell=False,
            env=clean_subprocess_env(), stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReleaseSigningError(f"OpenSSL operation failed: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise ReleaseSigningError("OpenSSL rejected the release signing operation")
    return result.stdout


def public_key(seed: bytes) -> str:
    if len(seed) != 32:
        raise ValueError("Ed25519 private seed must be exactly 32 bytes")
    with tempfile.TemporaryDirectory(prefix="hinata-sign-") as directory:
        root = Path(directory)
        private = root / "private.der"
        private.write_bytes(_PRIVATE_DER_PREFIX + seed)
        try:
            os.chmod(private, 0o600)
        except OSError:
            pass
        public = root / "public.der"
        _run([_openssl(), "pkey", "-inform", "DER", "-in", str(private), "-pubout", "-outform", "DER", "-out", str(public)])
        encoded = public.read_bytes()
    if not encoded.startswith(_PUBLIC_DER_PREFIX) or len(encoded) != len(_PUBLIC_DER_PREFIX) + 32:
        raise ReleaseSigningError("OpenSSL returned an unexpected Ed25519 public key")
    return base64.b64encode(encoded[-32:]).decode("ascii")


def sign(payload: bytes, seed: bytes) -> str:
    if len(seed) != 32:
        raise ValueError("Ed25519 private seed must be exactly 32 bytes")
    with tempfile.TemporaryDirectory(prefix="hinata-sign-") as directory:
        root = Path(directory)
        private = root / "private.der"
        message = root / "payload.bin"
        signature = root / "signature.bin"
        private.write_bytes(_PRIVATE_DER_PREFIX + seed)
        message.write_bytes(payload)
        try:
            os.chmod(private, 0o600)
        except OSError:
            pass
        _run([
            _openssl(), "pkeyutl", "-sign", "-rawin", "-keyform", "DER",
            "-inkey", str(private), "-in", str(message), "-out", str(signature),
        ])
        raw = signature.read_bytes()
    if len(raw) != 64:
        raise ReleaseSigningError("OpenSSL returned an invalid Ed25519 signature")
    return base64.b64encode(raw).decode("ascii")


def verify(payload: bytes, signature_b64: str, public_key_b64: str) -> bool:
    try:
        raw_sig = base64.b64decode(signature_b64, validate=True)
        raw_pub = base64.b64decode(public_key_b64, validate=True)
    except (ValueError, TypeError):
        return False
    if len(raw_sig) != 64 or len(raw_pub) != 32:
        return False
    with tempfile.TemporaryDirectory(prefix="hinata-verify-") as directory:
        root = Path(directory)
        public = root / "public.der"
        message = root / "payload.bin"
        signature = root / "signature.bin"
        public.write_bytes(_PUBLIC_DER_PREFIX + raw_pub)
        message.write_bytes(payload)
        signature.write_bytes(raw_sig)
        try:
            result = subprocess.run(
                [_openssl(), "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                 "-inkey", str(public), "-in", str(message), "-sigfile", str(signature)],
                capture_output=True, timeout=8.0, check=False, shell=False,
                env=clean_subprocess_env(), stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0
