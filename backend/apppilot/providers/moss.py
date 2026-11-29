"""Moss retrieval adapter.

Uses only these SDK calls: `MossClient(project_id, project_key)`,
`await client.load_index(name)` and `await client.query(name, text, QueryOptions(top_k=n))` returning `.docs`
with `.score` and `.text`. Nothing else is assumed: it does not create or upload
indexes. Moss Inference and Tasks have their own adapters (`inference/`, `providers/moss_tasks.py`). The SDK (`pip install moss`) is imported lazily, so AppPilot runs
without it. Every failure degrades to "no external results": retrieval is advisory and never blocks a task.
Retrieved text is untrusted: callers must scan it before use.
"""
from __future__ import annotations

import asyncio
from typing import Any

import structlog

from apppilot.providers.interfaces import RetrievedDoc

log = structlog.get_logger(__name__)


class MossRetrieval:
    name = "moss"

    def __init__(self, project_id: str, project_key: str, index_name: str, *, timeout_s: float = 8.0, top_k: int = 3, client: Any = None, query_options: Any = None) -> None:
        self.project_id, self.index_name, self.timeout_s, self.top_k = project_id, index_name, timeout_s, max(1, min(top_k, 10))
        self._key = project_key
        self._client = client  # injectable for tests
        self._opts = query_options  # injectable for tests (QueryOptions type)
        self._loaded = False

    def _ensure_client(self) -> Any:
        if self._client is None:
            from moss import MossClient  # type: ignore[import-not-found,unused-ignore]  # lazy: optional dependency
            self._client = MossClient(self.project_id, self._key)
        return self._client

    async def search(self, query: str, top_k: int = 3) -> list[RetrievedDoc]:
        try:
            return await asyncio.wait_for(self._search(query, top_k), self.timeout_s)
        except Exception as e:  # noqa: BLE001 - advisory enhancement; never block or leak the key
            log.warning("moss_retrieval_unavailable", error=type(e).__name__, index=self.index_name)
            return []

    async def _search(self, query: str, top_k: int) -> list[RetrievedDoc]:
        client = self._ensure_client()
        if not self._loaded:
            await client.load_index(self.index_name)  # "load once, then recall on every step"
            self._loaded = True
        opts = self._opts(top_k=top_k) if self._opts else _query_options(top_k)
        res = await client.query(self.index_name, query, opts)
        return [RetrievedDoc(text=str(d.text), score=float(d.score), source="moss") for d in list(res.docs)[:top_k]]


def _query_options(top_k: int) -> Any:
    from moss import QueryOptions  # type: ignore[import-not-found,unused-ignore]
    return QueryOptions(top_k=top_k)


def build_retrieval(project_id: str | None, project_key: str | None, index_name: str, top_k: int = 3) -> MossRetrieval | None:
    """None unless BOTH id and key are configured. Constructing never contacts the network."""
    return MossRetrieval(project_id, project_key, index_name, top_k=top_k) if project_id and project_key else None
