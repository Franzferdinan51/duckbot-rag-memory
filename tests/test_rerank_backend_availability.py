"""Backend selection must verify what is actually served.

Before this, `Qwen3RerankerBackend.available()` returned True whenever anything
answered /v1/models, so an uninstalled model (qwen3-reranker-0.6b is not in the
LM Studio catalog) still won the backend pick, and its score() then posted a
chat payload at whatever URL was configured and returned 0.0 for every doc —
rerank silently off while reporting enabled.

Verified live 2026-12-15 with llama-server --rerank serving Qwen3-Reranker-4B
Q4_K_M: with LMSTUDIO_RERANK_URL=.../v1/rerank the pick is LMStudioBackend and
scores are real (0.073 / 0.032 on a coffee query over 4 docs, 0.19 s).
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from src.rerank import LMStudioBackend, Qwen3RerankerBackend, _models_url, reset_backend


@pytest.fixture(autouse=True)
def _reset():
    reset_backend()
    yield
    reset_backend()


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class _Client:
    """Stand-in for httpx.Client — answers GET /models with a fixed payload."""

    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, headers=None):
        self.urls.append(url)
        return _Resp(200, self.payload)

    def post(self, url, json=None, headers=None):
        self.urls.append(url)
        return _Resp(200, self.payload)


def test_models_url_maps_chat_and_rerank_endpoints():
    assert _models_url("http://127.0.0.1:1234/v1/chat/completions") == "http://127.0.0.1:1234/v1/models"
    assert _models_url("http://127.0.0.1:8091/v1/rerank") == "http://127.0.0.1:8091/v1/models"
    assert _models_url("http://127.0.0.1:8091/v1/rerank/") == "http://127.0.0.1:8091/v1/models"


def test_chat_backend_refuses_a_rerank_url():
    be = Qwen3RerankerBackend(url="http://127.0.0.1:8091/v1/rerank", model="whatever")
    client = _Client({"data": [{"id": "whatever"}]})
    with patch("httpx.Client", lambda *a, **k: client):
        assert be.available() is False
    assert client.urls == [], "must not probe at all when the URL is not a chat endpoint"


def test_chat_backend_false_when_model_not_served():
    be = Qwen3RerankerBackend(
        url="http://127.0.0.1:1234/v1/chat/completions", model="qwen3-reranker-0.6b"
    )
    client = _Client({"data": [{"id": "text-embedding-nomic-embed-text-v1.5"}]})
    with patch("httpx.Client", lambda *a, **k: client):
        assert be.available() is False
    assert client.urls == ["http://127.0.0.1:1234/v1/models"]


def test_chat_backend_true_when_model_served():
    be = Qwen3RerankerBackend(
        url="http://127.0.0.1:1234/v1/chat/completions", model="qwen3-reranker-0.6b"
    )
    client = _Client({"data": [{"id": "qwen3-reranker-0.6b"}]})
    with patch("httpx.Client", lambda *a, **k: client):
        assert be.available() is True


def test_rerank_endpoint_backend_requires_results():
    be = LMStudioBackend(url="http://127.0.0.1:1234/v1/rerank", model="anything")
    # LM Studio's "unexpected endpoint" body is a 200 with an error key
    bad = _Client({"error": "Unexpected endpoint or method. (POST /v1/rerank)"})
    with patch("httpx.Client", lambda *a, **k: bad):
        assert be.available() is False
    good = _Client({"results": [{"index": 0, "relevance_score": 0.9}]})
    with patch("httpx.Client", lambda *a, **k: good):
        assert be.available() is True


def test_rerank_endpoint_backend_false_on_4xx():
    class _Four(_Client):
        def post(self, url, json=None, headers=None):
            return _Resp(404, {"error": "not found"})

    be = LMStudioBackend(url="http://127.0.0.1:1234/v1/rerank", model="anything")
    with patch("httpx.Client", lambda *a, **k: _Four({})):
        assert be.available() is False
