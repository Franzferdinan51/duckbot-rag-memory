"""Duck-Memory dashboard backend — built-in memory, sessions, and the DuckBot brain.

Mounted by the host at /api/plugins/memory-sidebar/. Two data layers, kept
deliberately separate:

* Built-in memory + sessions (the original surface): every route opens the
  active profile's state.db READ-ONLY through a
  'persistence_assembly.open_persistence_reader' handle and reads MEMORY.md /
  USER.md from the profile's memory dir. No writes, no LLM calls.
* The DuckBot brain (only when the active profile's 'memory.provider' is
  'duckbot-brain'): served exclusively through the brain's own read paths via
  'brain_bridge' — a persistent stdio client for 'src.brain_worker'. This
  process never opens the brain's stores, so the single-opener rule holds even
  when the worker relays to a remote daemon over ssh.

The host scopes every /api/plugins/<name>/ request to the requesting profile
(the _config_profile_scope seam), so 'get_hermes_home()' here already
resolves to the active profile; the provider gate reads that profile's config.
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

_log = logging.getLogger(__name__)
router = APIRouter()

_CORE_MODULE = "hermes_dashboard_plugin_memory_sidebar_core"
_BRIDGE_MODULE = "hermes_dashboard_plugin_memory_sidebar_brain_bridge"
_LOAD_LOCK = threading.Lock()

# The memory provider value that activates the DuckBot brain.
_BRAIN_PROVIDER = "duckbot-brain"
# Tiers the brain accepts for recall/fsrs/decay filters and remember.
_VALID_TIERS = ("working", "episodic", "semantic", "procedural")

# Small in-process TTL cache for brain stats/ping. The router is already
# profile-scoped per request, so a module-level single entry per op is fine.
_CACHE_TTL = 30.0
_cache: dict = {}
_cache_lock = threading.Lock()


def _cache_get(name: str, now: float = None):
    now = time.monotonic() if now is None else now
    with _cache_lock:
        entry = _cache.get(name)
        if entry is None:
            return None
        ts, data = entry
        if now - ts >= _CACHE_TTL:
            return None
        return data


def _cache_put(name: str, data, now: float = None) -> None:
    now = time.monotonic() if now is None else now
    with _cache_lock:
        _cache[name] = (now, data)


def _cache_clear() -> None:
    with _cache_lock:
        _cache.clear()


def _brain_block_from_stats(stats, ping=None):
    """Compact overview brain block from a stats payload (never raises on
    odd shapes; missing fields stay None)."""
    if not isinstance(stats, dict):
        return None
    bridge = stats.get("bridge")
    if bridge is None and isinstance(ping, dict):
        bridge = ping.get("bridge")
    return {
        "chunks": stats.get("vector_chunks"),
        "entities": stats.get("graph_entities"),
        "relationships": stats.get("graph_relationships"),
        "quarantine_pending": stats.get("quarantine_pending"),
        "bridge": bridge,
        "bridge_ms": stats.get("bridge_ms"),
    }


def _sibling(name: str, filename: str):
    """A sibling module loaded by path (the host imports this file via
    'spec_from_file_location' with no package, so a relative import is unavailable)."""
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    with _LOAD_LOCK:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        path = Path(__file__).with_name(filename)
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load memory-sidebar module from {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(name, None)
            raise
        return mod


def _core():
    return _sibling(_CORE_MODULE, "memory_sidebar_core.py")


def _bridge():
    return _sibling(_BRIDGE_MODULE, "brain_bridge.py")


_SETTINGS_MODULE = "hermes_dashboard_plugin_memory_sidebar_settings"


def _sidebar_settings():
    return _sibling(_SETTINGS_MODULE, "sidebar_settings.py")


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


# ---------------------------------------------------------------------------
# Active profile + memory provider resolution
# ---------------------------------------------------------------------------

def _provider_from_config(home: Path) -> str:
    """Read memory.provider from the profile-scoped config.yaml.

    The host has already scoped this request to the active profile, so 'home'
    is that profile's directory. Proper YAML parse first, then an
    indentation-aware line scan as a dependency-free fallback. Read-only.
    """
    cfg_path = Path(home) / "config.yaml"
    if not cfg_path.is_file():
        return ""
    try:
        text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    try:
        import yaml
        cfg = yaml.safe_load(text) or {}
        mem = cfg.get("memory")
        if isinstance(mem, dict) and mem.get("provider"):
            return str(mem["provider"]).strip()
    except Exception:  # noqa: BLE001 - fall through to the line scan
        pass
    try:
        in_memory = False
        mem_indent = None
        for raw in text.splitlines():
            if not raw.strip() or raw.strip().startswith("#"):
                continue
            indent = len(raw) - len(raw.lstrip())
            stripped = raw.strip()
            if stripped == "memory:" or stripped.startswith("memory:"):
                in_memory = True
                mem_indent = indent
                continue
            if in_memory:
                if stripped and indent <= (mem_indent or 0):
                    in_memory = False
                    continue
                if stripped.startswith("provider:") and indent > (mem_indent or 0):
                    val = stripped.split(":", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val
    except Exception:  # noqa: BLE001
        pass
    return ""


def _active_profile_info() -> dict:
    """Resolve the active profile's memory provider + name.

    'get_hermes_home()' reflects the profile the host scoped this request to,
    so this is per-profile without any extra plumbing. Never raises: an
    unreadable config degrades to an empty provider (Brain tab simply hidden).
    """
    from hermes_constants import get_hermes_home

    home = get_hermes_home()
    provider = _provider_from_config(home)

    profile = ""
    try:
        parts = Path(home).parts
        if "profiles" in parts:
            idx = parts.index("profiles")
            if idx + 1 < len(parts):
                profile = parts[idx + 1]
    except Exception:  # noqa: BLE001
        profile = ""

    return {
        "provider": provider,
        "is_brain": provider == _BRAIN_PROVIDER,
        "profile": profile or "default",
    }


def _require_brain() -> dict:
    """Gate a brain route: 409 unless the active profile uses duckbot-brain."""
    info = _active_profile_info()
    if not info["is_brain"]:
        raise HTTPException(status_code=409, detail={
            "error": "brain_not_configured",
            "message": "This profile does not use the duckbot-brain memory provider.",
            "provider": info["provider"],
        })
    return info


async def _brain_call(label: str, fn):
    """Run a blocking brain_bridge call off the event loop and map failures."""
    bridge = _bridge()
    try:
        return await asyncio.to_thread(fn)
    except bridge.BrainUnavailable as exc:
        _log.warning("memory-sidebar brain %s unavailable: %s", label, exc)
        raise HTTPException(status_code=503,
                            detail=f"Brain {label} unavailable: {exc}")
    except Exception:
        _log.exception("memory-sidebar brain %s failed", label)
        raise HTTPException(status_code=502, detail=f"Brain {label} failed")


def _timed_stats():
    """bridge.stats() with the round-trip measured here as a fallback
    (the bridge client also stamps bridge_ms; this covers stubs/older
    workers that do not)."""
    bridge = _bridge()
    start = time.perf_counter()
    result = bridge.stats()
    if isinstance(result, dict) and "bridge_ms" not in result:
        result = dict(result)
        result["bridge_ms"] = int((time.perf_counter() - start) * 1000)
    return result


async def _cached_brain_call(label: str, cache_name: str, fn, fresh: bool):
    """Serve stats/ping from the 30 s TTL cache unless fresh=1."""
    if not fresh:
        hit = _cache_get(cache_name)
        if hit is not None:
            return hit
    result = await _brain_call(label, fn)
    _cache_put(cache_name, result)
    return result


async def _with_db(label: str, fn, *, empty):
    """Run fn(db) against a read-only store handle without blocking the loop."""
    def _run():
        from hermes_constants import get_hermes_home
        from persistence_assembly import open_persistence_reader

        db_path = get_hermes_home() / "state.db"
        if not db_path.exists():
            return empty
        try:
            # record_init_error=False: browse failures report to this caller
            # only and never touch the process's session-store init state.
            with open_persistence_reader(db_path, record_init_error=False) as db:
                return fn(db)
        except HTTPException:
            raise
        except Exception:
            _log.exception("memory-sidebar %s failed", label)
            raise HTTPException(status_code=500, detail=f"Duck-Memory {label} failed")

    return await asyncio.to_thread(_run)


# ---------------------------------------------------------------------------
# Profile + overview
# ---------------------------------------------------------------------------

@router.get("/profile")
async def get_profile():
    """The active profile's memory provider — drives the Brain-tab gate and the
    'active provider' stat. Cheap and always safe to call."""
    return _active_profile_info()


@router.get("/overview")
async def get_overview():
    core = _core()
    info = _active_profile_info()
    data = await _with_db(
        "overview",
        core.build_overview,
        empty={"memory_entries": 0, "memory_chars": 0, "session_count": 0,
               "active_provider": None, "recent_sessions": [], "generated_at": ""},
    )
    if isinstance(data, dict):
        # The real provider from the profile config (was hardcoded None);
        # an unset provider means the built-in file memory layer.
        data["active_provider"] = info["provider"] or "built-in"
        data["profile"] = info["profile"]
        data["is_brain"] = info["is_brain"]
        data["brain"] = None
        if info["is_brain"]:
            # Degrade to brain: null on any brain failure — never fail overview.
            try:
                stats = await _cached_brain_call("stats", "stats", _timed_stats, fresh=False)
                ping = None
                if isinstance(stats, dict) and stats.get("bridge") is None:
                    try:
                        ping = await _cached_brain_call(
                            "ping", "ping", lambda: _bridge().ping(), fresh=False)
                    except Exception:  # noqa: BLE001
                        ping = None
                data["brain"] = _brain_block_from_stats(stats, ping)
            except Exception:  # noqa: BLE001
                data["brain"] = None
    return data


@router.get("/memory")
async def get_memory(store: str = "all", q: str = "", limit: int = 200):
    core = _core()
    limit = _clamp(limit, 1, 1000)
    try:
        # File reads stay off the event loop.
        return await asyncio.to_thread(core.search_memory, q=q, store=store, limit=limit)
    except Exception:
        _log.exception("memory-sidebar memory failed")
        raise HTTPException(status_code=500, detail="Duck-Memory memory failed")


@router.get("/sessions")
async def get_sessions(q: str = "", limit: int = 30):
    core = _core()
    limit = _clamp(limit, 1, 100)
    return await _with_db(
        "sessions",
        lambda db: core.search_sessions(db, q=q, limit=limit),
        empty={"sessions": [], "query": q or "", "limit": limit},
    )


# ---------------------------------------------------------------------------
# DuckBot brain (gated on memory.provider == duckbot-brain)
# ---------------------------------------------------------------------------

@router.get("/brain/ping")
async def brain_ping(fresh: int = 0):
    _require_brain()
    return await _cached_brain_call(
        "ping", "ping", lambda: _bridge().ping(), fresh=bool(fresh))


@router.get("/brain/stats")
async def brain_stats(fresh: int = 0):
    _require_brain()
    return await _cached_brain_call(
        "stats", "stats", _timed_stats, fresh=bool(fresh))


@router.get("/brain/recall")
async def brain_recall(q: str = "", k: int = 8, tier: str = ""):
    _require_brain()
    q = (q or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="q is required")
    if len(q) > 4000:
        raise HTTPException(status_code=400, detail="q too long (max 4000 chars)")
    k = _clamp(k, 1, 50)
    tier = (tier or "").strip() or None
    if tier and tier not in _VALID_TIERS:
        raise HTTPException(status_code=400, detail=f"invalid tier: {tier}")
    return await _brain_call("recall", lambda: _bridge().recall(q, k=k, tier=tier))


@router.get("/brain/verbatim")
async def brain_verbatim(needle: str = "", k: int = 8):
    _require_brain()
    needle = (needle or "").strip()
    if not needle:
        raise HTTPException(status_code=400, detail="needle is required")
    if len(needle) > 4000:
        raise HTTPException(status_code=400, detail="needle too long (max 4000 chars)")
    k = _clamp(k, 1, 50)
    return await _brain_call("verbatim", lambda: _bridge().search_verbatim(needle, k=k))


@router.get("/brain/wake_up")
async def brain_wake_up(k: int = 8):
    _require_brain()
    k = _clamp(k, 1, 30)
    return await _brain_call("wake_up", lambda: _bridge().wake_up(k=k))


@router.get("/brain/fsrs")
async def brain_fsrs(k: int = 10, tier: str = ""):
    _require_brain()
    k = _clamp(k, 1, 50)
    tier = (tier or "").strip() or None
    if tier and tier not in _VALID_TIERS:
        raise HTTPException(status_code=400, detail=f"invalid tier: {tier}")
    return await _brain_call("fsrs", lambda: _bridge().fsrs_review(k=k, tier=tier))


@router.get("/brain/decay")
async def brain_decay(k: int = 50, tier: str = ""):
    _require_brain()
    k = _clamp(k, 1, 200)
    tier = (tier or "").strip() or None
    if tier and tier not in _VALID_TIERS:
        raise HTTPException(status_code=400, detail=f"invalid tier: {tier}")
    return await _brain_call("decay", lambda: _bridge().decay_status(k=k, tier=tier))


@router.post("/brain/remember")
async def brain_remember(request: Request):
    _require_brain()
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    text = str(payload.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")
    if len(text) > 20000:
        raise HTTPException(status_code=400, detail="text too long (max 20000 chars)")
    source = str(payload.get("source") or "hermes-sidebar").strip() or "hermes-sidebar"
    if len(source) > 500:
        raise HTTPException(status_code=400, detail="source too long (max 500 chars)")
    force_tier = str(payload.get("tier") or "").strip() or None
    if force_tier and force_tier not in _VALID_TIERS:
        raise HTTPException(status_code=400, detail=f"invalid tier: {force_tier}")
    result = await _brain_call(
        "remember", lambda: _bridge().remember(text, source=source, force_tier=force_tier))
    _cache_clear()  # a write invalidates the cached stats snapshot
    return result


# ---------------------------------------------------------------------------
# Sidebar settings + configuration (per profile, never touches the brain)
# ---------------------------------------------------------------------------

def _profile_home() -> Path:
    """The active profile's home directory (host-scoped per request)."""
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def _plugin_version() -> str:
    """Version from the sibling plugin.yaml (blank when unreadable)."""
    try:
        text = Path(__file__).resolve().parent.parent.joinpath("plugin.yaml").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r"^\s*version:\s*[\"']?([^\"'\n#]+)", text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _configuration_block() -> dict:
    """Read-only snapshot of how the brain bridge is wired up.

    Never raises: an unreachable repo/pyenv degrades to nulls so the Settings
    tab can still render (and tell the user what is missing).
    """
    out = {
        "plugin_version": _plugin_version(),
        "repo_path": None,
        "python_path": None,
        "repo_ok": False,
        "daemon_ssh": None,
        "env": {},
    }
    for key in ("DUCKBOT_RAG_MEMORY_ROOT", "DUCKBOT_REPO_PATH", "DUCKBOT_PYTHON_PATH",
                "DUCKBOT_EVENTS_DB", "DUCKBOT_PLUGIN_CFG"):
        val = os.environ.get(key, "").strip()
        if val:
            out["env"][key] = val
    bridge = _bridge()
    try:
        root = bridge._discover_root()
    except Exception:  # noqa: BLE001 - missing repo is a normal, reportable state
        return out
    out["repo_path"] = root
    out["repo_ok"] = True
    try:
        out["python_path"] = bridge._venv_python(root)
    except Exception:  # noqa: BLE001
        out["python_path"] = None
    try:
        out["daemon_ssh"] = bridge._bridge_host() or None
    except Exception:  # noqa: BLE001
        out["daemon_ssh"] = None
    return out


