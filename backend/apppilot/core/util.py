from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:16]}"


def utcnow() -> datetime:
    return datetime.now(UTC)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def url_pattern_matches(pattern: str, url: str) -> bool:
    """Literal-or-regex match of a skill's URL pattern.

    A pattern that starts with '/' and names no query is matched against the URL *path* only, so '/customers' does not match
    '/login?next=/customers'. Any other pattern (a query, a host, a full URL) is matched against the whole URL."""
    import re
    from urllib.parse import urlparse

    target = urlparse(url).path if pattern.startswith("/") and "?" not in pattern and "://" not in pattern else url
    if pattern in target:
        return True
    try:
        return bool(re.search(pattern, target))
    except re.error:
        return False
