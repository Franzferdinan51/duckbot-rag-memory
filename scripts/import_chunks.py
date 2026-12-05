"""One-off migration tool (v0.20.0, ISSUES #14): import chunks
exported by scripts/mac_store_export.py into this store.

Run ON ROBIN, from the Robin checkout, while the brain daemon is
STOPPED (this script must be the store's only opener):

    systemctl --user stop duckbot-brain-daemon
    DUCKBOT_EMBEDDING=lmstudio .venv/bin/python \
        scripts/import_chunks.py mac-export.jsonl
    systemctl --user start duckbot-brain-daemon

The export is text-only (the Mac store's vector segments are
corrupt), so chunks Robin is missing get RE-EMBEDDED here with the
pinned provider (same model, same dimensions — embeddings are
reproducible). Chunk ids, documents and metadatas are preserved
exactly; chunks whose id already exists are skipped (the canonical
store wins).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src._env import load_repo_dotenv  # noqa: E402

load_repo_dotenv()


async def _embed_all(texts: list[str]) -> list[list[float]]:
    from src.embeddings import get_default_provider
    provider = get_default_provider()
    out: list[list[float]] = []
    for i in range(0, len(texts), 64):
        out.extend(await provider.embed(texts[i:i + 64]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("export_file")
    args = ap.parse_args()

    import chromadb

    persist = _ROOT / "data" / "chroma"
    client = chromadb.PersistentClient(path=str(persist))
    cols = {c.name: c for c in client.list_collections()}
    print(f"target collections: {sorted(cols)}", file=sys.stderr)

    records: dict[str, list[dict]] = {}
    with open(args.export_file) as fh:
        for line in fh:
            rec = json.loads(line)
            records.setdefault(rec["collection"], []).append(rec)

    total_added = total_skipped = total_nodoc = 0
    for name, recs in sorted(records.items()):
        if name not in cols:
            print(f"{name}: NOT a target collection, "
                  f"{len(recs)} records dropped", file=sys.stderr)
            continue
        coll = cols[name]
        existing = set(coll.get(include=[])["ids"])
        missing = [r for r in recs if r["id"] not in existing]
        skipped = len(recs) - len(missing)
        docs = [r["document"] for r in missing]
        nodoc = sum(1 for d in docs if not d)
        embed_texts = [d if d else "" for d in docs]
        print(f"{name}: {len(recs)} exported, {skipped} already "
              f"present, {len(missing)} to import ({nodoc} without "
              f"document text)", file=sys.stderr)
        if not missing:
            total_skipped += skipped
            continue
        vectors = asyncio.run(_embed_all(embed_texts))
        added = 0
        for i in range(0, len(missing), 100):
            batch = missing[i:i + 100]
            coll.add(
                ids=[r["id"] for r in batch],
                documents=[r["document"] for r in batch],
                metadatas=[r["metadata"] or {} for r in batch],
                embeddings=vectors[i:i + 100])
            added += len(batch)
        print(f"{name}: added {added}", file=sys.stderr)
        total_added += added
        total_skipped += skipped
        total_nodoc += nodoc

    print(f"TOTAL added={total_added} skipped_existing={total_skipped} "
          f"no_document={total_nodoc}", file=sys.stderr)
    for name, c in sorted(cols.items()):
        print(f"collection {name}: {c.count()} chunks", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
