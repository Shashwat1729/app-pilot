"""Optional local embedding backend (no API key, no network at inference time).

Enabled with `EMBEDDING_MODEL=<sentence-transformers model name>` after `uv pip install sentence-transformers` (kept out of the lockfile: it pulls in torch).
The first use downloads the model from the Hugging Face hub (network, no key). If the package or model is
unavailable, AppPilot logs a warning and continues with lexical matching, which is the tested default.
"""
from __future__ import annotations

import asyncio
from typing import Any

import structlog

from apppilot.skills.matching import EmbeddingProvider

log = structlog.get_logger()


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found,unused-ignore]  # optional dependency

        self._model: Any = SentenceTransformer(model_name)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = await asyncio.to_thread(lambda: self._model.encode(texts, normalize_embeddings=True))
        return [list(map(float, v)) for v in vecs]


def build_embedder(model_name: str | None) -> EmbeddingProvider | None:
    if not model_name:
        return None
    try:
        return SentenceTransformerEmbedder(model_name)
    except Exception as e:  # noqa: BLE001 - optional feature must never stop startup
        log.warning("embedding_backend_unavailable", model=model_name, error=str(e)[:200], fallback="lexical matching")
        return None
