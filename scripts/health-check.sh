#!/bin/bash
# DuckBot RAG Memory Health Check Script
#
# v0.19.2: rewritten. The old version drove a pre-0.1 MCP client API
# against a module that no longer exists (duckbot_rag_memory.server)
# and hardcoded a personal home path. The checks that actually catch
# the failures this project has had are:
#   1. embeddings_queue depth (the 2026-12-02 / 2026-12-05 wedges)
#   2. brain_stats + brain_block_list over the real MCP stdio path

echo "=== DuckBot RAG Memory Health Check ==="
echo "Date: $(date)"
echo ""

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

if [ -x ".venv/bin/python" ]; then
    PYTHON=".venv/bin/python"
elif [ -x ".venv/Scripts/python.exe" ]; then
    PYTHON=".venv/Scripts/python.exe"
else
    PYTHON="python3"
fi

fail=0

echo "1. Checking embeddings_queue depth..."
"$PYTHON" scripts/queue-check.py || fail=1
echo ""

echo "2. Probing MCP server (brain_stats + brain_block_list)..."
"$PYTHON" probe-mcp-stats.py || fail=1

echo ""
if [ "$fail" -eq 0 ]; then
    echo "=== Health Check: OK ==="
else
    echo "=== Health Check: FAILED (see above) ==="
fi
exit $fail
