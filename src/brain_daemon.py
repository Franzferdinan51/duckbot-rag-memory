"""DuckBot brain daemon — the single owner of the chroma store (v0.20.0).

Why this exists (ISSUES #14): the brain's failure mode through v0.19.x
was never one bug — it was the topology. Every client spawned its own
server process, and every server process opened the same chroma store:

- Hermes gateway -> ssh -> scripts/duckbot-memory-mcp.sh -> src.mcp_server
- Hermes plugin  -> src.brain_worker (bridge mode) on the Mac, which
  opened a *second, divergent copy* of the store on the Mac
- Juno's sessions, Hermes' fresh ssh verification sessions, the hourly
  sync, the nightly ingest — all separate PersistentClients.

Chroma's local (sqlite) queue/segment machinery is single-process by
design. Concurrent openers replay the write queue against stale
segment offsets, flush competing max_seq_id values, and leave writes
visible in one process and invisible in the next — the Dec 5 wedge,
the seq desync, and the cross-session invisibility Hermes caught were
all this one root cause wearing different hats.

The daemon removes the class: ONE resident process tree owns the
store. The daemon spawns exactly one child — the canonical
``src.mcp_server`` — and every client talks to that child through the
daemon:

- MCP clients connect to ``data/brain.sock`` (line-delimited JSON-RPC,
  same wire shape as stdio). The daemon proxies messages to the
  child's stdio, remapping request ids per connection so concurrent
  sessions can't collide. The child code is untouched.
- brain_worker clients connect to ``data/brain-worker.sock`` (the
  worker's line-JSON op protocol). The daemon translates each op to
  the equivalent MCP tools/call against the same child and translates
  the result back to the worker's shapes, so the Hermes plugin keeps
  its exact contract — including synchronous remember — without ever
  opening the store itself.

Clients reach the sockets through ``--pump`` mode: a dumb stdio <->
socket relay. The MCP launcher execs the pump when the daemon is up,
and the Mac-side brain_worker execs an ssh line that runs the pump on
Robin (bridge mode, DUCKBOT_BRAIN_DAEMON_SSH).

Supervision: if the child exits (crash, or the brain_restart tool's
graceful exit), the daemon respawns it. The server does not gate
tools/call on initialize, so live client sessions survive a child
restart and simply keep working.

Run: ``.venv/bin/python -m src.brain_daemon`` (systemd user unit:
deploy/systemd/duckbot-brain-daemon.service). Diagnostics go to
stderr; the systemd journal or data/daemon.log holds them.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src._env import load_repo_dotenv  # noqa: E402

load_repo_dotenv()


def _log(msg: str) -> None:
    print(f"[brain-daemon] {msg}", file=sys.stderr, flush=True)


def _data_dir() -> Path:
    sock_dir = os.environ.get("DUCKBOT_DAEMON_SOCK_DIR", "")
    if sock_dir:
        return Path(sock_dir)
    return _ROOT / "data"


def _sock_paths() -> tuple[Path, Path]:
    d = _data_dir()
    return d / "brain.sock", d / "brain-worker.sock"


# ---------------------------------------------------------------------------
# The child: one canonical MCP server process, sole store owner.
# ---------------------------------------------------------------------------

class _Child:
    """Owns the src.mcp_server subprocess and routes its responses.

    Request ids sent to the child are "<conn>:<seq>" strings; the
    reader thread parses them back out and hands the response to the
    owning connection with its original id restored.
    """

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._write_lock = threading.Lock()
        self._pending: dict[str, tuple[Any, "callable"]] = {}
        self._pending_lock = threading.Lock()
        self._alive = False
        self._supervisor = threading.Thread(
            target=self._supervise, name="child-supervisor", daemon=True)
        self._started = False
        self._internal_seq = 0
        self._internal_seq_lock = threading.Lock()

    # -- lifecycle ----------------------------------------------------

    def start(self) -> None:
        if not self._started:
            self._started = True
            self._supervisor.start()

    def _child_cmd(self) -> list[str]:
        override = os.environ.get("DUCKBOT_DAEMON_MCP_CMD", "")
        if override:
            import shlex
            return shlex.split(override)
        return [sys.executable, "-m", "src.mcp_server"]

    def _spawn(self) -> None:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        log_path = _data_dir() / "daemon.log"
        try:
            err = open(log_path, "ab")
        except Exception:  # noqa: BLE001
            err = subprocess.DEVNULL
        self._proc = subprocess.Popen(
            self._child_cmd(), cwd=str(_ROOT), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=err, text=True, bufsize=1,
        )
        self._alive = True
        _log(f"mcp child spawned pid={self._proc.pid}")
        t = threading.Thread(target=self._reader, name="child-reader",
                             daemon=True)
        t.start()

    def _supervise(self) -> None:
        while True:
            if self._proc is None or self._proc.poll() is not None:
                if self._alive:
                    _log("mcp child exited; respawning")
                self._alive = False
                # Fail nothing explicitly: pending callers keep waiting
                # only until their client gives up; new calls queue on
                # the fresh child. Clear stale pending so a late id
                # can never be misrouted.
                with self._pending_lock:
                    self._pending.clear()
                try:
                    self._spawn()
                except Exception as exc:  # noqa: BLE001
                    _log(f"mcp child spawn failed: {exc}")
                    time.sleep(2.0)
                    continue
            time.sleep(0.5)

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    self._proc.kill()
                except Exception:  # noqa: BLE001
                    pass

    # -- I/O ----------------------------------------------------------

    def _reader(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:  # noqa: BLE001
                _log(f"child non-JSON stdout dropped: {line[:120]!r}")
                continue
            mid = msg.get("id")
            if not isinstance(mid, str) or ":" not in mid:
                # e.g. the id-less graceful-restart notice the server
                # writes on exit. Nothing to route; log and drop.
                _log(f"child id-less message dropped: {line[:120]!r}")
                continue
            with self._pending_lock:
                entry = self._pending.pop(mid, None)
            if entry is None:
                _log(f"child response for unknown id {mid} dropped")
                continue
            original_id, deliver = entry
            msg["id"] = original_id
            try:
                deliver(msg)
            except Exception:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)

    def send(self, conn_key: str, seq: int, original_id: Any,
             deliver: "callable", msg: dict) -> None:
        """Forward one client message to the child.

        Requests (dicts the caller wants a response for) must pass a
        deliver callback; notifications pass deliver=None and are
        forwarded without an id rewrite.
        """
        if deliver is not None:
            child_id = f"{conn_key}:{seq}"
            with self._pending_lock:
                self._pending[child_id] = (original_id, deliver)
            msg = dict(msg)
            msg["id"] = child_id
        line = json.dumps(msg)
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                raise RuntimeError("mcp child is not running")
            proc.stdin.write(line + "\n")
            proc.stdin.flush()

    def call_tool(self, name: str, args: dict, timeout: float = 600.0) -> Any:
        """Synchronous tools/call against the child (worker translation).

        Returns the tool's decoded result dict. Raises on transport or
        protocol errors; a tool-level {"error": ...} dict is returned
        as-is for the caller to interpret.
        """
        box: dict = {}
        done = threading.Event()

        def _deliver(msg: dict) -> None:
            box["msg"] = msg
            done.set()

        with self._internal_seq_lock:
            self._internal_seq += 1
            seq = self._internal_seq
        self.send("worker", seq, None,
                  _deliver,
                  {"jsonrpc": "2.0", "id": 0, "method": "tools/call",
                   "params": {"name": name, "arguments": args}})
        if not done.wait(timeout):
            raise TimeoutError(f"tools/call {name} timed out")
        msg = box["msg"]
        if "error" in msg:
            err = msg["error"] or {}
            raise RuntimeError(err.get("message", f"tools/call {name} failed"))
        result = msg.get("result") or {}
        content = result.get("content") or []
        for item in content:
            if item.get("type") == "text":
                try:
                    return json.loads(item.get("text") or "null")
                except Exception:  # noqa: BLE001
                    return {"raw_text": item.get("text", "")}
        return result


# ---------------------------------------------------------------------------
# Worker-op translation (brain_worker line-JSON -> MCP tools/call)
# ---------------------------------------------------------------------------

class _WorkerTranslator:
    def __init__(self, child: _Child) -> None:
        self._child = child

    def handle(self, req: dict) -> dict:
        req_id = req.get("id")
        op = req.get("op", "")
        args = req.get("args") or {}
        try:
            result = self._dispatch_op(op, args)
            return {"id": req_id, "ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            return {"id": req_id, "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"}

    def _dispatch_op(self, op: str, args: dict) -> Any:
        child = self._child
        if op == "ping":
            import chromadb
            return {"pong": True, "chromadb": chromadb.__version__}
        if op == "dispatch":
            return child.call_tool(args["name"], args.get("args") or {})
        if op == "recall":
            call_args = {"query": args["query"], "k": int(args.get("k", 5))}
            for key in ("tier", "min_importance", "rerank", "decay",
                        "tier_priors", "fsrs", "skip_superseded"):
                if args.get(key) is not None:
                    call_args[key] = args[key]
            out = child.call_tool("brain_recall", call_args)
            if isinstance(out, dict) and "error" in out:
                raise RuntimeError(str(out["error"]))
            if isinstance(out, dict) and "results" in out:
                return out["results"]
            return out
        if op == "remember":
            call_args = {"text": args["text"],
                         "source_path": args.get("source_path", "<connector>")}
            if args.get("force_tier") is not None:
                call_args["force_tier"] = args["force_tier"]
            out = child.call_tool("brain_remember", call_args)
            if isinstance(out, dict) and "error" in out:
                raise RuntimeError(str(out["error"]))
            return out
        if op == "wake_up":
            out = child.call_tool("brain_wake_up", dict(args))
            if isinstance(out, dict) and "error" in out:
                raise RuntimeError(str(out["error"]))
            return out
        if op == "stats":
            out = child.call_tool("brain_stats", {})
            if isinstance(out, dict) and "error" in out:
                raise RuntimeError(str(out["error"]))
            return out
        if op == "shutdown":
            return None
        raise ValueError(f"unknown op: {op}")


# ---------------------------------------------------------------------------
# Socket servers
# ---------------------------------------------------------------------------

class _Conn:
    """One client connection to the MCP socket, proxied to the child."""

    def __init__(self, sock: socket.socket, child: _Child, key: str) -> None:
        self._sock = sock
        self._child = child
        self._key = key
        self._seq = 0
        self._write_lock = threading.Lock()
        self._closed = False

    def _deliver(self, msg: dict) -> None:
        line = json.dumps(msg) + "\n"
        with self._write_lock:
            if self._closed:
                return
            try:
                self._sock.sendall(line.encode())
            except OSError:
                self._closed = True

    def run(self) -> None:
        buf = b""
        try:
            while not self._closed:
                chunk = self._sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw)
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(msg, dict) and "id" in msg \
                            and "method" in msg:
                        self._seq += 1
                        try:
                            self._child.send(
                                self._key, self._seq, msg["id"],
                                self._deliver, msg)
                        except RuntimeError as exc:
                            self._deliver({
                                "jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32603,
                                          "message": str(exc)}})
                    else:
                        # Notification: forward untouched.
                        try:
                            self._child.send(self._key, 0, None, None, msg)
                        except RuntimeError:
                            pass
        except OSError:
            pass
        finally:
            self._closed = True
            try:
                self._sock.close()
            except OSError:
                pass


def _serve_worker_conn(sock: socket.socket, translator: _WorkerTranslator,
                       ) -> None:
    buf = b""
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    req = json.loads(raw)
                except Exception:  # noqa: BLE001
                    continue
                resp = translator.handle(req)
                sock.sendall((json.dumps(resp, default=str) + "\n").encode())
                if req.get("op") == "shutdown":
                    return
    except OSError:
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _bind(path: Path) -> socket.socket:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    srv.listen(64)
    return srv


def serve() -> int:
    # Graceful stop under systemd (SIGTERM) as well as Ctrl-C: flip an
    # event the main loop waits on, then run the same cleanup path.
    import signal
    stop_event = threading.Event()

    def _on_signal(signum, frame):  # noqa: ANN001
        stop_event.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    child = _Child()
    child.start()
    translator = _WorkerTranslator(child)
    mcp_path, worker_path = _sock_paths()
    mcp_srv = _bind(mcp_path)
    worker_srv = _bind(worker_path)
    _log(f"listening: mcp={mcp_path} worker={worker_path}")

    counter = [0]

    def _accept_mcp() -> None:
        while True:
            conn, _ = mcp_srv.accept()
            counter[0] += 1
            c = _Conn(conn, child, f"c{counter[0]}")
            threading.Thread(target=c.run, daemon=True,
                             name=f"mcp-conn-{counter[0]}").start()

    def _accept_worker() -> None:
        while True:
            conn, _ = worker_srv.accept()
            threading.Thread(target=_serve_worker_conn,
                             args=(conn, translator), daemon=True,
                             name="worker-conn").start()

    threading.Thread(target=_accept_mcp, daemon=True).start()
    threading.Thread(target=_accept_worker, daemon=True).start()
    try:
        while not stop_event.wait(3600):
            pass
    finally:
        child.stop()
        for p in (mcp_path, worker_path):
            try:
                p.unlink()
            except OSError:
                pass
    return 0


# ---------------------------------------------------------------------------
# Pump mode: stdio <-> socket relay (launcher + ssh bridge use this)
# ---------------------------------------------------------------------------

def pump(kind: str) -> int:
    mcp_path, worker_path = _sock_paths()
    path = mcp_path if kind == "mcp" else worker_path
    deadline = time.time() + 30.0
    sock: Optional[socket.socket] = None
    while time.time() < deadline:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(str(path))
            break
        except OSError:
            if sock is not None:
                sock.close()
                sock = None
            time.sleep(0.5)
    if sock is None:
        print(f"[brain-daemon pump] cannot connect to {path}",
              file=sys.stderr, flush=True)
        return 1

    def _stdin_to_sock() -> None:
        try:
            for line in sys.stdin.buffer:
                sock.sendall(line)
        except OSError:
            pass
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    t = threading.Thread(target=_stdin_to_sock, daemon=True)
    t.start()
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
    except OSError:
        pass
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["--pump"]:
        kind = args[1] if len(args) > 1 else "mcp"
        if kind not in ("mcp", "worker"):
            print("usage: brain_daemon --pump {mcp,worker}",
                  file=sys.stderr)
            return 2
        return pump(kind)
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
