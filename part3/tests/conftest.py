import pytest


@pytest.fixture(autouse=True)
def offline_retrieval(monkeypatch):
    monkeypatch.setenv("SOP_RETRIEVAL_BACKEND", "lexic")
