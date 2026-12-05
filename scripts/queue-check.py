#!/usr/bin/env python3
"""Queue health check for the duckbot brain's chroma store.

Prints the embeddings_queue depth and the age of the oldest unconsumed
row. Exit codes:
  0 — depth at or below DUCKBOT_QUEUE_MAX (default 1000)
  1 — depth above the limit (consumption is wedged; see ISSUES.md #9/#10)
  2 — queue could not be read (missing db/table) — treated as healthy by
      the sync wrapper only when the store does not exist yet

Wired into scripts/brain-sync-wrapper.sh as a circuit breaker: the
hourly sync refuses to pile more upserts onto a wedged queue. Also run
by hand when brain calls start timing out — check this FIRST.
"""
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = Path(
    os.environ.get("DUCKBOT_CHROMA_DIR", str(ROOT / "data" / "chroma"))
) / "chroma.sqlite3"


def main() -> int:
    try:
        limit = int(os.environ.get("DUCKBOT_QUEUE_MAX", "1000"))
    except ValueError:
        limit = 1000
    if not DB.exists():
        print(f"queue-check: no chroma db at {DB} (fresh store?)")
        return 2
    try:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5.0)
        try:
            depth, oldest = conn.execute(
                "SELECT COUNT(*), MIN(created_at) FROM embeddings_queue"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"queue-check: could not read queue: {e}")
        return 2
    depth = int(depth or 0)
    age = ""
    if oldest:
        ts = datetime.strptime(str(oldest), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        age = f", oldest row {max(0.0, (datetime.now(timezone.utc) - ts).total_seconds()):.0f}s old"
    print(f"queue-check: embeddings_queue depth={depth} (limit {limit}){age}")
    if depth > limit:
        print(
            "queue-check: WEDGED — consumption is stalled. See ISSUES.md "
            "#9/#10: back up data/chroma/chroma.sqlite3, then clear "
            "embeddings_queue; do not keep ingesting into a wedged queue.",
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
