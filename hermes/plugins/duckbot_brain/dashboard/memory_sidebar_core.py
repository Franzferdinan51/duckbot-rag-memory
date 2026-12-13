"""Read-only data layer for the Duck-Memory desktop plugin.

Pure functions over the profile's ``state.db`` (via a read-only
``persistence_assembly.open_persistence_reader`` handle) and the persistent
memory files (``MEMORY.md`` / ``USER.md``). No writes anywhere, no LLM calls.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Sources that are activity records rather than real conversations: automated
# runs (cron), delegated worker runs (subagent, kanban) and tool/one-shot
# integrations (the desktop's own INTERNAL_LISTING_SOURCES deny-list).
NON_CONVERSATION_SOURCES = ("cron", "subagent", "kanban", "tool", "oneshot")


def _iso(ts) -> str:
    """Epoch seconds -> ISO-8601 UTC string ('' when unknown/unparseable)."""
    try:
        ts = float(ts)
        if not ts:
            return ""
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


# ---------------------------------------------------------------------------
# Persistent memory files (MEMORY.md / USER.md)
# ---------------------------------------------------------------------------

def _read_store(root: Path, filename: str) -> dict[str, Any]:
    path = root / filename
    empty = {"file": filename, "path": str(path), "exists": False, "chars": 0, "entries": []}
    if not path.is_file():
        return empty
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return empty
    from tools.memory_tool import ENTRY_DELIMITER
    entries = [e.strip() for e in text.split(ENTRY_DELIMITER)]
    entries = [e for e in entries if e]
    return {"file": filename, "path": str(path), "exists": True, "chars": len(text), "entries": entries}


def read_memory() -> dict[str, Any]:
    """Read MEMORY.md + USER.md from the profile's memory dir."""
    from tools.memory_tool import get_memory_dir
    root = Path(get_memory_dir())
    memory = _read_store(root, "MEMORY.md")
    user = _read_store(root, "USER.md")
    return {
        "memory": memory,
        "user": user,
        "memory_count": len(memory["entries"]),
        "user_count": len(user["entries"]),
        "memory_chars": memory["chars"],
        "user_chars": user["chars"],
    }


def search_memory(q: str = "", store: str = "all", limit: int = 200) -> dict[str, Any]:
    """Return MEMORY.md/USER.md entries as {store, text}, optionally filtered by substring."""
    data = read_memory()
    needle = (q or "").strip().lower()
    stores = []
    if store in ("all", "memory"):
        stores.append(("memory", data["memory"]))
    if store in ("all", "user"):
        stores.append(("user", data["user"]))
    entries = []
    total = 0
    for store_name, s in stores:
        for entry in s.get("entries", []):
            if needle and needle not in entry.lower():
                continue
            total += 1  # the true match count, even past the display limit
            if len(entries) < limit:
                entries.append({"store": store_name, "text": entry})
    return {"entries": entries, "total": total, "query": q or "", "store": store, "limit": limit}


# ---------------------------------------------------------------------------
# Sessions (state.db, via a read-only persistence reader)
# ---------------------------------------------------------------------------

def _session_info(row: dict[str, Any]) -> dict[str, Any]:
    last_active = float(row.get("last_active") or row.get("last_activity_at") or row.get("started_at") or 0)
    return {
        "id": row.get("id"),
        "title": row.get("title"),
        "source": row.get("source"),
        "message_count": row.get("message_count"),
        "started_at": float(row.get("started_at") or 0),
        "last_active": last_active,
        "updated_at": _iso(last_active),
        "preview": row.get("preview") or "",
    }


def _listing(limit: int, q: str = ""):
    """The listing query this plugin uses: full history (auto-archived
    sessions are still history — a memory browser must find them), real
    conversations only, newest activity first."""
    from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow

    query = SessionQuery(
        order=SessionOrder.LAST_ACTIVE,
        include_archived=True,
        exclude_sources=NON_CONVERSATION_SOURCES,
        search_text=(q.strip() or None),
    )
    return query, SessionWindow(limit=limit)


