#!/usr/bin/env bash
# scripts/hermes-bootstrap.sh — one-command Hermes Agent → brain setup.
#
# Mirrors openclaw-bootstrap.sh but for Hermes Agent. Ingest every
# markdown file in Hermes's workspace (~/.hermes/memories/ by default)
# into the brain, then register the brain as an MCP server. The
# pre-flight + post-flight hooks (hermes-preflight.sh, hermes-postflight.sh)
# wire brain_wake_up to Hermes session start so the agent loads the
# full corpus on every session.
#
# Usage:
#   ./scripts/hermes-bootstrap.sh                     # default workspace
#   HERMES_HOME=/custom/hermes ./scripts/hermes-bootstrap.sh  # env override

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

# Defang inherited PYTHONPATH (a host agent may inject a foreign
# site-packages for a different python version; the venv is self-contained).
unset PYTHONPATH

# Activate the venv (cross-platform).
if [ -f "$REPO_ROOT/.venv/bin/python" ]; then
    PY="$REPO_ROOT/.venv/bin/python"
elif [ -f "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
    PY="$REPO_ROOT/.venv/Scripts/python.exe"
else
    echo "❌ No venv found at $REPO_ROOT/.venv/{bin,Scripts}/python" >&2
    echo "   Run scripts/install.sh first." >&2
    exit 1
fi

# Locate the Hermes workspace.
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes/memories}"
if [ ! -d "$HERMES_HOME" ]; then
    echo "❌ Hermes workspace not found at: $HERMES_HOME" >&2
    echo "   Set \$HERMES_HOME or pass a path." >&2
    exit 1
fi

# Count files for the status line.
COUNT=$(find "$HERMES_HOME" -name "*.md" -o -name "*.markdown" 2>/dev/null | wc -l | tr -d ' ')
echo "🧠 DuckBot brain bootstrap (Hermes Agent)"
echo "   Workspace: $HERMES_HOME"
echo "   Markdown files: $COUNT"
echo

# 1. Doctor
echo "→ Step 1/5: Verifying setup..."
"$PY" -m src.cli doctor >/dev/null

# 2. Ingest every .md / .markdown file
echo "→ Step 2/5: Ingesting markdown into brain (working tier)..."
"$PY" -m src.cli ingest "$HERMES_HOME" || {
    echo "❌ Ingest failed" >&2
    exit 1
}

# 3. Inflate so Hermes has consolidated context files
echo "→ Step 3/5: Inflating consolidated context (MEMORY.md, USER.md, SOUL.md)..."
"$PY" -m src.cli sync --target hermes || {
    echo "⚠ brain_sync failed (non-fatal)" >&2
}

# 4. Done
echo
echo "✓ Bootstrap complete."
echo

# Auto-install the Hermes plugin symlink so Hermes's plugin loader finds
# us on next session start. Idempotent: re-running is a no-op.
# Canonical location (2026-10-16): Hermes's memory-provider resolver
# (plugins.memory.find_provider_dir) only looks for a TOP-LEVEL
# ~/.hermes/plugins/<provider-name>/ dir with the DASH name. The old
# nested plugins/memory/duckbot_brain/ path was found by the general
# plugin scanner but NOT the resolver -> 'not installed' banner.
HERMES_PLUGINS_DIR="${HERMES_HOME%/memories}/plugins/duckbot-brain"
# hermes/plugins/duckbot_brain/ is canonical (tests/test_reconciliation_v017.py
# byte-compares it with the src/plugins/memory mirror); it is the ONLY copy
# that carries schemas.py, tools.py and the Duck-Memory sidebar
# (dashboard/ + desktop/). Install the whole tree from it, and fall back to
# the src mirror only if the canonical tree is missing.
PLUGIN_SRC_DIR="$REPO_ROOT/hermes/plugins/duckbot_brain"
PLUGIN_MIRROR_DIR="$REPO_ROOT/src/plugins/memory/duckbot_brain"
if [ -d "$PLUGIN_SRC_DIR" ]; then
    mkdir -p "$HERMES_PLUGINS_DIR"
    # Copy (not symlink) the package so the plugin loader's import
    # machinery picks it up — Hermes imports plugin packages, it doesn't
    # follow symlinks in all configurations. The dashboard/ and desktop/
    # subtrees are loaded by path, so they must come along too.
    if cp -R "$PLUGIN_SRC_DIR"/. "$HERMES_PLUGINS_DIR"/ 2>/dev/null; then
        find "$HERMES_PLUGINS_DIR" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null
        echo "✓ Plugin installed: $HERMES_PLUGINS_DIR/ (whole tree: provider + schemas + tools + dashboard sidebar)"
    else
        echo "⚠ Plugin copy failed — check permissions on $HERMES_PLUGINS_DIR" >&2
    fi
elif [ -f "$PLUGIN_MIRROR_DIR/__init__.py" ]; then
    mkdir -p "$HERMES_PLUGINS_DIR"
    cp "$PLUGIN_MIRROR_DIR/__init__.py" "$HERMES_PLUGINS_DIR/__init__.py" 2>/dev/null && \
        cp "$PLUGIN_MIRROR_DIR/plugin.yaml" "$HERMES_PLUGINS_DIR/plugin.yaml" 2>/dev/null && \
        echo "✓ Plugin installed: $HERMES_PLUGINS_DIR/ (provider only — canonical hermes/plugins/ tree not found)"
