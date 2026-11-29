"""Retrieval provider abstraction: search an external index for context. Provider-independent (Moss is one adapter)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class RetrievedDoc:
    text: str
    score: float
    source: str = ""


class RetrievalProvider(Protocol):
    name: str

    async def search(self, query: str, top_k: int = 3) -> list[RetrievedDoc]: ...
