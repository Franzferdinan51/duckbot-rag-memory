#!/usr/bin/env python3
"""Repair a wedged or stuck embeddings_queue in the duckbot brain's chroma store.

Companion to queue-check.py. queue-check.py *detects* the wedge; this script
*repairs* it.

Background (ISSUES.md #9/#10/#11):
  Writes advance each segment's max_seq_id offset, but the corresponding
  embeddings_queue rows are only reclaimed when a segment reloads and replays
  rows *above* its offset. Rows that fall *below* the offset (already applied)
  are never replayed, so they accumulate forever. Once depth exceeds
  DUCKBOT_QUEUE_MAX the queue is "wedged" and fresh workers may refuse to
  start. Clearing the queue naively is unsafe: seq_id has no AUTOINCREMENT, so
  an empty table restarts at 1 while the offsets stay high — every subsequent
  write then looks older than the offset and is *silently discarded* (#11).

  This script therefore:
    1. backs up chroma.sqlite3,
    2. deletes only the *stuck* rows (seq_id <= max segment offset — these are
       already-applied writes, so deleting them loses no data),
    3. plants one sentinel DELETE row per collection topic *above* the max
       offset, so the rowid frontier stays ahead of every offset and the next
       real write is applied instead of discarded,
    4. re-checks the queue and reports.

Usage:
  .venv/bin/python scripts/queue-repair.py [--dry-run] [--yes]

  --dry-run   report what would change, touch nothing
  --yes       skip the interactive confirmation

Env:
  DUCKBOT_CHROMA_DIR   chroma data dir (default: <repo>/data/chroma)

Exit codes:
  0 — healthy (nothing stuck) or repair completed
  1 — aborted (confirmation declined, or daemon still running without --yes)
  2 — db missing / unreadable
"""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = Path(
    os.environ.get("DUCKBOT_CHROMA_DIR", str(ROOT / "data" / "chroma"))
) / "chroma.sqlite3"


def _daemon_running() -> bool:
    """True if a brain_daemon process is alive (store is owned by it, #14)."""
    try:
        out = subprocess.run(
            ["pgrep", "-f", "src.brain_daemon"],
            capture_output=True, text=True, timeout=5,
        )
        return out.returncode == 0 and out.stdout.strip() != ""
    except Exception:
        return False


def _max_offset(conn: sqlite3.Connection) -> int:
    """Highest max_seq_id offset across all segments (blob or int encoded)."""
    offsets = []
    for (blob,) in conn.execute("SELECT seq_id FROM max_seq_id"):
        if isinstance(blob, (bytes, bytearray)):
            offsets.append(int.from_bytes(blob, "big"))
        elif blob is not None:
            try:
                offsets.append(int(blob))
            except (TypeError, ValueError):
                continue
    return max(offsets) if offsets else 0


def _topics(conn: sqlite3.Connection) -> list[str]:
    """Distinct collection topics present in the queue (no hardcoded UUIDs)."""
    rows = conn.execute(
        "SELECT DISTINCT topic FROM embeddings_queue WHERE topic IS NOT NULL"
    ).fetchall()
    return [r[0] for r in rows if r[0]]


def main() -> int:
    ap = argparse.ArgumentParser(description="Repair a wedged embeddings_queue.")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would change, touch nothing")
    ap.add_argument("--yes", action="store_true",
                    help="skip the interactive confirmation")
    args = ap.parse_args()

    if not DB.exists():
        print(f"queue-repair: no chroma db at {DB}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(str(DB), timeout=10.0)
    try:
        depth = conn.execute(
            "SELECT COUNT(*) FROM embeddings_queue").fetchone()[0]
        qmax = conn.execute(
            "SELECT MAX(seq_id) FROM embeddings_queue").fetchone()[0]
        max_off = _max_offset(conn)
        print(f"queue-repair: depth={depth} qmax={qmax} max_offset={max_off}")

        if depth == 0:
            print("queue-repair: queue is empty, nothing to do")
            return 0

        # Stuck rows = already applied (seq at or below the highest offset).
        stuck = conn.execute(
            "SELECT COUNT(*) FROM embeddings_queue WHERE seq_id <= ?",
            (max_off,),
        ).fetchone()[0]
        print(f"queue-repair: stuck rows (seq <= max_offset): {stuck}")

        if stuck == 0:
            print("queue-repair: no stuck rows, queue is healthy")
            return 0

        topics = _topics(conn)
        print(f"queue-repair: {len(topics)} collection topic(s) in queue")

        if args.dry_run:
            print(f"queue-repair: [dry-run] would delete {stuck} stuck rows "
                  f"and plant {len(topics)} sentinel(s) above seq {max_off}")
            return 0

        if _daemon_running() and not args.yes:
            print("queue-repair: brain_daemon is running — stop it first "
                  "(systemctl --user stop duckbot-brain-daemon) or pass --yes "
                  "to proceed anyway (not recommended).", file=sys.stderr)
            return 1

        if not args.yes:
            resp = input(f"Delete {stuck} stuck rows and plant {len(topics)} "
                         f"sentinel(s)? [y/N] ")
            if resp.strip().lower() != "y":
                print("queue-repair: aborted")
                return 1

        # 1. Backup
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = DB.with_name(f"{DB.name}.bak-{ts}-queuefix")
        shutil.copy2(DB, backup)
        print(f"queue-repair: backup -> {backup.name}")

        # 2. Delete stuck rows (already-applied writes; no data loss)
        conn.execute(
            "DELETE FROM embeddings_queue WHERE seq_id <= ?", (max_off,))
        print(f"queue-repair: deleted {stuck} stuck rows")

        # 3. Plant sentinels above the frontier (#11: keep the rowid frontier
        #    ahead of every offset AND above any rows that survived the delete,
        #    so a sentinel seq can never collide with a live row's primary key).
        qmax_now = conn.execute(
            "SELECT MAX(seq_id) FROM embeddings_queue").fetchone()[0] or 0
        base = max(qmax_now, max_off) + 1
        if not topics:
            topics = ["persistent://default/default/_queue-repair-sentinel"]
        for i, topic in enumerate(topics):
            seq = base + i
            conn.execute(
                "INSERT INTO embeddings_queue (seq_id, operation, topic, id) "
                "VALUES (?, 3, ?, ?)",
                (seq, topic, f"seq-sentinel-{ts}-{i}"),
            )
            print(f"queue-repair: sentinel seq={seq} topic={topic}")

        conn.commit()

        # 4. Verify
        depth_after = conn.execute(
            "SELECT COUNT(*) FROM embeddings_queue").fetchone()[0]
        qmax_after = conn.execute(
            "SELECT MAX(seq_id) FROM embeddings_queue").fetchone()[0]
        print(f"queue-repair: after -> depth={depth_after} qmax={qmax_after}")
        print("queue-repair: repair complete — restart the daemon to apply")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())