def _list_sessions(db, *, q: str = "", limit: int = 30) -> list[dict[str, Any]]:
    query, window = _listing(limit, q)
    entries = db.sessions.list_sessions(query, window)
    return [_session_info(e.as_list_row()) for e in entries]


def _fts_prefix(q: str) -> str:
    """Prefix wildcards so partial words match ("nimb" -> "nimb*"); quoted
    phrases and existing wildcards are kept as-is (the desktop's rule)."""
    import re

    return " ".join(
        tok if tok.startswith('"') or tok.endswith("*") else tok + "*"
        for tok in re.findall(r'"[^"]*"|\S+', q))


def search_sessions(db, q: str = "", limit: int = 30) -> dict[str, Any]:
    """Session search over the full history, in the desktop's three lanes:
    direct id matches first, then FTS5 message content, then title/id text.
    Each lane is best-effort; results dedupe by session id."""
    q = (q or "").strip()
    if not q:
        return {"sessions": _list_sessions(db, limit=limit), "query": "", "limit": limit}

    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(info: dict[str, Any], snippet: str = "") -> None:
        sid = info.get("id")
        if not sid or sid in seen or len(out) >= limit:
            return
        seen.add(sid)
        if snippet:
            info["snippet"] = snippet
        out.append(info)

    # Lane 1: direct id / unique-prefix matches.
    try:
        for entry in db.sessions.search_by_id(
            q, limit=limit, include_archived=True,
            exclude_sources=NON_CONVERSATION_SOURCES,
        ):
            add(_session_info(entry.as_list_row()))
    except Exception:
        pass

    # Lane 2: full-text message content, mapped back to session rows.
    try:
        hits = db.search.search_messages(
            _fts_prefix(q),
            exclude_sources=list(NON_CONVERSATION_SOURCES),
            limit=max(limit * 3, 30),
            fields=("session_id", "role", "snippet", "source", "model", "session_started"),
        )
        for hit in hits:
            if len(out) >= limit:
                break
            sid = hit.session_id
            if not sid:
                continue
            try:
                sid = db.lineage.tip(sid) or sid
            except Exception:
                pass
            if sid in seen:
                continue
            try:
                entry = db.sessions.summary(sid)
            except Exception:
                entry = None
            if entry is None:
                continue
            row = entry.session
            add(_session_info({
                "id": row.session_id or sid,
                "title": row.title,
                "source": row.source,
                "message_count": row.message_count,
                "started_at": row.started_at,
                "last_active": entry.last_active or row.started_at,
                "preview": entry.preview or "",
            }), snippet=hit.snippet or "")
    except Exception:
        pass

    # Lane 3: title / id text matches (the listing's own search filter).
    if len(out) < limit:
        try:
            query, window = _listing(limit - len(out), q)
            for entry in db.sessions.list_sessions(query, window):
                add(_session_info(entry.as_list_row()))
        except Exception:
            pass

    return {"sessions": out, "query": q, "limit": limit}


def recent_sessions(db, limit: int = 8) -> list[dict[str, Any]]:
    return _list_sessions(db, q="", limit=limit)


def count_sessions(db) -> int:
    from persistence.conversation.sessions import SessionCountQuery

    try:
        return db.sessions.count_sessions(SessionCountQuery(
            include_archived=True,
            exclude_children=True,
            exclude_sources=NON_CONVERSATION_SOURCES,
        ))
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

def build_overview(db) -> dict[str, Any]:
    mem = read_memory()
    return {
        "memory_entries": mem["memory_count"] + mem["user_count"],
        "memory_chars": mem["memory_chars"] + mem["user_chars"],
        "session_count": count_sessions(db),
        "active_provider": None,
        "recent_sessions": recent_sessions(db, limit=8),
        "generated_at": _iso(datetime.now(tz=timezone.utc).timestamp()),
    }