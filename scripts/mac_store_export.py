"""One-off migration tool (v0.20.0, ISSUES #14): drain + export the
Mac-local brain store before it is retired.

Run ON THE MAC, from the Mac checkout, while no other process is
actively writing the Mac store:

    .venv/bin/python scripts/mac_store_export.py --out mac-export.jsonl

The Mac store's HNSW vector segments are corrupt after months of
multi-writer abuse (get(include=["embeddings"]) raises IndexError in
local_persistent_hnsw.get_vectors), so this export is TEXT-ONLY:
documents + metadatas via the metadata segment, paged, with a per-id
fallback for any page that fails. scripts/import_chunks.py on Robin
re-embeds the (few) chunks Robin is actually missing with the same
pinned embedder — embeddings are reproducible, text is not.

The drain wait at the start gives chroma's queue consumers a window
to replay what they can under a single opener; it proceeds on
timeout regardless — the metadata segment is the source of truth
for what gets exported.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src._env import load_repo_dotenv  # noqa: E402

load_repo_dotenv()


def _offsets(db_path: Path) -> tuple[list[int], int, int]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        offs = [int.from_bytes(blob, "big") for (blob,) in
                con.execute("SELECT seq_id FROM max_seq_id")]
        qmin, qmax, qn = con.execute(
            "SELECT MIN(seq_id), MAX(seq_id), COUNT(*) "
            "FROM embeddings_queue").fetchone()
        return offs, qmax or 0, qn or 0
    finally:
        con.close()


def _export_collection(coll, fh, wanted: set[str] | None) -> int:
    """Export one collection text-only, paged. Returns rows written."""
    written = 0
    all_ids = coll.get(include=[])["ids"]
    if wanted is not None:
        all_ids = [i for i in all_ids if i in wanted]
    page = 200
    for start in range(0, len(all_ids), page):
        batch_ids = all_ids[start:start + page]
        try:
            got = coll.get(ids=batch_ids,
                           include=["documents", "metadatas"])
            rows = list(zip(got["ids"], got["documents"],
                            got["metadatas"]))
        except Exception as exc:  # noqa: BLE001
            print(f"{coll.name}: page at {start} failed ({exc}); "
                  f"falling back to per-id", file=sys.stderr)
            rows = []
            for cid in batch_ids:
                try:
                    one = coll.get(ids=[cid],
                                   include=["documents", "metadatas"])
                    rows.extend(zip(one["ids"], one["documents"],
                                    one["metadatas"]))
                except Exception as exc2:  # noqa: BLE001
                    print(f"{coll.name}: chunk {cid} unexportable: "
                          f"{exc2}", file=sys.stderr)
        for cid, doc, meta in rows:
            fh.write(json.dumps({
                "collection": coll.name,
                "id": cid,
                "document": doc,
                "metadata": meta,
            }) + "\n")
            written += 1
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids-from", default="",
                    help="file of chunk ids to export (default: all)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--drain-timeout", type=float, default=180.0)
    args = ap.parse_args()

    import chromadb

    persist = _ROOT / "data" / "chroma"
    db_path = persist / "chroma.sqlite3"
    client = chromadb.PersistentClient(path=str(persist))
    cols = client.list_collections()
    print(f"collections: {[c.name for c in cols]}", file=sys.stderr)
    counts = {c.name: c.count() for c in cols}
    print(f"counts at open: {counts}", file=sys.stderr)

    deadline = time.time() + args.drain_timeout
    while True:
        offs, qmax, qn = _offsets(db_path)
        print(f"offsets={sorted(offs)} queue_tail={qmax} "
              f"queue_rows={qn}", file=sys.stderr)
        if offs and min(offs) >= qmax:
            print("drain complete: all segments at queue tail",
                  file=sys.stderr)
            break
        if time.time() >= deadline:
            print("drain TIMEOUT: exporting applied state as-is",
                  file=sys.stderr)
            break
        for c in cols:
            try:
                c.get(limit=1, include=["documents"])
            except Exception:  # noqa: BLE001
                pass
        time.sleep(5)

    wanted: set[str] | None = None
    if args.ids_from:
        wanted = {ln.strip() for ln in
                  Path(args.ids_from).read_text().splitlines() if ln.strip()}
        print(f"exporting {len(wanted)} requested ids", file=sys.stderr)

    total = 0
    with open(args.out, "w") as fh:
        for c in cols:
            n = _export_collection(c, fh, wanted)
            print(f"{c.name}: exported {n}", file=sys.stderr)
            total += n
    print(f"wrote {total} chunks to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
