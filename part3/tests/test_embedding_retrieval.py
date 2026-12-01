from dataclasses import replace
from types import SimpleNamespace

from lab_compliance_agent.embedding_retrieval import (
    CHUNK_CHARS,
    DEFAULT_MODEL,
    EmbeddingRetrieval,
    chunk_section,
    embedding_text,
)
from lab_compliance_agent.knowledge import KnowledgeBase, SOPSection, parse_sop


class EmbeddingStub:
    def __init__(self):
        self.embeddings = self
        self.calls = []

    def create(self, *, model, input, encoding_format):
        self.calls.append((model, input))
        assert encoding_format == "float"
        return SimpleNamespace(data=[
            SimpleNamespace(
                index=index,
                embedding=[2, 0] if "humidity" in text.casefold() or text == "Too damp?" else [0, 3],
            )
            for index, text in reversed(list(enumerate(input)))
        ])


def test_embedding_default(monkeypatch):
    monkeypatch.delenv("SOP_RETRIEVAL_BACKEND")
    monkeypatch.setattr("lab_compliance_agent.retrieval.dotenv_values", lambda path: {})
    assert isinstance(KnowledgeBase().retrieval, EmbeddingRetrieval)


def test_cross_sop_cosine_and_incremental_tenant_cache(tmp_path):
    humidity = SOPSection("SOP-108", 1, "Environment", "5.1", "Humidity", "Notify the supervisor.", "a.md")
    balance = SOPSection("SOP-111", 1, "Balances", "1", "Calibration", "Check the weights.", "b.md")
    client = EmbeddingStub()
    backend = EmbeddingRetrieval([balance, humidity], tmp_path, "alpha", client=client, model=DEFAULT_MODEL)

    assert backend.search("SOP-999 Too damp?") == []
    assert backend.search("SOP-108 section 5.1.") == [humidity]
    assert client.calls == []
    assert backend.search("Too damp? SOP-108") == [humidity]
    assert client.calls[-1] == (DEFAULT_MODEL, [embedding_text(humidity)])
    assert backend.search("Too damp?") == [humidity]
    assert client.calls[-1] == (DEFAULT_MODEL, [embedding_text(balance)])
    assert backend.search("Too damp? SOP-108") == [humidity]
    assert client.calls[-1] == (DEFAULT_MODEL, ["Too damp?"])
    assert backend.search("Too damp?", "SOP-111") == []
    assert client.calls[-1] == (DEFAULT_MODEL, ["Too damp?"])

    updated = replace(humidity, content="Notify the shift lead.")
    resumed = EmbeddingRetrieval([balance, updated], tmp_path, "alpha", client=client, model=DEFAULT_MODEL)
    assert resumed.search("Too damp?") == [updated]
    assert client.calls[-1][1] == [embedding_text(updated)]

    isolated = EmbeddingRetrieval([balance], tmp_path, "beta", client=client, model=DEFAULT_MODEL)
    assert isolated.search("Too damp?") == []
    assert client.calls[-1][1] == [embedding_text(balance)]


def test_chunks_preserve_citations_and_do_not_repeat_nested_text(tmp_path):
    sop = tmp_path / "sop.md"
    table = "| Metric | Limit |\n| --- | --- |\n| pH | 7 |"
    sop.write_text(
        "# SOP-123: Example\n**Revision:** 2\n## 1. Parent\nParent text\n"
        f"### 1.1 Child\n{table}\n\n" + "Long paragraph. " * 200,
        encoding="utf-8",
    )
    parent, child = parse_sop(sop)
    assert parent.content == "Parent text"
    chunks = chunk_section(child)
    assert chunks[0].content.startswith(table)
    assert all(0 < len(chunk.content) <= CHUNK_CHARS for chunk in chunks)
    assert all((chunk.sop_id, chunk.revision, chunk.section, chunk.file) == ("SOP-123", 2, "1.1", "sop.md") for chunk in chunks)
