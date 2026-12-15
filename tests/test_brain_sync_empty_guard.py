"""brain_sync must never overwrite real context files with an empty sync.

Regression: on 2026-12-15 a cron ran `brain_sync(target="hermes")` against an
empty local store (the real brain lives on another host). Every recall came
back empty, so handle_brain_sync wrote "No memories stored yet." /
"No user facts stored yet." / "_No soul memories yet._" over the live
~/.hermes/memories/MEMORY.md, USER.md and ~/.hermes/SOUL.md.

The guard: when a section's recall is empty and the file on disk already holds
real content, keep the file and record the skip in the result.
"""
from __future__ import annotations

import concurrent.futures
from types import SimpleNamespace
from unittest.mock import patch

from src.connectors.base import BrainStats, _run_async

REAL_MEMORY = "MEMORY [42/2200 chars]\n§the user's real standing fact [<remember>]"
REAL_USER = "USER PROFILE [30/1375 chars]\n§the user is a real person [<remember>]"
REAL_SOUL = "# Agent Soul — synced from duckbot-rag-memory procedural tier\n\n§ a real directive"


class _EmptyMemory:
    """Memory whose recall always comes back empty (empty store / dead embedder)."""

    async def recall(self, *a, **kw):
        return [], BrainStats()


class _FullMemory:
    """Memory whose recall returns one hit for every query."""

    async def recall(self, *a, tier=None, **kw):
        hit = SimpleNamespace(
            text="a real synced fact",
            metadata={"importance": 0.9, "source_path": "unit-test"},
            tier=SimpleNamespace(value="episodic"),
        )
        if tier == "procedural":
            hit = SimpleNamespace(
                text="a real standing directive",
                metadata={"importance": 0.95, "source_path": "unit-test"},
                tier=SimpleNamespace(value="procedural"),
            )
        return [hit], BrainStats()


def _sync(memory_cls, hermes_home):
    from src.mcp_server import handle_brain_sync

    with patch("src.mcp_server.Memory", memory_cls), patch.dict(
        "os.environ", {"HERMES_HOME": str(hermes_home)}
    ):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(
                _run_async,
                handle_brain_sync({"target": "hermes", "memory_k": 2, "user_k": 2}),
            ).result()


def _seed(hermes_home, memory=REAL_MEMORY, user=REAL_USER, soul=REAL_SOUL):
    (hermes_home / "memories").mkdir(parents=True, exist_ok=True)
    (hermes_home / "memories" / "MEMORY.md").write_text(memory, encoding="utf-8")
    (hermes_home / "memories" / "USER.md").write_text(user, encoding="utf-8")
    (hermes_home / "SOUL.md").write_text(soul, encoding="utf-8")


def test_empty_sync_keeps_real_files(tmp_path):
    _seed(tmp_path)
    result = _sync(_EmptyMemory, tmp_path)

    files = result["files"]
    for key in ("hermes/MEMORY.md", "hermes/USER.md", "hermes/SOUL.md"):
        assert files[key].startswith("SKIPPED"), (key, files[key])

    assert (tmp_path / "memories" / "MEMORY.md").read_text(encoding="utf-8") == REAL_MEMORY
    assert (tmp_path / "memories" / "USER.md").read_text(encoding="utf-8") == REAL_USER
    assert (tmp_path / "SOUL.md").read_text(encoding="utf-8") == REAL_SOUL


def test_empty_sync_still_writes_placeholders_to_fresh_files(tmp_path):
    """A first-ever sync into an empty tree may write the placeholder (nothing to lose)."""
    (tmp_path / "memories").mkdir(parents=True)
    result = _sync(_EmptyMemory, tmp_path)

    assert result["files"]["hermes/MEMORY.md"] == str(tmp_path / "memories" / "MEMORY.md")
    assert "No memories stored yet." in (
        tmp_path / "memories" / "MEMORY.md"
    ).read_text(encoding="utf-8")
    assert "No soul memories yet." in (tmp_path / "SOUL.md").read_text(encoding="utf-8")


def test_empty_sync_may_overwrite_an_existing_placeholder(tmp_path):
    _seed(
        tmp_path,
        memory="MEMORY [0/2200 chars]\n§No memories stored yet.",
        user="USER PROFILE [0/1375 chars]\n§No user facts stored yet.",
        soul="# Agent Soul\n\n_No soul memories yet._",
    )
    result = _sync(_EmptyMemory, tmp_path)
    assert result["files"]["hermes/MEMORY.md"] == str(tmp_path / "memories" / "MEMORY.md")


def test_non_empty_sync_writes_normally(tmp_path):
    _seed(tmp_path)
    result = _sync(_FullMemory, tmp_path)
    files = result["files"]
    for key in ("hermes/MEMORY.md", "hermes/USER.md", "hermes/SOUL.md"):
        assert not files[key].startswith("SKIPPED"), (key, files[key])
    assert "a real synced fact" in (tmp_path / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "a real standing directive" in (tmp_path / "SOUL.md").read_text(encoding="utf-8")
