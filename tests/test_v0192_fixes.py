"""v0.19.2 regression tests — the 2026-12-05 brain wedge fixes.

Covers:
  - ChromaBackend.add_chunks writes delete-then-add, never upsert
    (queue replay of an upsert deadlocks hnswlib — ISSUES.md #9/#10).
  - ChromaBackend.queue_health reads embeddings_queue depth.
  - auto_detect_provider fails CLOSED when DUCKBOT_EMBEDDING=lmstudio
    is pinned but LM Studio is unreachable (no silent 384-dim local
    fallback), and the auto-detect local last resort is opt-in only.
"""
import pytest

import src.embeddings as emb
from src.embeddings import EmbeddingError, auto_detect_provider


# ---------------------------------------------------------------------------
# Chroma write path
# ---------------------------------------------------------------------------


def _make_chunks(n, start=0):
    from src.chunk import Chunk

    return [
        Chunk(
            text=f"v0192 chunk #{i}",
            source_path=f"/tmp/v0192_{i}.md",
            start_char=0,
            end_char=10,
            chunk_index=i,
            total_chunks=n,
        )
        for i in range(start, start + n)
    ]


def _embed(text: str):
    # Deterministic tiny embedding, dim must match backend default test dim.
    import hashlib

    h = hashlib.sha256(text.encode()).digest()
    return [b / 255.0 for b in h[:8]]


def test_chroma_reingest_deletes_before_add(tmp_path, monkeypatch):
    """Re-ingesting an existing id must delete it before adding, and
    must never call coll.upsert (the queue-poisoning write)."""
    from src.backends.chroma import ChromaBackend

    backend = ChromaBackend(persist_dir=tmp_path / "chroma", embedding_dim=8)
    coll = backend._collections["semantic"]
    events: list[str] = []

    real_delete, real_add, real_upsert = coll.delete, coll.add, coll.upsert

    def spy_delete(*a, **kw):
        events.append("delete")
        return real_delete(*a, **kw)

    def spy_add(*a, **kw):
        events.append("add")
        return real_add(*a, **kw)

    def spy_upsert(*a, **kw):
        events.append("upsert")
        return real_upsert(*a, **kw)

    monkeypatch.setattr(coll, "delete", spy_delete)
    monkeypatch.setattr(coll, "add", spy_add)
    monkeypatch.setattr(coll, "upsert", spy_upsert)

    chunks = _make_chunks(5)
    embs = [_embed(c.text) for c in chunks]
    backend.add_chunks(chunks, embs, tier="semantic")
    # First pass: nothing exists yet → adds only, no delete, no upsert.
    assert "upsert" not in events
    assert "delete" not in events
    assert events.count("add") >= 1

    events.clear()
    backend.add_chunks(chunks, embs, tier="semantic")
    # Second pass: every id exists → delete must precede the re-add.
    assert "upsert" not in events
    assert events.index("delete") < events.index("add")

    stats = backend.stats()
    semantic = sum(s.chunk_count for s in stats.tiers if s.name == "semantic")
    assert semantic == 5


def test_chroma_queue_health_reports_depth(tmp_path):
    from src.backends.chroma import ChromaBackend

    backend = ChromaBackend(persist_dir=tmp_path / "chroma", embedding_dim=8)
    health = backend.queue_health()
    assert health["depth"] is not None
    assert health["depth"] >= 0


# ---------------------------------------------------------------------------
# Embedder fail-closed
# ---------------------------------------------------------------------------


class _DeadLMStudio:
    """LMStudioEmbeddings stand-in whose server never answers."""

    def __init__(self, *args, **kwargs):
        self.base_url = "http://127.0.0.1:9/v1"
        self.model = "dead-model"
        self.dim = 768
        self.name = "lmstudio"

    async def _resolve_dim(self):
        return False

    async def _ensure_loaded(self):
        return None


@pytest.mark.asyncio
async def test_pinned_lmstudio_fails_closed(monkeypatch):
    """DUCKBOT_EMBEDDING=lmstudio + unreachable LM Studio must raise,
    never fall through to the 384-dim local provider."""
    monkeypatch.setenv("DUCKBOT_EMBEDDING", "lmstudio")
    monkeypatch.setattr(emb, "LMStudioEmbeddings", _DeadLMStudio)

    async def no_heal(provider):
        return False

    monkeypatch.setattr(emb, "_lmstudio_selfheal", no_heal)
    with pytest.raises(EmbeddingError, match="refusing to fall back"):
        await auto_detect_provider()


@pytest.mark.asyncio
async def test_auto_detect_local_fallback_is_opt_in(monkeypatch):
    """Without an explicit pin, the chain may try LM Studio → OpenAI,
    but the 384-dim local provider is only a last resort when the
    operator opts in via DUCKBOT_ALLOW_LOCAL_FALLBACK=1."""
    monkeypatch.delenv("DUCKBOT_EMBEDDING", raising=False)
    monkeypatch.delenv("DUCKBOT_ALLOW_LOCAL_FALLBACK", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(emb, "LMStudioEmbeddings", _DeadLMStudio)

    async def no_heal(provider):
        return False

    monkeypatch.setattr(emb, "_lmstudio_selfheal", no_heal)

    class FakeLocal:
        name = "local"
        dim = 384

    monkeypatch.setattr(emb, "LocalEmbeddings", FakeLocal)
    # sentence_transformers import must succeed for the gate to matter;
    # stub the module so the opt-in branch is reachable hermetically.
    import sys
    import types

    monkeypatch.setitem(sys.modules, "sentence_transformers", types.ModuleType("st"))

    with pytest.raises(EmbeddingError, match="No embedding provider available"):
        await auto_detect_provider()

    monkeypatch.setenv("DUCKBOT_ALLOW_LOCAL_FALLBACK", "1")
    provider = await auto_detect_provider()
    assert provider.name == "local"
