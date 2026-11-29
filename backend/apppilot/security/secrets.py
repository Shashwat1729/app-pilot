"""Credential storage: Fernet-encrypted at rest. Key from SECRETS_KEY or a generated 0600 key file."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from apppilot.core.config import Settings
from apppilot.core.errors import IntegrityError


class SecretBox:
    def __init__(self, key: bytes) -> None:
        self._f = Fernet(key)

    @classmethod
    def from_settings(cls, s: Settings) -> SecretBox:
        if s.secrets_key:
            return cls(s.secrets_key.get_secret_value().encode())
        path = Path(s.data_dir) / ".secret.key"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(Fernet.generate_key())
            with contextlib.suppress(OSError):  # best-effort on Windows
                os.chmod(path, 0o600)
        return cls(path.read_bytes())

    def seal(self, data: dict[str, Any]) -> str:
        return self._f.encrypt(json.dumps(data).encode()).decode()

    def open(self, blob: str) -> dict[str, Any]:
        try:
            return dict(json.loads(self._f.decrypt(blob.encode())))
        except (InvalidToken, ValueError) as e:
            raise IntegrityError("secret could not be decrypted (wrong key or corrupted)") from e
