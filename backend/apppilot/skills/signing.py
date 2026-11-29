"""Optional Ed25519 package signatures.

A signature proves that *the holder of a private key* produced exactly this manifest (which in turn pins every
file by SHA-256). It does NOT prove who that key belongs to: trust is a local decision (`TRUSTED_SIGNERS`, a list
of key fingerprints you obtained out-of-band). A valid signature from an unknown key is shown as such and never
skips review; even a trusted signature still imports as an untrusted DRAFT that a human must approve.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import os
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

ALGORITHM = "ed25519"


def fingerprint(public_raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(public_raw).hexdigest()[:32]


def _public_raw(key: Ed25519PrivateKey | Ed25519PublicKey) -> bytes:
    pub = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    return pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def load_or_create_key(path: Path) -> Ed25519PrivateKey:
    """The installation's signing key. Created on first use, kept next to the data (back it up; never share it)."""
    if path.exists():
        return Ed25519PrivateKey.from_private_bytes(path.read_bytes())
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    path.write_bytes(key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()))
    with contextlib.suppress(OSError):  # best-effort on Windows
        os.chmod(path, 0o600)
    return key


def public_info(key: Ed25519PrivateKey) -> dict[str, str]:
    raw = _public_raw(key)
    return {"algorithm": ALGORITHM, "public_key": base64.b64encode(raw).decode(), "fingerprint": fingerprint(raw)}


def sign(manifest_text: str, key: Ed25519PrivateKey, signer: str = "") -> dict[str, Any]:
    raw = _public_raw(key)
    return {"algorithm": ALGORITHM, "public_key": base64.b64encode(raw).decode(), "fingerprint": fingerprint(raw), "signer": signer[:80],
            "signature": base64.b64encode(key.sign(manifest_text.encode("utf-8"))).decode()}


def verify(manifest_text: str, sig: dict[str, Any]) -> tuple[bool, str | None]:
    """(valid, fingerprint). Never raises on malformed input."""
    try:
        if sig.get("algorithm") != ALGORITHM:
            return False, None
        raw = base64.b64decode(str(sig["public_key"]), validate=True)
        if len(raw) != 32:
            return False, None
        fp = fingerprint(raw)
        if sig.get("fingerprint") != fp:
            return False, fp
        Ed25519PublicKey.from_public_bytes(raw).verify(base64.b64decode(str(sig["signature"]), validate=True), manifest_text.encode("utf-8"))
        return True, fp
    except (InvalidSignature, KeyError, ValueError, TypeError):
        return False, None
