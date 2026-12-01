"""Adapter contract and backend selection for SOP retrieval."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from dotenv import dotenv_values

from .config import PROJECT_ROOT, ConfigurationError

if TYPE_CHECKING:
    from .knowledge import SOPSection

SOP_ID_RE = re.compile(r"\bSOP[- ]?(\d{3})\b", re.IGNORECASE)


def requested_sop_ids(query: str) -> set[str]:
    return {f"SOP-{match}" for match in SOP_ID_RE.findall(query)}


def requested_sop_id(query: str) -> str | None:
    ids = requested_sop_ids(query)
    return next(iter(ids)) if len(ids) == 1 else None


class RetrievalAdapter(Protocol):
    def search(self, query: str, sop_id: str | None = None, limit: int = 4) -> list[SOPSection]: ...


def build_retrieval(
    sections: list[SOPSection], criteria: list[dict], sop_dir: Path, tenant: str,
    backend: str | None = None,
) -> RetrievalAdapter:
    if backend is None:
        backend = os.environ.get("SOP_RETRIEVAL_BACKEND")
        if backend is None:
            backend = dotenv_values(PROJECT_ROOT / ".env").get("SOP_RETRIEVAL_BACKEND", "embedding")
    if backend == "lexic":
        from .lexic_retrieval import LexicRetrieval

        return LexicRetrieval(sections, criteria)
    if backend == "embedding":
        from .embedding_retrieval import EmbeddingRetrieval

        return EmbeddingRetrieval(sections, sop_dir, tenant)
    raise ConfigurationError("SOP_RETRIEVAL_BACKEND must be embedding or lexic")
