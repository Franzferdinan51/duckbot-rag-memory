"""Persistent stdio bridge to the DuckBot brain worker.

The Hermes gateway runs an isolated bundled Python (``-I``: no user
site-packages, ``PYTHONPATH`` stripped) that cannot import ``chromadb``, so the
brain's stores are never opened from this process. Instead the module spawns
``src.brain_worker`` under the duckbot-rag-memory repo venv Python and speaks
the worker's stdio line-JSON protocol — the same bridge the duckbot-brain
MemoryProvider plugin uses. When the repo's ``.env`` sets
``DUCKBOT_BRAIN_DAEMON_SSH``, the worker transparently relays every op to the
brain daemon over ssh, so the single-opener rule is preserved and the gateway
never touches a store directly.

The ops mirror ``src/brain_worker._handle``: ``ping``, ``stats``, ``recall``,
``remember``, ``wake_up`` and ``dispatch`` (the brain tools). Blocks,
quarantine and chunk deletion are intentionally NOT exposed here — the
sidebar is a read/remember surface, not an admin console.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

_log = logging.getLogger(__name__)

# Generous on purpose: the first call pays an ssh handshake plus a remote
# chromadb import, and the worker stays warm for every call after it. A
# wedged worker is killed so the next call respawns a fresh one.
DEFAULT_TIMEOUT = 75.0

_ROOT_OVERRIDE_ENV = "DUCKBOT_RAG_MEMORY_ROOT"
_root_cache: Optional[str] = None
_root_lock = threading.Lock()

# Tiers the brain accepts for ``remember(force_tier=...)``.
TIERS = ("working", "episodic", "semantic", "procedural")


class BrainUnavailable(RuntimeError):
    """The duckbot-rag-memory checkout / worker could not be reached."""


def _discover_root() -> str:
    """Locate the duckbot-rag-memory repo root (two-pass, like the provider).

    Order: an explicit ``DUCKBOT_RAG_MEMORY_ROOT`` override, the canonical
    ``~/duckbot-rag-memory``, then an upward walk from this file (dev/IDE
    layouts where the repo sits above the plugin directory).
    """
    global _root_cache
    with _root_lock:
        if _root_cache is not None:
            return _root_cache
        candidates: list[Path] = []
        override = os.environ.get(_ROOT_OVERRIDE_ENV, "").strip()
        if override:
            candidates.append(Path(override).expanduser())
        candidates.append(Path.home() / "duckbot-rag-memory")
        for up in range(6):
            candidates.append(Path(__file__).resolve().parents[up])
        for cand in candidates:
            if (cand / "src" / "brain_worker.py").exists():
                _root_cache = str(cand)
                return _root_cache
        raise BrainUnavailable(
            "duckbot-rag-memory not found. Set "
            f"{_ROOT_OVERRIDE_ENV} or install the repo at ~/duckbot-rag-memory."
        )


def _venv_python(root: str) -> str:
    """The repo venv interpreter (POSIX or Windows layout), or raise."""
    base = Path(root) / ".venv"
    for cand in (base / "bin" / "python", base / "Scripts" / "python.exe",
                 base / "Scripts" / "python"):
        if cand.exists():
            return str(cand)
    raise BrainUnavailable(f"no venv python under {base}; run the repo's setup first")


def _bridge_host() -> str:
    """The remote daemon host from the repo ``.env``, or ``''`` for local.

    Read-only sniff of the repo .env so the UI can tell the user whether they
    are looking at a remote daemon or a local store. Never written.
    """
    try:
        root = _discover_root()
        env_path = Path(root) / ".env"
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("DUCKBOT_BRAIN_DAEMON_SSH="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val and not val.startswith("#"):
                    return val
    except OSError:
        pass
    return ""


def _worker_env(base: Optional[dict] = None) -> dict:
    """Environment for the spawned worker. Single-opener is unconditional:
    DUCKBOT_BRAIN_DATA_DIR is ALWAYS removed, even when the gateway
    environment carries it — its presence would make src.brain_worker open a
    LOCAL store instead of relaying to the daemon over ssh."""
    env = dict(os.environ if base is None else base)
    env.pop("PYTHONPATH", None)  # the venv is self-contained
    env.pop("DUCKBOT_BRAIN_DATA_DIR", None)
    env.setdefault("DUCKBOT_EMBEDDING", "lmstudio")
    env["PYTHONUNBUFFERED"] = "1"
    return env


class _WorkerClient:
    """One persistent brain-worker subprocess, strict request/response."""

    def __init__(self, root: str, python_bin: str) -> None:
        self._root = root
        self._python = python_bin
        self._proc: Optional[subprocess.Popen] = None
        self._err_file = None  # worker stderr log handle, closed with the proc
        self._lock = threading.Lock()
        self._seq = 0

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        env = _worker_env()
        log_path = Path(self._root) / "data" / "hermes-sidebar-brain-worker.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            err = open(log_path, "ab")
            self._err_file = err
        except Exception:  # noqa: BLE001
            err = subprocess.DEVNULL
            self._err_file = None
        self._proc = subprocess.Popen(
            [self._python, "-m", "src.brain_worker"],
            cwd=self._root, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=err, text=True, bufsize=1,
        )

    def call(self, op: str, args: Optional[dict] = None,
             timeout: float = DEFAULT_TIMEOUT) -> Any:
        """One round-trip on a scratch thread so a wedged worker can't hang the
        request. On timeout the worker is killed; the next call respawns it."""
        box: dict = {}

        def _run() -> None:
            try:
                box["result"] = self._call_blocking(op, args)
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            self.close(hard=True)  # wedged worker: no time for a polite exit
            raise BrainUnavailable(f"brain worker '{op}' exceeded {timeout:.0f}s")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def _call_blocking(self, op: str, args: Optional[dict]) -> Any:
        with self._lock:
            try:
                self.start()
            except OSError as exc:  # spawn failure = brain unreachable
                raise BrainUnavailable(f"could not start brain worker: {exc}")
            proc = self._proc
            if proc is None or proc.stdin is None or proc.stdout is None:
                raise BrainUnavailable("brain worker not started")
            self._seq += 1
            req_id = self._seq
            proc.stdin.write(json.dumps(
                {"id": req_id, "op": op, "args": args or {}}) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                raise BrainUnavailable("brain worker exited unexpectedly")
            resp = json.loads(line)
            if resp.get("id") != req_id:
                raise BrainUnavailable("brain worker protocol desync")
            if not resp.get("ok"):
                raise BrainUnavailable(str(resp.get("error", "brain worker error")))
            return resp.get("result")

    def close(self, hard: bool = False) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if not hard:
            # Graceful: ask the worker to shut itself down first.
            try:
                proc.stdin.write(json.dumps(
                    {"id": -1, "op": "shutdown", "args": {}}) + "\n")
                proc.stdin.flush()
            except Exception:  # noqa: BLE001
                pass
        try:
            if hard:
                proc.kill()  # wedged worker: skip the handshake entirely
            else:
                proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
        # Release the parent-side handles so restarts don't leak fds.
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass
        if self._err_file is not None:
            try:
                self._err_file.close()
            except Exception:  # noqa: BLE001
                pass
            self._err_file = None


_client: Optional[_WorkerClient] = None
_client_lock = threading.Lock()


def _get_client() -> _WorkerClient:
    global _client
    with _client_lock:
        if _client is None:
            root = _discover_root()
            _client = _WorkerClient(root, _venv_python(root))
        return _client


def call(op: str, args: Optional[dict] = None,
         timeout: float = DEFAULT_TIMEOUT) -> Any:
    return _get_client().call(op, args, timeout)


def shutdown() -> None:
    global _client
    with _client_lock:
        if _client is not None:
            _client.close()
            _client = None


atexit.register(shutdown)


# ---------------------------------------------------------------------------
# Normalisation + high-level helpers
# ---------------------------------------------------------------------------

def _num(value: Any, default: Any = None) -> Any:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _norm_row(row: Any) -> dict:
    """Normalize a recall/verbatim row from any serializer version into one
    stable shape. Remote daemons and local checkouts disagree on key names
    (``id`` vs ``chunk_id``, importance at top level vs inside ``metadata``),
    so every field is read defensively and display-only extras are preserved.
    """
    if not isinstance(row, dict):
        return {"id": "", "text": str(row), "tier": None, "importance": None,
                "score": None, "source_path": "", "metadata": {}}
    md = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    text = (row.get("text") or row.get("verbatim_text")
            or row.get("context") or row.get("preview") or "")
    out = {
        "id": row.get("chunk_id") or row.get("id") or "",
        "text": text,
        "tier": row.get("tier") or md.get("tier") or None,
        "importance": _num(row.get("importance", md.get("importance"))),
        "score": _num(row.get("score")),
        "source_path": row.get("source_path") or md.get("source_path") or "",
        "metadata": md,
    }
    for key in ("match_count", "highlights", "urgency", "retrievability",
                "elapsed_days", "stability_days", "difficulty"):
        if row.get(key) is not None:
            out[key] = row[key]
    return out


def _unwrap(result: Any, key: str) -> list:
    """dispatch() returns ``{key: [...]}`` or ``{"error": "..."}``; pull the list."""
    if isinstance(result, dict) and result.get("error"):
        raise BrainUnavailable(str(result["error"]))
    if isinstance(result, dict) and isinstance(result.get(key), list):
        return result[key]
    if isinstance(result, list):
        return result
    return []


def _mask_ssh_target(val: str) -> str:
    """Reduce an ssh target to a bare hostname for display. User names,
    ports, identity paths and any credential material never reach the UI."""
    val = (val or "").strip()
    if "@" in val:
        val = val.rsplit("@", 1)[1]
    tokens = [tok for tok in val.split() if tok]
    if tokens and tokens[0].lower() == "ssh":
        tokens = tokens[1:]
    return (tokens[-1] if tokens else "")[:80]


def ping() -> dict:
    result = call("ping", timeout=45.0) or {}
    host = _bridge_host()
    return {
        "pong": bool(result.get("pong")),
        "chromadb": result.get("chromadb", ""),
        "root": _discover_root(),
        # Masked: the UI only needs to know WHICH host, never the full target.
        "daemon_ssh": _mask_ssh_target(host),
        "bridge": bool(host),
    }


def stats() -> dict:
    start = time.perf_counter()
    result = call("stats") or {}
    if isinstance(result, dict):
        result = dict(result)
        result["bridge_ms"] = int((time.perf_counter() - start) * 1000)
    return result


def recall(query: str, k: int = 8, tier: Optional[str] = None) -> dict:
    args: dict = {"query": query, "k": int(k)}
    if tier:
        args["tier"] = tier
    rows = call("recall", args) or []
    if not isinstance(rows, list):
        rows = _unwrap(rows, "results")
    return {"results": [_norm_row(r) for r in rows], "query": query, "k": int(k)}


def search_verbatim(needle: str, k: int = 8) -> dict:
    result = call("dispatch", {"name": "brain_search_verbatim",
                               "args": {"needle": needle, "k": int(k)}})
    matches = _unwrap(result, "matches")
    return {"matches": [_norm_row(m) for m in matches], "needle": needle}


def wake_up(k: int = 8) -> dict:
    result = call("wake_up", {"k": int(k)}) or {}
    if isinstance(result, dict) and isinstance(result.get("memories"), list):
        result = dict(result)
        result["memories"] = [_norm_row(m) for m in result["memories"]]
    return result


def fsrs_review(k: int = 10, tier: Optional[str] = None) -> dict:
    args: dict = {"k": int(k)}
    if tier:
        args["tier"] = tier
    result = call("dispatch", {"name": "brain_fsrs_review", "args": args})
    return {"queue": _unwrap(result, "queue")}


def decay_status(k: int = 50, tier: Optional[str] = None) -> dict:
    args: dict = {"k": int(k)}
    if tier:
        args["tier"] = tier
    result = call("dispatch", {"name": "brain_decay_status", "args": args})
    if isinstance(result, dict) and result.get("error"):
        raise BrainUnavailable(str(result["error"]))
    return result if isinstance(result, dict) else {}


def remember(text: str, source: str = "hermes-sidebar",
             force_tier: Optional[str] = None) -> dict:
    """Store one memory. Returns the brain's RememberResult (or a rate-limit /
    error payload) so the caller can show concrete feedback. Never raises on a
    rejected-but-handled write; only transport failures raise."""
    args: dict = {"text": text, "source_path": source}
    if force_tier:
        args["force_tier"] = force_tier
    result = call("remember", args) or {}
    return result if isinstance(result, dict) else {"stored": False}