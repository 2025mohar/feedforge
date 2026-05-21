"""Lazy-loaded sentence-transformers encoder."""
from __future__ import annotations

from functools import lru_cache

import numpy as np

from common.config import settings


@lru_cache(maxsize=1)
def _model():
    # imported lazily so the module is cheap to import in tests
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(settings.embed_model)


def encode(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, settings.embed_dim), dtype=np.float32)
    vecs = _model().encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(vecs, dtype=np.float32)
