"""Section-aware semantic retrieval backed by OpenRouter and DiskCache."""

from __future__ import annotations

import hashlib
import math
import os
import re
import textwrap
from dataclasses import replace
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING

from diskcache import Cache
from dotenv import dotenv_values
from openai import OpenAI, OpenAIError

from .config import OPENROUTER_BASE_URL, PROJECT_ROOT, ConfigurationError, validate_tenant_id
from .retrieval import SOP_ID_RE, requested_sop_ids

if TYPE_CHECKING:
    from .knowledge import SOPSection

DEFAULT_MODEL = "openai/text-embedding-3-small"
CHUNK_CHARS = 1800
BATCH_SIZE = 64
MIN_SIMILARITY = 0.30
SECTION_REF = re.compile(r"(?:§|\bsection\s+)\s*(\d+(?:\.\d+)*)(?![\w]|\.\d)", re.I)


def chunk_section(section: SOPSection) -> list[SOPSection]:
    """Pack paragraphs and lists within their originating citation section."""
    chunks: list[SOPSection] = []
    pending = ""
    for paragraph in re.split(r"\n[ \t]*\n", section.content):
        if len(paragraph) <= CHUNK_CHARS:
            blocks = [paragraph]
        else:
            blocks = [
                piece for line in paragraph.splitlines()
                for piece in (
                    [line] if len(line) <= CHUNK_CHARS
                    else textwrap.wrap(line, width=CHUNK_CHARS, replace_whitespace=False)
                )
            ]
        for index, block in enumerate(blocks):
            separator = "\n" if index else "\n\n"
            combined = pending + separator + block if pending else block
            if len(combined) > CHUNK_CHARS:
                chunks.append(replace(section, content=pending))
                combined = block
            pending = combined
    if pending:
        chunks.append(replace(section, content=pending))
    return chunks


def embedding_text(chunk: SOPSection) -> str:
    return (
        f"{chunk.sop_id}: {chunk.title}\nSection {chunk.section}: {chunk.heading}\n"
        f"{chunk.content}"
    )


def normalized(values: list[float]) -> list[float]:
    norm = math.hypot(*values)
    if not norm or not math.isfinite(norm):
        raise ValueError("Invalid embedding vector")
    return [value / norm for value in values]


class EmbeddingRetrieval:
    def __init__(
        self, sections: list[SOPSection], sop_dir: Path, tenant: str, *,
        client: OpenAI | None = None, model: str | None = None,
    ):
        self.chunks = [chunk for section in sections for chunk in chunk_section(section)]
        self.cache_dir = sop_dir.resolve() / ".embeddings" / validate_tenant_id(tenant)
        values = dotenv_values(PROJECT_ROOT / ".env") if client is None or model is None else {}
        self.model = model or os.environ.get("SOP_EMBEDDING_MODEL", values.get("SOP_EMBEDDING_MODEL") or DEFAULT_MODEL)
        self.api_key = os.environ.get("OPENROUTER_API_KEY", values.get("OPENROUTER_API_KEY") or "")
        self.client = client

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if self.client is None:
            if not self.api_key.strip():
                raise ConfigurationError("OPENROUTER_API_KEY is required for embedding retrieval")
            self.client = OpenAI(api_key=self.api_key, base_url=OPENROUTER_BASE_URL, timeout=15, max_retries=1)
        try:
            result = self.client.embeddings.create(model=self.model, input=texts, encoding_format="float")
        except OpenAIError as exc:
            status = getattr(exc, "status_code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            raise RuntimeError(f"OpenRouter embedding request failed ({detail})") from None
        items = sorted(result.data, key=lambda item: item.index)
        if [item.index for item in items] != list(range(len(texts))):
            raise ValueError("Embedding response does not match the request")
        vectors = [normalized(item.embedding) for item in items]
        if len({len(vector) for vector in vectors}) != 1:
            raise ValueError("Embedding response has inconsistent vector dimensions")
        return vectors

    def _vectors(
        self, candidates: list[SOPSection], query_vector: list[float],
    ) -> dict[str, list[float]]:
        if self.cache_dir.resolve() != self.cache_dir:
            raise ValueError("Tenant embedding cache path is invalid")
        texts = {embedding_text(chunk) for chunk in candidates}
        keys = {
            text: ("sop-embedding-v1", self.model, hashlib.sha256(text.encode()).hexdigest())
            for text in sorted(texts)
        }
        with Cache(str(self.cache_dir), size_limit=64 * 1024 * 1024) as cache:
            vectors = {text: cache.get(key) for text, key in keys.items()}
            missing = iter(text for text, vector in vectors.items() if not vector or len(vector) != len(query_vector))
            while batch := list(islice(missing, BATCH_SIZE)):
                embeddings = self._embed(batch)
                if any(len(vector) != len(query_vector) for vector in embeddings):
                    raise ValueError("SOP and query embedding dimensions differ")
                with cache.transact(retry=True):
                    for text, vector in zip(batch, embeddings, strict=True):
                        cache[keys[text]] = vectors[text] = vector
        return vectors

    def search(self, query: str, sop_id: str | None = None, limit: int = 4) -> list[SOPSection]:
        ids = requested_sop_ids(query)
        if len(ids) > 1 or limit <= 0 or not query.strip():
            return []
        requested_id = next(iter(ids), sop_id.upper() if sop_id else None)
        references = set(SECTION_REF.findall(query))
        candidates = [
            chunk for chunk in self.chunks
            if (not requested_id or chunk.sop_id == requested_id)
            and (not references or chunk.section in references)
        ]
        if not candidates or (references and len(candidates) == 1 and requested_id):
            return candidates
        semantic_query = SOP_ID_RE.sub("", query).strip()
        if not semantic_query:
            return candidates[:limit]
        query_vector, = self._embed([semantic_query])
        vectors = self._vectors(candidates, query_vector)
        scored = [
            (sum(a * b for a, b in zip(query_vector, vectors[embedding_text(chunk)], strict=True)), chunk)
            for chunk in candidates
        ]
        scored.sort(key=lambda item: -item[0])
        return [chunk for score, chunk in scored if references or score >= MIN_SIMILARITY][:limit]
