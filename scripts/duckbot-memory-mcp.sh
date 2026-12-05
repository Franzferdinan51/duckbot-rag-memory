#!/usr/bin/env bash
# Hermes MCP launcher for duckbot-brain.
# Loads the brain's .env and starts the stdio MCP server.
# Cross-platform: works on macOS/Linux (.venv/bin/python) and
# Windows git-bash/PowerShell (.venv/Scripts/python.exe).
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Load .env if present (LMSTUDIO_KEY, OPENAI_API_KEY, MINIMAX_API_KEY, etc.)
if [ -f "$REPO_ROOT/.env" ]; then
    # shellcheck disable=SC1019
    set -a
    . "$REPO_ROOT/.env"
    set +a
fi

# Pin the embedding provider explicitly: the store is 768-dim (nomic via
# LM Studio). .env values and auto-detect have bitten us (384-dim local
# provider breaks the collection); the sync wrapper does the same.
export DUCKBOT_EMBEDDING=lmstudio

# Defang inherited PYTHONPATH (e.g. a host agent injecting its own
# site-packages for a *different* python version). The venv is fully
# self-contained; a foreign PYTHONPATH shadows venv packages and breaks
# compiled imports (numpy/pydantic_core ABI mismatch).
unset PYTHONPATH

# Ensure PYTHONUNBUFFERED so stdio flushes promptly (Hermes reads line-by-line).
export PYTHONUNBUFFERED=1

# Detect venv python path — Windows venv uses Scripts/, POSIX uses bin/.
if [ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
    PYTHON_BIN="$REPO_ROOT/.venv/Scripts/python.exe"
elif [ -x "$REPO_ROOT/.venv/Scripts/python" ]; then
    PYTHON_BIN="$REPO_ROOT/.venv/Scripts/python"
elif [ -x "$REPO_ROOT/.venv/bin/python" ]; then
    PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
else
    echo "❌ No venv python found at $REPO_ROOT/.venv/{bin,Scripts}/python" >&2
    exit 1
fi

# v0.19.2: reap orphaned sibling servers before starting. Hermes spawns
# one server per connection over ssh; when a transport dies ungracefully
# the far-side python can linger parented to init, holding the chroma
# store (and its sqlite write lock) forever — on 2026-12-05 eight such
# orphans from Dec 04 were still sitting on Robin. A server whose parent
# is still alive (a live ssh / plugin) is left untouched; only PPID==1
# orphans are reaped. Best-effort: reaping never blocks the launch.
if command -v pgrep >/dev/null 2>&1; then
    for pid in $(pgrep -f "src\.mcp_server" 2>/dev/null); do
        [ "$pid" = "$$" ] && continue
        ppid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
        if [ "$ppid" = "1" ]; then
            echo "duckbot-memory-mcp: reaping orphaned mcp_server pid=$pid" >&2
            kill "$pid" 2>/dev/null || true
        fi
    done
fi

# v0.15.1: append stderr (logs + Python tracebacks) to data/mcp.log so
# operators can debug segfaults and other failures after the fact. stdout
# stays on the JSON-RPC channel (Hermes reads it line-by-line) — DO NOT
# redirect stdout or the MCP protocol breaks.
mkdir -p "$REPO_ROOT/data"
# v0.20.0: prefer the resident brain daemon — the single owner of
# the chroma store (ISSUES #14). When its socket is up, this launcher
# is just a stdio<->socket pump; no new server process (and no new
# store handle) is created per connection. If the daemon is down,
# try to start it via the user unit; only if that fails do we fall
# back to the legacy direct server, loudly, because multi-writer is
# the bug class the daemon exists to remove.
if [ -S "$REPO_ROOT/data/brain.sock" ]; then
    exec "$PYTHON_BIN" -m src.brain_daemon --pump mcp 2>>"$REPO_ROOT/data/mcp.log"
fi
# Hosts that keep no local store (DUCKBOT_BRAIN_DAEMON_SSH set, e.g.
# the Mac checkout's .env) bridge to the daemon host instead of ever
# falling back to a local direct server.
if [ -n "${DUCKBOT_BRAIN_DAEMON_SSH:-}" ]; then
    exec ssh -o BatchMode=yes -o ServerAliveInterval=30 \
        "$DUCKBOT_BRAIN_DAEMON_SSH" \
        "cd ${DUCKBOT_BRAIN_REMOTE_DIR:-~/duckbot-rag-memory} && exec .venv/bin/python -m src.brain_daemon --pump mcp"
fi
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user start duckbot-brain-daemon.service 2>/dev/null || true
    for _i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
        if [ -S "$REPO_ROOT/data/brain.sock" ]; then
            exec "$PYTHON_BIN" -m src.brain_daemon --pump mcp 2>>"$REPO_ROOT/data/mcp.log"
        fi
        sleep 1
    done
fi
echo "duckbot-memory-mcp: WARNING brain daemon unavailable; falling back to a direct server process (multi-writer risk, ISSUES #14)" >&2
exec "$PYTHON_BIN" -m src.mcp_server "$@" 2>>"$REPO_ROOT/data/mcp.log"