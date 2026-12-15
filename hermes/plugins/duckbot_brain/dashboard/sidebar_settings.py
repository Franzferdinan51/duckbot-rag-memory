"""Per-profile settings for the Duck-Memory sidebar tab.

Small JSON preferences for the sidebar UI itself (search depth, default
remember tier, default store filter, session page size, auto-refresh).
Deliberately kept OUT of ``~/.hermes/config.yaml``: the gateway owns that
file, and a round-trip YAML rewrite would drop the user's comments and
ordering. This module never touches the brain's stores — it only reads and
writes one small JSON file inside the active profile's home directory.

Every read and every write is normalised against :data:`DEFAULTS`, so a
corrupt or hand-edited file degrades to defaults instead of breaking the tab.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

FILENAME = "duckbot-memory-sidebar.json"

#: Valid setting keys and their default values. Keep this the single source
#: of truth for the schema; the API validates against it and the UI renders it.
DEFAULTS: dict = {
    "brain_search_k": 8,          # hits per brain search / wake-up digest (1..50)
    "remember_tier": "episodic",  # tier preselected in the Remember form
    "memory_store": "all",        # which built-in store the memory tab opens: all|memory|user
    "session_limit": 50,          # how many sessions the sessions tab lists (1..100)
    "auto_refresh": True,         # refetch brain stats when the tab regains focus
}

TIERS = ("working", "episodic", "semantic", "procedural")
STORES = ("all", "memory", "user")

_RANGES = {
    "brain_search_k": (1, 50),
    "session_limit": (1, 100),
}


def _coerce(key: str, value):
    """Return a valid value for ``key`` or ``DEFAULTS[key]`` when unusable."""
    default = DEFAULTS[key]
    if key in _RANGES:
        low, high = _RANGES[key]
        try:
            ivalue = int(value)
        except (TypeError, ValueError):
            return default
        # bool is an int subclass; never accept True/False as a number
        if isinstance(value, bool):
            return default
        return max(low, min(ivalue, high))
    if key == "remember_tier":
        return value if value in TIERS else default
    if key == "memory_store":
        return value if value in STORES else default
    if key == "auto_refresh":
        return bool(value)
    return default


def normalize(raw) -> dict:
    """Coerce an arbitrary mapping to a complete, valid settings dict."""
    out = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for key in DEFAULTS:
        if key in raw:
            out[key] = _coerce(key, raw[key])
    return out


def settings_path(home) -> Path:
    """The JSON file for the profile whose home directory is ``home``."""
    return Path(home) / FILENAME


def load(home) -> dict:
    """Read settings for ``home``, falling back to defaults on any error."""
    path = settings_path(home)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULTS)
    return normalize(raw)


def save(home, patch) -> dict:
    """Merge ``patch`` into the current settings and write them atomically.

    Only known keys are accepted; unknown keys are ignored rather than
    rejected so an older sidebar build never hard-fails against a newer file.
    Returns the full normalised settings dict now on disk.
    """
    current = load(home)
    if isinstance(patch, dict):
        for key in DEFAULTS:
            if key in patch:
                current[key] = _coerce(key, patch[key])
    current = normalize(current)
    path = settings_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sidebar-settings-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(current, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return current
