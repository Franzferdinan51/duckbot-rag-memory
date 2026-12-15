"""Tests for the sidebar Settings tab: per-profile JSON settings + /settings API.

The settings file is deliberately separate from ~/.hermes/config.yaml (the
gateway owns that file). These tests pin the validation rules and the API
surface so a hand-edited or corrupt file can never break the sidebar.
"""
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = REPO_ROOT / "hermes" / "plugins" / "duckbot_brain" / "dashboard"


def _load(filename, mod_name):
    spec = importlib.util.spec_from_file_location(mod_name, DASHBOARD / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def settings_mod():
    return _load("sidebar_settings.py", "duckbot_sidebar_settings_test")


@pytest.fixture
def api_mod():
    return _load("plugin_api.py", "duckbot_sidebar_api_test")


class _Req:
    """Minimal Request stand-in: post_settings only awaits .json()."""

    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_defaults_when_no_file(settings_mod, tmp_path):
    data = settings_mod.load(tmp_path)
    assert data == settings_mod.DEFAULTS


def test_corrupt_file_degrades_to_defaults(settings_mod, tmp_path):
    (tmp_path / settings_mod.FILENAME).write_text("{not json", encoding="utf-8")
    assert settings_mod.load(tmp_path) == settings_mod.DEFAULTS


def test_save_roundtrip_and_clamping(settings_mod, tmp_path):
    saved = settings_mod.save(tmp_path, {
        "brain_search_k": 999,      # clamped to 50
        "session_limit": 0,         # clamped to 1
        "remember_tier": "nope",    # invalid -> default
        "memory_store": "user",
        "auto_refresh": False,
        "unknown_key": "ignored",
    })
    assert saved["brain_search_k"] == 50
    assert saved["session_limit"] == 1
    assert saved["remember_tier"] == settings_mod.DEFAULTS["remember_tier"]
    assert saved["memory_store"] == "user"
    assert saved["auto_refresh"] is False
    assert "unknown_key" not in saved
    # Persisted as plain JSON with no temp files left behind.
    on_disk = json.loads((tmp_path / settings_mod.FILENAME).read_text(encoding="utf-8"))
    assert on_disk == saved
    assert [p.name for p in tmp_path.iterdir()] == [settings_mod.FILENAME]


def test_bool_is_not_accepted_as_a_number(settings_mod, tmp_path):
    saved = settings_mod.save(tmp_path, {"brain_search_k": True})
    assert saved["brain_search_k"] == settings_mod.DEFAULTS["brain_search_k"]


def test_save_merges_with_existing(settings_mod, tmp_path):
    settings_mod.save(tmp_path, {"memory_store": "user"})
    saved = settings_mod.save(tmp_path, {"session_limit": 20})
    assert saved["memory_store"] == "user"
    assert saved["session_limit"] == 20


def test_settings_api_get(api_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(api_mod, "_profile_home", lambda: tmp_path)
    monkeypatch.setattr(api_mod, "_active_profile_info",
                        lambda: {"provider": "duckbot-brain", "is_brain": True, "profile": "ops"})
    data = asyncio.run(api_mod.get_settings())
    assert data["profile"] == "ops"
    assert data["is_brain"] is True
    assert data["settings"] == api_mod._sidebar_settings().DEFAULTS
    assert data["defaults"]["brain_search_k"] == 8
    assert "working" in data["tiers"] and "user" in data["stores"]
    assert data["path"].endswith("duckbot-memory-sidebar.json")
    cfg = data["configuration"]
    assert cfg["plugin_version"]  # pinned to plugin.yaml, whatever the version is
    assert set(cfg) >= {"repo_path", "python_path", "repo_ok", "daemon_ssh", "env"}


def test_settings_api_post_returns_saved_values(api_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(api_mod, "_profile_home", lambda: tmp_path)
    monkeypatch.setattr(api_mod, "_active_profile_info",
                        lambda: {"provider": "", "is_brain": False, "profile": "default"})
    out = asyncio.run(api_mod.post_settings(_Req({"settings": {"remember_tier": "semantic"}})))
    assert out["saved"] is True
    assert out["settings"]["remember_tier"] == "semantic"
    # Flat payloads (no "settings" wrapper) are accepted too.
    out2 = asyncio.run(api_mod.post_settings(_Req({"memory_store": "memory"})))
    assert out2["settings"]["memory_store"] == "memory"
    assert out2["settings"]["remember_tier"] == "semantic"


def test_settings_api_post_bad_body_is_safe(api_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(api_mod, "_profile_home", lambda: tmp_path)
    monkeypatch.setattr(api_mod, "_active_profile_info",
                        lambda: {"provider": "", "is_brain": False, "profile": "default"})
    out = asyncio.run(api_mod.post_settings(_Req(["not", "a", "dict"])))
    assert out["saved"] is True
    assert out["settings"] == api_mod._sidebar_settings().DEFAULTS


def test_configuration_block_never_raises_without_a_repo(api_mod, monkeypatch):
    class _BrokenBridge:
        def _discover_root(self):
            raise RuntimeError("no repo")

    monkeypatch.setattr(api_mod, "_bridge", lambda: _BrokenBridge())
    cfg = api_mod._configuration_block()
    assert cfg["repo_ok"] is False
    assert cfg["repo_path"] is None
