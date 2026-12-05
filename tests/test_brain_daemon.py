"""Daemon tests (v0.20.0, ISSUES #14): the brain daemon must proxy
MCP sessions to its single child without id collisions, and translate
brain_worker ops to tools/call results in the worker's shapes.

These tests use a stub MCP child (DUCKBOT_DAEMON_MCP_CMD) so they run
anywhere — no chroma store, no embedder.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="brain daemon is POSIX-only (AF_UNIX sockets, systemd); "
    "Windows clients reach it over the SSH pump route (ISSUES #13)",
)

STUB = r'''
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05",
            "serverInfo": {"name": "stub", "version": "0"},
            "capabilities": {"tools": {}}}}
    elif method == "tools/call":
        name = msg["params"]["name"]
        if name == "brain_recall":
            payload = {"results": [{"chunk_id": "stub-1", "text": "hi",
                                    "tier": "episodic", "importance": 0.5,
                                    "score": 1.0, "source_path": "stub",
                                    "metadata": {}}]}
        elif name == "brain_remember":
            payload = {"chunk_id": "stub-2", "stored": True,
                       "tier": "episodic"}
        elif name == "brain_stats":
            payload = {"vector_chunks": 4242}
        elif name == "brain_wake_up":
            payload = {"chunks": [], "query": None}
        else:
            payload = {"echo": name}
        resp = {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": json.dumps(payload)}]}}
    elif mid is not None:
        resp = {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": "unknown"}}
    else:
        continue
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
'''


def _wait_for(path: Path, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return
        time.sleep(0.2)
    raise AssertionError(f"socket {path} never appeared")


def _recv_line(sock: socket.socket, timeout: float = 30.0) -> dict:
    sock.settimeout(timeout)
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise AssertionError("connection closed waiting for a line")
        buf += chunk
    return json.loads(buf.split(b"\n", 1)[0])


@pytest.fixture()
def daemon(tmp_path):
    stub = tmp_path / "stub_mcp.py"
    stub.write_text(STUB)
    # AF_UNIX paths are capped (~104 chars on macOS, 108 on Linux)
    # and pytest's tmp_path on macOS blows past the cap, so the
    # daemon cannot bind inside it — the macOS CI legs failed
    # exactly this way (ISSUES #13). Use a short private dir.
    sock_dir = Path(tempfile.mkdtemp(prefix="dbd-"))
    env = dict(os.environ)
    env["DUCKBOT_DAEMON_SOCK_DIR"] = str(sock_dir)
    env["DUCKBOT_DAEMON_MCP_CMD"] = f"{sys.executable} {stub}"
    env.pop("DUCKBOT_BRAIN_DATA_DIR", None)
    log = sock_dir / "daemon.log"
    with open(log, "wb") as logf:
        proc = subprocess.Popen(
            [sys.executable, "-m", "src.brain_daemon"],
            cwd=str(REPO), env=env,
            stdout=logf, stderr=logf,
        )
        try:
            _wait_for(sock_dir / "brain.sock")
            _wait_for(sock_dir / "brain-worker.sock")
            yield sock_dir
        except AssertionError:
            tail = log.read_text(errors="replace")[-2000:] if log.exists() else ""
            raise AssertionError(f"daemon did not come up; log tail:\n{tail}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
            shutil.rmtree(sock_dir, ignore_errors=True)


def _mcp_connect(tmp_path) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(str(tmp_path / "brain.sock"))
    return s


def _rpc(sock: socket.socket, mid, method: str, params: dict) -> dict:
    sock.sendall((json.dumps(
        {"jsonrpc": "2.0", "id": mid, "method": method,
         "params": params}) + "\n").encode())
    return _recv_line(sock)


def test_mcp_proxy_roundtrip(daemon):
    s = _mcp_connect(daemon)
    try:
        r = _rpc(s, 1, "initialize", {"clientInfo": {"name": "t"}})
        assert r["id"] == 1
        assert r["result"]["serverInfo"]["name"] == "stub"
        r = _rpc(s, 2, "tools/call",
                 {"name": "brain_stats", "arguments": {}})
        payload = json.loads(r["result"]["content"][0]["text"])
        assert payload["vector_chunks"] == 4242
    finally:
        s.close()


def test_mcp_proxy_concurrent_same_ids(daemon):
    """Two sessions using the same client id must not cross responses."""
    a = _mcp_connect(daemon)
    b = _mcp_connect(daemon)
    try:
        _rpc(a, 1, "initialize", {})
        _rpc(b, 1, "initialize", {})
        a.sendall((json.dumps({"jsonrpc": "2.0", "id": 7,
                                "method": "tools/call",
                                "params": {"name": "brain_stats",
                                           "arguments": {}}}) + "\n").encode())
        b.sendall((json.dumps({"jsonrpc": "2.0", "id": 7,
                                "method": "tools/call",
                                "params": {"name": "brain_recall",
                                           "arguments": {"query": "x"}}}
                               ) + "\n").encode())
        ra = _recv_line(a)
        rb = _recv_line(b)
        assert ra["id"] == 7 and rb["id"] == 7
        pa = json.loads(ra["result"]["content"][0]["text"])
        pb = json.loads(rb["result"]["content"][0]["text"])
        assert pa["vector_chunks"] == 4242
        assert pb["results"][0]["chunk_id"] == "stub-1"
    finally:
        a.close()
        b.close()


def _worker_rpc(sock: socket.socket, req: dict) -> dict:
    sock.sendall((json.dumps(req) + "\n").encode())
    return _recv_line(sock)


def test_worker_translation(daemon):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(str(daemon / "brain-worker.sock"))
    try:
        r = _worker_rpc(s, {"id": 1, "op": "ping"})
        assert r["ok"] and r["result"]["pong"] is True
        r = _worker_rpc(s, {"id": 2, "op": "recall",
                            "args": {"query": "anything", "k": 3}})
        assert r["ok"]
        assert isinstance(r["result"], list)
        assert r["result"][0]["chunk_id"] == "stub-1"
        r = _worker_rpc(s, {"id": 3, "op": "remember",
                            "args": {"text": "hello world"}})
        assert r["ok"] and r["result"]["chunk_id"] == "stub-2"
        assert r["result"]["stored"] is True
        r = _worker_rpc(s, {"id": 4, "op": "stats"})
        assert r["ok"] and r["result"]["vector_chunks"] == 4242
        r = _worker_rpc(s, {"id": 5, "op": "bogus"})
        assert not r["ok"] and "unknown op" in r["error"]
    finally:
        s.close()