fi

# Activate the plugin in ~/.hermes/config.yaml. Without this, Hermes
# never instantiates the provider — the plugin files are on disk but
# the agent never sees them. Idempotent: re-running on a config that
# already has memory.provider: duckbot-brain is a no-op.
HERMES_ROOT_DIR="${HERMES_HOME%/memories}"
HERMES_CONFIG="$HERMES_ROOT_DIR/config.yaml"
if [ -f "$HERMES_CONFIG" ]; then
    if grep -qE '^[[:space:]]*provider:[[:space:]]*duckbot-brain' "$HERMES_CONFIG" 2>/dev/null; then
        echo "✓ memory.provider: duckbot-brain already set in $HERMES_CONFIG"
    else
        # Back up before mutating.
        BACKUP="$HERMES_CONFIG.bak.$(date +%Y%m%d-%H%M%S)"
        cp "$HERMES_CONFIG" "$BACKUP"
        echo "  Backed up: $BACKUP"
        if grep -qE '^[[:space:]]*memory:[[:space:]]*$' "$HERMES_CONFIG" 2>/dev/null; then
            # `memory:` block exists but no provider set. Insert
            # `provider: duckbot-brain` as the first child of that block,
            # preserving comments and other keys. Pure awk — no Python
            # import gymnastics.
            TMP="$(mktemp)"
            awk '
                BEGIN { in_mem = 0; inserted = 0 }
                {
                    if (!inserted && match($0, /^[[:space:]]*memory:[[:space:]]*$/)) {
                        print
                        in_mem = 1
                        next
                    }
                    if (in_mem && !inserted) {
                        # Skip comments / blank lines under memory: —
                        # they belong before our provider line.
                        if ($0 ~ /^[[:space:]]*#/ || $0 ~ /^[[:space:]]*$/) {
                            print
                            next
                        }
                        # First real child — insert provider at same indent.
                        match($0, /^[[:space:]]+/)
                        indent = substr($0, RSTART, RLENGTH)
                        print indent "provider: duckbot-brain"
                        inserted = 1
                        in_mem = 0
                    }
                    print
                }
                END {
                    if (!inserted) {
                        print ""
                        print "memory:"
                        print "  provider: duckbot-brain"
                    }
                }
            ' "$HERMES_CONFIG" > "$TMP" && mv "$TMP" "$HERMES_CONFIG"
        else
            # No `memory:` block — append one at the end.
            printf '\nmemory:\n  provider: duckbot-brain\n' >> "$HERMES_CONFIG"
        fi
        echo "✓ Activated plugin in $HERMES_CONFIG (memory.provider: duckbot-brain)"
    fi
else
    echo "  ⚠ No config.yaml at $HERMES_CONFIG — create one and add:"
    echo "      memory:"
    echo "        provider: duckbot-brain"
    echo "    (Hermes will pick up the plugin on next start.)"
fi

echo
echo "Next: register the brain as an MCP server with Hermes:"
echo
echo "    hermes mcp add duckbot-memory \\"
echo "      --command \"$REPO_ROOT/scripts/duckbot-memory-mcp.sh\""
echo
echo "Session hooks are already wired by the plugin (no extra setup):"
echo "  - on_session_start fires brain_wake_up → agent gets full context"
echo "  - on_session_end persists durable user rules as procedural chunks"
echo
echo "The hermes-preflight.sh + hermes-postflight.sh scripts are NOT"
echo "auto-invoked by Hermes. They're for cron / manual use:"
echo
echo "    # nightly reflect pass"
echo "    $REPO_ROOT/scripts/hermes-postflight.sh --days 7"
echo
echo "    # one-shot wake_up anchored on a topic"
echo "    $REPO_ROOT/scripts/hermes-preflight.sh --query OpenClaw"

# Verify the plugin files are present.
echo
echo "→ Verifying plugin files..."
if [ -f "$REPO_ROOT/hermes/plugins/duckbot_brain/__init__.py" ] && [ -f "$REPO_ROOT/hermes/plugins/duckbot_brain/plugin.yaml" ]; then
    echo "✓ Plugin files present at hermes/plugins/duckbot_brain/"
else
    echo "  ⚠ Plugin files missing" >&2
fi
# 4. Install the pre-commit secret-scan hook (defense in depth: catches
#    accidental .env / API key commits).
echo
echo "→ Step 4/5: Installing pre-commit secret-scan hook..."
HOOK_SRC="$REPO_ROOT/scripts/secret-scan.sh"
HOOK_DST="$REPO_ROOT/.git/hooks/pre-commit"
if [ -f "$HOOK_SRC" ] && [ -d "$REPO_ROOT/.git" ]; then
    cp "$HOOK_SRC" "$HOOK_DST"
    chmod +x "$HOOK_DST"
    echo "    Installed: $HOOK_DST"
else
    echo "    ⚠ secret-scan.sh not found or no .git; skipping hook install"
fi

# 5. End-to-end demo
echo
echo "→ Step 5/5: Running the end-to-end demo..."
echo
"$REPO_ROOT/scripts/demo.sh" || {
    echo "⚠ demo run failed (non-fatal — try it manually: scripts/demo.sh)" >&2
}