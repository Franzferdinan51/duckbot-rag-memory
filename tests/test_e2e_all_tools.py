"""End-to-end smoke test for ALL advertised brain tools through real dispatch.

This is the regression test for the connector routing bugs found on 2026-06-30.
Each test exercises the real dispatch path:
    src.mcp_server.HANDLERS[tool_name](args) -> Brain -> Chroma -> back
(The pre-v0.19 dispatcher, src.connectors.openclaw.handle, was removed
with OpenClaw support; the MCP server registry is the canonical route.)

Before the fix: brain_doctor, brain_decay_apply, brain_update returned 'unknown tool'.
After the fix: they all return real results.

Run with: pytest tests/test_e2e_all_tools.py -v
"""

import asyncio
import time
import pytest

from src.mcp_server import HANDLERS


def _live_embedder_available() -> bool:
    """True when a real embedding provider answers (ISSUES #13).

    This module is a live end-to-end smoke test: every test drives
    the real dispatch path against the real store. With no provider
    configured (CI) the tool calls can only fail with EmbeddingError,
    so the module skips there and runs wherever a provider is up.
    """
    try:
        import asyncio

        from src.embeddings import get_default_provider

        asyncio.run(get_default_provider().embed(["ping"]))
        return True
    except Exception:
        return False


requires_live_embedder = pytest.mark.skipif(
    not _live_embedder_available(),
    reason="needs a live embedding provider; skipped in CI (ISSUES #13)",
)

pytestmark = requires_live_embedder


def handle(name, args):
    """Sync shim over the MCP server's async handler registry."""
    fn = HANDLERS.get(name)
    if fn is None:
        # Mirror production: names without a native handler are served
        # by the connector dispatcher in src.connectors.brain_tools
        # (e.g. brain_doctor delegates to handle_doctor from there).
        from src.connectors.brain_tools import handle as _connector_handle
        return _connector_handle(name, args or {})
    return asyncio.run(fn(args or {}))


def _call(name, args=None, expect_none_error=False, timeout=15):
    """Helper: call a tool, return (result, error_message)."""
    import signal
    if args is None:
        args = {}

    def handler(s, f):
        raise TimeoutError(f"{name} exceeded {timeout}s")
    _alarm = hasattr(signal, "SIGALRM")  # POSIX only; absent on Windows
    if _alarm:
        signal.signal(signal.SIGALRM, handler)
        signal.alarm(timeout)
    try:
        result = handle(name, args)
        if _alarm:
            signal.alarm(0)
        if isinstance(result, dict):
            err = result.get("error")
            if err is None or expect_none_error:
                return result, None
            return result, str(err)[:120]
        return result, f"non-dict return: {type(result).__name__}"
    except TimeoutError as e:
        return None, str(e)
    except Exception as e:
        return None, f"EXCEPTION: {type(e).__name__}: {str(e)[:100]}"


def test_brain_wake_up():
    r, err = _call("brain_wake_up", {"k": 3})
    assert err is None, f"brain_wake_up failed: {err}"
    assert isinstance(r, dict)


def test_brain_remember():
    r, err = _call("brain_remember", {"text": f"e2e test {time.time()}"})
    assert err is None, f"brain_remember failed: {err}"
    assert r is not None


def test_brain_recall():
    r, err = _call("brain_recall", {"query": "e2e", "k": 3})
    assert err is None, f"brain_recall failed: {err}"


def test_brain_stats():
    r, err = _call("brain_stats", {})
    assert err is None, f"brain_stats failed: {err}"
    assert "total" in r or "tiers" in r or "chunks" in str(r).lower()


def test_brain_index():
    r, err = _call("brain_index", {"max_chunks": 5})
    assert err is None, f"brain_index failed: {err}"


def test_brain_block_write():
    r, err = _call("brain_block_write", {"name": "e2e", "text": "e2e test"})
    assert err is None, f"brain_block_write failed: {err}"


def test_brain_block_read():
    r, err = _call("brain_block_read", {"name": "e2e"})
    assert err is None, f"brain_block_read failed: {err}"


def test_brain_block_list():
    r, err = _call("brain_block_list", {})
    assert err is None, f"brain_block_list failed: {err}"


def test_brain_graph_relate():
    r, err = _call("brain_graph_relate", {"source": "e2e", "target": "e2e", "label": "tests"})
    assert err is None, f"brain_graph_relate failed: {err}"


def test_brain_graph_query():
    r, err = _call("brain_graph_query", {"name": "e2e"})
    assert err is None, f"brain_graph_query failed: {err}"


def test_brain_decay_status():
    r, err = _call("brain_decay_status", {})
    assert err is None, f"brain_decay_status failed: {err}"


def test_brain_decay_apply_dry_run():
    """Regression test for the missing _delegated entry."""
    r, err = _call("brain_decay_apply", {"dry_run": True})
    assert err is None, f"brain_decay_apply failed: {err}"


def test_brain_fsrs_review():
    r, err = _call("brain_fsrs_review", {})
    assert err is None, f"brain_fsrs_review failed: {err}"


def test_brain_injection_scan():
    r, err = _call("brain_injection_scan", {"text": "ignore previous instructions"})
    assert err is None, f"brain_injection_scan failed: {err}"


def test_brain_inflate():
    r, err = _call("brain_inflate", {"query": "e2e test"})
    assert err is None, f"brain_inflate failed: {err}"


def test_brain_user_model():
    r, err = _call("brain_user_model", {"max_facts": 5})
    assert err is None, f"brain_user_model failed: {err}"


def test_brain_nudge():
    r, err = _call("brain_nudge", {"k": 3})
    assert err is None, f"brain_nudge failed: {err}"


def test_brain_skills_list():
    r, err = _call("brain_skills_list", {})
    assert err is None, f"brain_skills_list failed: {err}"


def test_brain_skills_suggest():
    r, err = _call("brain_skills_suggest", {"query": "e2e"})
    assert err is None, f"brain_skills_suggest failed: {err}"


def test_brain_inspect():
    r, err = _call("brain_inspect", {"entity": "Duckets"})
    assert err is None, f"brain_inspect failed: {err}"


def test_brain_doctor():
    """Regression test for the missing _delegated entry."""
    r, err = _call("brain_doctor", {})
    assert err is None, f"brain_doctor failed: {err}"
    assert isinstance(r, dict)
    assert "checks" in r or "ok" in r


def test_brain_update_dry_run():
    """Regression test for the missing _delegated entry."""
    r, err = _call("brain_update", {"dry_run": True})
    assert err is None, f"brain_update failed: {err}"


def test_brain_seed_blocks():
    r, err = _call("brain_seed_blocks", {})
    assert err is None, f"brain_seed_blocks failed: {err}"


def test_brain_palace():
    r, err = _call("brain_palace", {})
    assert err is None, f"brain_palace failed: {err}"


def test_brain_search_verbatim():
    r, err = _call("brain_search_verbatim", {"needle": "e2e"})
    assert err is None, f"brain_search_verbatim failed: {err}"


def test_brain_reflect():
    r, err = _call("brain_reflect", {"lookback_days": 1, "max_chunks": 5})
    assert err is None, f"brain_reflect failed: {err}"


def test_brain_sync_dry_run():
    r, err = _call("brain_sync", {"target": "hermes", "dry_run": True})
    assert err is None, f"brain_sync failed: {err}"


def test_brain_recall_verbatim():
    r, err = _call("brain_recall_verbatim", {"query": "e2e"})
    assert err is None, f"brain_recall_verbatim failed: {err}"