def _settings_payload() -> dict:
    """Everything the Settings tab renders: values, defaults, wiring."""
    settings_mod = _sidebar_settings()
    home = _profile_home()
    info = _active_profile_info()
    return {
        "settings": settings_mod.load(home),
        "defaults": dict(settings_mod.DEFAULTS),
        "tiers": list(settings_mod.TIERS),
        "stores": list(settings_mod.STORES),
        "path": str(settings_mod.settings_path(home)),
        "profile": info["profile"],
        "provider": info["provider"] or "built-in",
        "is_brain": info["is_brain"],
        "configuration": _configuration_block(),
    }


@router.get("/settings")
async def get_settings():
    """Current sidebar settings plus the read-only brain wiring snapshot."""
    return await asyncio.to_thread(_settings_payload)


@router.post("/settings")
async def post_settings(request: Request):
    """Merge a validated patch into this profile's sidebar settings file."""
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    patch = payload.get("settings") if isinstance(payload.get("settings"), dict) else payload
    settings_mod = _sidebar_settings()
    home = _profile_home()
    try:
        saved = await asyncio.to_thread(settings_mod.save, home, patch)
    except OSError:
        _log.exception("memory-sidebar settings save failed")
        raise HTTPException(status_code=500, detail="Could not save Duck-Memory settings")
    data = _settings_payload()
    data["settings"] = saved
    data["saved"] = True
    return data