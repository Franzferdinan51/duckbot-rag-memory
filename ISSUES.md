# Known Issues & Design Notes

## 1. Graceful Restart (FIXED in v0.15.2)

**Problem:** After a `brain_update` (git pull), the Python MCP server still runs the old code.
The only way to pick up changes was restarting the entire OpenClaw gateway.
(v0.19.0 note: the OpenClaw plugin shim this issue's fix describes was
removed with the rest of OpenClaw support; `brain_restart` itself remains.)

**Root Cause:** The Python MCP server runs as a long-lived subprocess spawned by the
plugin shim. There was no mechanism to restart it without killing the gateway.

**Fix (v0.15.2):**
- `brain_restart` tool: sets `_restart_requested` flag → main loop exits cleanly
- Plugin shim `child.on('exit')`: auto-respawns a new Python process with a 2s delay
- Plugin shim `globalThis.handle.restart()`: manual restart without gateway restart
- Suppresses `NotOpenSSLWarning` urllib3 noise from stderr log

**Usage:**
```bash
# Via tool call (from any agent):
brain_restart({})

# Via plugin handle (from gateway logs or another process):
# globalThis[Symbol.for('openclaw.duckbot-memory')].restart()
```

---

## 2. Double MCP Servers ~~(Known Behavior)~~ → FIXED in v0.15.2

**Previous Symptom:** `ps aux | grep mcp_server` showed 2 Python MCP server processes.

**Root Cause:** Each gateway worker independently loaded the plugin and spawned its own
Python subprocess.

**Fix (v0.15.2):** Singleton pattern — module-level globals (`_sharedRpc`, `_sharedChild`,
`_refCount`) are shared across all gateway workers. First worker spawns the Python
process; subsequent workers join the singleton. Reference counting ensures only the last
worker to shut down kills the process.

**Result:** `ps aux | grep mcp_server` now shows exactly **1** Python process regardless
of gateway worker count.

---

## 3. Workspace venv Uses System Python (Low Priority)

**Symptom:** `.venv/bin/python` symlinks to CommandLineTools Python instead of a
standalone copy.

**Impact:** Low — works fine in practice. Only noticeable if the system Python
version changes.

**Fix if needed:**
```bash
python3 -m venv --clear .venv
.venv/bin/pip install -r requirements.txt
```

---

## 4. Desktop vs Workspace Repo Duality — RESOLVED (2026-11-26)

**Historical symptom:** Two installations existed
(`~/Desktop/duckbot-rag-memory/` legacy, `~/.openclaw/workspace/…`).

**Resolution:** The canonical install is now `~/duckbot-rag-memory` on
every host. The brain itself lives on Robin (`~/duckbot-rag-memory`,
systemd timers); the Mac keeps a checkout at the same path for the
Hermes plugin + MCP-over-SSH. GitHub `main`, Robin, and the Mac were
verified at the same commit in the 2026-11-26 reconciliation. The
Desktop and .openclaw-workspace copies are gone/retired — do not
recreate them.

---

## 5. LaunchAgent Spawn Loop (Historical — Resolved)

**Symptom (historical):** Killing the watcher process caused it to respawn immediately.

**Root Cause:** The `com.duckbot.memory-watcher` LaunchAgent has `KeepAlive: {SuccessfulExit: false}`,
which means it always restarts the watcher, even for clean exits.

**Status:** This is intentional for the watcher daemon (it should always run). However, when
switching between repo versions (desktop ↔ workspace), manually kill all watchers first:
```bash
pkill -f 'src.watcher'
```
Then restart the LaunchAgent:
```bash
launchctl unload ~/Library/LaunchAgents/com.duckbot.memory-watcher.plist
launchctl load ~/Library/LaunchAgents/com.duckbot.memory-watcher.plist
```

---

## 6. brain_sync Hang on sentence_transformers (RESOLVED in v0.15.1)

**Symptom (resolved):** `brain_sync` tool call hung indefinitely on second+ call.

**Root Cause:** `sentence_transformers` CrossEncoder import hangs indefinitely when
`torch` is already loaded in the process. The import lock is uninterruptible.

**Fix (v0.15.1):**
- `_ensure_model()` refuses to attempt CrossEncoder load unless `sentence_transformers`
  is already in `sys.modules`
- ThreadPoolExecutor with 30s timeout for `be.score()` calls
- `SentenceTransformersBackend.available()` uses `find_spec` instead of `import`
- Cross-encoder rerank effectively disabled in environments with the torch hang
- Falls through to input order (acceptable — same ranking, no hang)

---

## 7. SIGSEGV in watcher.py (RESOLVED in v0.15.1)

**Symptom (resolved):** Watcher daemon crashed with SIGSEGV when using
`TierAssignment` as dict keys.

**Root Cause:** `TierAssignment` was a `@dataclass(frozen=True)` but without an explicit
`__hash__` override, making it unhashable. Using it as a dict key caused a segfault.

**Fix:** `TierAssignment` now has `@dataclass(eq=False, frozen=True)` + explicit `__hash__`.

---

## 8. Watcher RuntimeWarning (RESOLVED in v0.15.1)

**Symptom (resolved):** `RuntimeWarning: coroutine was never awaited` in watcher logs.

**Root Cause:** `store.add_chunks()` is an async function but was called without `await`.

**Fix:** Added `await` to the `store.add_chunks()` call in watcher.py.

---

## 9. Fresh brain workers deadlock in hnswlib addPoint on queue replay (FIXED in v0.19.1)

**Problem:** From 2026-12-01 evening, Hermes brain recall and wake_up hung for
minutes ("Running brain recall…" past 420s, prefetch timeouts, then
`brain worker exited unexpectedly`). Long-lived workers kept working;
every *fresh* worker wedged on its first recall and never answered again.

**Root Cause:** Chroma replays `embeddings_queue` rows newer than the
segment's persisted seq id on every load. 11 upsert rows (2026-11-16
20:45–21:28 cluster + one 2026-11-29) sat unconsumed in the queue, and
replaying them deadlocks inside hnswlib: `addPoint` for an upsert locks
the existing element's mutex, then `searchBaseLayer` tries to lock the
same (non-recursive) mutex when the traversal reaches that element — an
upsert whose previous version is its own nearest neighbor deadlocks
against itself. Verified by thread dump of a wedged worker: main thread
parked 100% in `addPoint → searchBaseLayer → std::mutex::lock →
__psynch_mutexwait`, no other thread holding anything. The wedged worker
also held the sqlite write lock, which blocked all queue maintenance.
Two amplifier bugs in our own code: the Hermes plugin kept a timed-out
worker registered forever (its scratch thread held the client lock in
`readline()`, so one wedge poisoned the whole session), and Hermes
prefetch's empty queries raised `ValueError` out of `Memory.recall`
(308 tracebacks in `brain-worker.log`).

**Fix (v0.19.1):**
- Store: sqlite `.backup` taken, then the 11 vector-bearing queue rows
  deleted (backup preserves them; the memories keep their previously
  indexed versions). Cold-start recall: never → ~1s.
- Plugin `_WorkerClient.call`: on timeout, terminate the worker so the
  lock frees and the next call respawns fresh.
- `Brain.recall`: empty/whitespace query returns `[]` (connector-layer
  no-op; `Memory.recall`'s strict contract unchanged).

**Watch for:** any future re-ingest that upserts an already-indexed chunk
can re-poison the queue the same way. If fresh workers wedge in
`addPoint` again, check `embeddings_queue` for vector-bearing rows
first — and prefer delete-then-add over upsert for re-ingests.
(Update 2026-12-05: it recurred — see issue #10. The write path is
delete-then-add as of v0.19.2, so this watch now applies only to any
future code that reintroduces a vector-bearing upsert.)

---

## Future Improvements

1. ~~Singleton MCP server~~ — ✅ Done in v0.15.2
2. **Plugin hot-reload**: Reload plugin code without restarting gateway
3. ~~**LM Studio embeddings on Mac mini**~~ — obsolete (2026-12-05): the brain
   runs on Robin and embeds via LM Studio on the Mac over the ssh tunnel
   (nomic 768-dim, pinned by DUCKBOT_EMBEDDING=lmstudio); the local
   sentence-transformers provider is an explicit opt-in only (v0.19.2)
4. **FSEvents watcher**: watchdog FSEvents causes segfaults when ChromaDB + httpx are
   also loaded in the same process (known macOS issue). Polling is safe and reliable.
   Poll interval reduced from 300s to 60s (5× more responsive). If you set
   `DUCKBOT_WATCH_USE_FSEVENTS=1` and the watcher crashes, that's the known bug —
   don't file it, just unset the env var and use polling.
5. ~~Clean up orphaned desktop repo~~ — done: canonical location is
   `~/duckbot-rag-memory` on both live hosts (Robin hosts the brain;
   Mac hosts the Hermes plugin). See issue 4 (resolved 2026-11-26).

## 10. Queue re-poisoning recurrence — 1,421 rows, 8 orphaned servers (FIXED in v0.19.2)

**Problem (2026-12-05):** Hermes reported `brain_stats` timing out at
420s and "no local daemon" (the servers live on Robin, spawned per MCP
connection over ssh). Robin held **8 wedged `src.mcp_server` processes**
from Dec 04 (~0 CPU each) and the chroma `embeddings_queue` held
**1,421 unconsumed upsert rows** (oldest 2026-11-28) — the v0.19.1
failure (issue #9) again, at ~100× the scale, three days after the
v0.19.1 store repair.

**Root cause — three compounding defects:**
1. **The write path still upserted.** v0.19.1 repaired the store and
   the plugin's worker handling but left `coll.upsert()` in place.
   Every hourly brain-sync re-ingest of an already-indexed session
   chunk wrote exactly the queue row type whose replay deadlocks
   hnswlib (#9). Once one consumer deadlocked on replay, consumption
   stopped entirely while the sync kept adding rows for 7 days.
2. **No lifecycle discipline for MCP servers.** Hermes spawns one
   server per connection over ssh; dead transports left orphaned
   pythons parented to init, holding the store open. Nothing reaped
   them and nothing noticed.
3. **Embedder fallback fed the failure.** With LM Studio briefly
   unreachable, provider selection fell through from the pinned
   `lmstudio` to the 384-dim local provider; its vectors were rejected
   against the 768-dim collection ("Embedding dimension 384 does not
   match collection dimensionality 768; falling back" in mcp.log),
   so ingests failed under the write lock instead of erroring cleanly
   at selection time.

**Store repair (2026-12-05, before the code fixes):** DB backed up
(`data/chroma.sqlite3.bak-2026-12-05`), the 8 wedged servers killed by
pid, queue rows deleted — embeddings table untouched (29,261 chunks
verified before and after). `brain_stats` via the real MCP path
(probe-mcp-stats.py) answered in ~3s: 29,261 chunks (episodic 21,476 /
semantic 4,974 / procedural 2,809 / working 2), 3,977 graph entities,
6 blocks; queue stayed 0 afterwards. `duckbot-brain-backup.service`
(failed since 2026-11-29, same wedge) reset + ran clean.

**Durable fix (v0.19.2):**
- `ChromaBackend.add_chunks` and the `cli compact` rewrite are
  **delete-then-add, never upsert** — the queue rows they write replay
  safely, so re-ingests can no longer poison the queue.
- `auto_detect_provider` **fails closed** on an explicit
  `DUCKBOT_EMBEDDING=lmstudio` pin (REST self-load attempt, then a loud
  `EmbeddingError`); the auto chain's 384-dim local last resort is
  opt-in only (`DUCKBOT_ALLOW_LOCAL_FALLBACK=1`).
- The MCP launcher **reaps orphaned sibling servers** (PPID 1) before
  starting; live connections are untouched.
- **Queue health is monitored**: `ChromaBackend.queue_health()`,
  startup WARNING/ERROR past `DUCKBOT_QUEUE_WARN`/`DUCKBOT_QUEUE_MAX`,
  `queue_depth` in backend stats, `scripts/queue-check.py`, and a
  circuit breaker in the brain-sync wrapper that aborts the hourly
  sync when the queue is wedged instead of feeding it.

**GUARD (unchanged, now enforced by code):** if brain calls hang
again, check `embeddings_queue` FIRST (`scripts/queue-check.py`) —
but with delete-then-add writes, a growing queue now means a
consumption stall to investigate, not a poisoned row to clear.

**Known remaining test debt (pre-existing, not v0.19.2):**
`tests/test_rerank_e2e.py` (2 tests) and
`tests/test_skip_superseded.py` (1 test) fail against the live
29k-chunk store — they seed marker facts and expect top-3/top-10
placement ("CI runs against a quiet bank" per the test itself). The
supersede *filter* works (the chunk is absent from recall results);
only the `superseded_filtered` counter assertion misses because the
chunk never reaches the filter stage. These tests also write junk
chunks into the production brain on every run. Making them use an
isolated store is the proper fix — left open deliberately.

## 11. Write-log seq desync — writes silently discarded after queue clear (FIXED in v0.19.3, 2026-12-05)

**Symptom.** `brain_remember` returns `stored: true` with a chunk_id, but
the chunk is in no table of the store and is not recallable from any
other process; `forget` reports success and the chunk remains. Reads of
existing data are completely unaffected, which masked the bug — the
brain looks healthy on every read-only check.

**Two-stage cause.**
1. The #9/#10 hnsw replay deadlock left new writes stuck in
   `embeddings_queue` (queued, never applied, never recallable).
2. The 2026-12-05 repair cleared the queue by deleting all 1,421 rows.
   Chroma 0.5.23's `embeddings_queue.seq_id` is a plain
   `INTEGER PRIMARY KEY` (a SQLite rowid, no AUTOINCREMENT): on an
   emptied table the next insert reuses seq_id 1, while the segment
   high-water marks in `max_seq_id` sat at ~96k–110k. Segments treat a
   record whose seq is at or below their offset as already-consumed,
   and `purge_log` then deletes it. Every post-clear write was
   accepted, skipped, and purged — no error at any layer, including
   `coll.add()` itself (verified with a raw PersistentClient probe:
   add returns, count never moves; the same code against a fresh
   store works).

**Diagnosis path (for the next incident).** Two-session MCP test
(write in session A, recall in session B) → direct sqlite (chunk
absent from `embeddings`, `embedding_metadata`, and the queue) →
raw chroma probe isolating the store from all repo code → fresh-store
control proving the install healthy → chroma source
(`db/mixins/embeddings_queue.py`: rowid seq assignment, `_backfill`,
`purge_log`). Note: segment offsets cannot simply be zeroed — a 0
offset is falsy in `subscribe()`'s range validation and crashes
segment load when the queue is empty (`_next_seq_id()` on an empty
table). Offsets must stay positive and below the next write seq.

**Repair (2026-12-05 ~14:15 ET).** Store backed up first
(`data/chroma.sqlite3.bak-2026-12-05-seqfix`). Segment offsets
restored to their exact pre-incident values (max 110,533, matching
the backup's queue high-water). Four sentinel rows planted at seq
110,534–110,537 — one DELETE of a nonexistent id per collection
topic — so the next real write (seq 110,538) exceeds every offset,
and the queue's rowid frontier can never collapse while a sentinel
or any applied row remains.

**Acceptance.** Raw add/get/delete round-trip moves the count and
persists; three-session MCP test — remember in A, recall finds the
marker in fresh session B (total 29,262), forget in fresh session C
removes it (total 29,261); full suite 967 passed.

**Data-loss accounting.** Writes attempted between the queue clear
(~11:00 ET) and this repair (~14:15 ET) were discarded by the bug and
are not recoverable from the store — they were never written. The jam
rows deleted in the clear were stuck UPDATE replays of chunks whose
originals remain in the store.

**NEVER rule.** Never delete `embeddings_queue` rows manually without
re-aligning `max_seq_id` afterwards (offsets back to at/below the
queue's max seq, or sentinel rows planted above the max offset). Any
manual queue surgery is followed immediately by a cross-process
write round-trip test.

**Guard (v0.19.3).** `queue_health()` now also reports
`queue_max_seq`, `max_segment_offset`, and `seq_desync`;
`_check_queue_health()` logs an ERROR at startup on desync, and
`scripts/queue-check.py` exits 1 with a DESYNC line (its wedged-queue
advice now includes the re-alignment step).

**Follow-up (2026-12-05 afternoon).** Hermes-side verification
passed: Hermes re-saved its fleet schedule-policy document
(discarded during the window above) and the new chunks are present
in the store — totals moved 29,261 -> 29,263 across its marker and
document writes. Separately, the three live-store e2e failures left
open under #10 now pass (targeted rerun: 6 passed, 1 skipped); they
were downstream symptoms of this desync — the tests wrote chunks
and read back a store that was silently discarding the writes.

## 12. Embedding model unloaded in LM Studio — brain embeds fail closed (OPERATIONAL, 2026-12-05)

At ~14:38 ET on 2026-12-05, `text-embedding-nomic-embed-text-v1.5`
was found completely unloaded in LM Studio (absent from `lms ps`) —
most likely evicted under Mac memory pressure (PhysMem 111G used at
the time). With no embedder answering, brain writes/recalls that
need embeddings fail closed — the v0.19.2 pinned-embedder behavior
working as designed (loud failure, no silent 384-dim fallback).

**Fix.** Reload via the REST API (parameter-free load):
`POST http://127.0.0.1:1234/api/v1/models/load` with
`{"model": "text-embedding-nomic-embed-text-v1.5"}` — loaded in
~2 s; verified from Robin through the tunnel with a live
`/v1/embeddings` call (768 dims).

**Field rule.** If brain calls start failing on the embedder, check
`lms ps` on the Mac before suspecting the store — an evicted
embedder presents as a brain outage.

## 13. GitHub Actions CI red on all matrix jobs (FIXED in v0.20.1/v0.20.2/v0.20.3/v0.20.4, 2026-12-05)

The CI workflow (`.github/workflows/ci.yml`, pytest on Python
3.11/3.12 x ubuntu/windows/macos) failed on every push from
v0.19.1 (run #257) through v0.20.0, while the same suite passed on
Robin. Reproduced in a clean environment (fresh clone + venv, no
LM Studio): **38 failed / 925 passed**. Four root causes:

1. **Live tests ran in CI.** test_e2e_all_tools, test_rerank_e2e,
   test_skip_superseded and one test in test_mcp_tools_extension
   drive the real brain and need a live embedding provider; with
   none configured they failed with EmbeddingError (or, for
   brain_doctor, an order-dependent transformers import error).
   The project's own convention is that CI skips LM Studio tests.
   Fix: a per-module reachability probe (one real embed call via
   `get_default_provider()`) gating those tests with skipif — they
   still run in full wherever a provider is up.
2. **The shared embed client trusted the host's proxy env.**
   `_get_http_client()` built `httpx.AsyncClient` with the default
   `trust_env=True`; httpx parses `no_proxy` at construction and
   raises `InvalidURL` on hosts whose no_proxy carries a bare IPv6
   entry (`::1`) — 7 failures in test_v0_11_2_hotfix. The client
   only ever talks to the local LM Studio endpoint, so it now
   passes `trust_env=False` (product fix in src/embeddings.py).
3. **Tests hardcoded the checkout `.venv`.** CI installs into the
   runner Python and never creates `.venv`. test_duckbot_ask's
   `_python()` now returns `sys.executable`; the wrapper-script
   tests (which exercise the shipped wrappers' own .venv contract)
   skip when no .venv exists, as does the duck-memory launcher
   test — which also used `pytest.skip` without importing pytest
   (a NameError that only fired off Robin, where .venv exists).
4. **Argument validation depended on the embedder.**
   `Brain.supersede(old_chunk_id="")` initialized Memory (and the
   embedder) before validating, so the clean-error contract only
   held where a provider was up. The facade now validates first
   and returns the error dict in every environment.

Clean-environment result after the fix: **926 passed, 45 skipped,
0 failed**, twice in a row. Robin (live embedder): 968 passed with
only the two pre-existing #10 live-store failures remaining. The
e2e module now skips wholesale in CI rather than per-test: its
dispatch-routing value is preserved on developer machines, and the
per-test failure set proved order-dependent (brain_doctor), which
is what made the runs flaky rather than informative.

Second act (v0.20.2): the v0.20.1 run went green on both ubuntu
legs but stayed red on macOS and Windows, for two platform causes
the Linux repro could not see:

5. **The Windows legs never ran pytest at all.** The secret-scan
   step branched on RUNNER_OS in bash syntax; the Windows default
   shell is PowerShell, which cannot parse it — the step died in
   ~1s and pytest was skipped. CI now runs the one bash scanner on
   every platform (`shell: bash`; Git Bash ships on the Windows
   runners). The .ps1 port remains for local Windows hooks.
6. **The daemon tests could not bind on macOS.** AF_UNIX paths
   cap at ~104 chars on macOS (108 on Linux) and pytest's tmp_path
   there is longer than that, so the daemon fixture's sockets
   never appeared. The fixture now uses a short mkdtemp dir for
   the socket directory and captures the daemon's log, surfacing
   its tail when startup fails (stderr was /dev/null, which is
   why the failure was a bare timeout). Reproduced and verified
   on a real Mac: 930 passed, 41 skipped, 0 failed.

7. **The Windows legs then failed inside pytest itself**
   (v0.20.3). Reproduced per-file on a real Windows machine
   (Batman) against the v0.20.2 tree: ~70 failures in four
   families. (a) Two genuine product bugs: `src.cli --help`
   crashed with UnicodeEncodeError — argparse prints help to
   a cp1252 console and the text carries non-cp1252
   characters; the CLI now reconfigures stdio to UTF-8 at
   entry. And `_lmstudio_selfheal` awaited `lms load` with
   no timeout — that CLI can hang indefinitely (interactive
   picker, unresponsive server), wedging provider selection
   and freezing the test suite at 93%; the wait is now
   bounded at 30 s with a kill on timeout. (b) Tests read
   repo files with the platform-default encoding — cp1252 on
   Windows — and died with UnicodeDecodeError on UTF-8
   punctuation in scripts and sources; all 35 read sites in
   the suite now pass encoding="utf-8" explicitly.
   (c) POSIX-only tests ran on Windows: the e2e helper armed
   `signal.SIGALRM` unconditionally, the bash secret-scan
   tests shelled out to a bash that is not on PATH (the .ps1
   is the Windows scanner; CI's workflow step runs the .sh
   via Git Bash), the daemon tests waited for sockets from a
   POSIX-only component, and exec-bit / `bash -n` assertions
   have no Windows meaning — each is now gated to the
   platforms it tests, in the suite's existing skip style.
   (d) Two live-test gates keyed only on embedder
   reachability, so on a dev machine with LM Studio up but a
   fresh clone's empty store they ran and failed on zero
   results; the gates now also require a populated store.
   In CI proper (no embedder) both already skipped.
8. **One read site survived the sweep** (v0.20.4). The
   v0.20.3 pass pinned `.read_text()` call sites; a single
   bare `open(...).read()` in test_bugfixes (reading
   src/mcp_server.py to pin the brain_sync loop fix) kept
   the default encoding and failed the same way on the
   real-Windows verification run (929 passed, 1 failed).
   Pinned to UTF-8; a follow-up scan confirms no other
   text-mode bare opens remain in tests or src (the rest
   are binary-mode or devnull).

## 14. Split-brain: two live stores, queue applied unreliably under concurrent openers (FIXED, 2026-12-05)

The v0.19.3 acceptance passed, but Hermes' independent verification
the same afternoon proved the brain still broken from its side: a
marker it wrote returned `stored: true` and recalled in-session, yet
a fresh session could not recall it, and the chunk existed only as
`embeddings_queue` rows. Juno's re-check confirmed the core finding:
848 queue rows sat undrained on Robin while segment `max_seq_id`
offsets disagreed with each other — v0.19.3 had stopped the silent
purge (writes were durable in the queue), but the apply step
(queue → searchable segments) only worked intermittently.

**Root cause, two layers.**

1. **Concurrent openers.** Chroma 0.5.23's queue consumption is not
   reliable when many processes open the same store: every MCP
   session, worker, sync job and probe was its own opener, and the
   vector segments chronically lagged the metadata segments —
   metadata reads (counts, verbatim get) saw new writes while
   semantic recall did not.
2. **Split-brain.** When the brain moved to Robin (2026-11-04), the
   Hermes memory-provider plugin on the Mac was never re-pointed:
   its bridge worker kept opening a Mac-local copy of the store.
   The two stores shared segment UUIDs (one was a copy of the
   other) but diverged for a month: 29,209 chunk ids in common,
   248 Mac-only, 50 Robin-only. Hermes' provider reads/writes went
   to the Mac copy; its MCP tools went to Robin. The Mac copy's
   HNSW vector segments were corrupt by the end
   (`IndexError` in `local_persistent_hnsw.get_vectors` on any
   embeddings read) — the metadata segment stayed readable.

**Fix (v0.20.0): single-writer daemon.** `src/brain_daemon.py` is a
resident process (systemd user service `duckbot-brain-daemon`) that
spawns exactly ONE `src.mcp_server` child as the store's only
opener. MCP clients reach it through `scripts/duckbot-memory-mcp.sh`,
which pumps stdio to the daemon's unix socket (`data/brain.sock`);
worker-protocol clients (the Hermes plugin bridge) reach the same
child over `data/brain-worker.sock`, with the daemon translating
worker ops to MCP tool calls. Off-Robin, the launcher and
`src/brain_worker.py` bridge over ssh to Robin's daemon
(`DUCKBOT_BRAIN_DAEMON_SSH` in the Mac checkout's `.env`) and open
no local store. Batch jobs that must open the store directly
(sync/nightly/decay/fsrs/backup wrappers) stop the daemon first and
restart it on exit.

**Merge.** The Mac store was exported text-only
(`scripts/mac_store_export.py` — documents + metadatas via the
metadata segment; its vector segments were unreadable) and imported
into Robin (`scripts/import_chunks.py`), re-embedding the 248
Mac-only chunks with the pinned nomic embedder, ids and metadata
preserved: 218 episodic + 21 procedural + 9 semantic. Canonical
store: 29,259 → 29,507 chunks; graph backfilled (+86 entities,
4,065 total). The Mac store is retired in place as
`data/chroma-retired-2026-12-05`, a frozen backup. Pre-merge Robin
backup: `data/chroma-pre-v020-20261205`.

**Verified.** Rehearsed end-to-end on a full copy of the live store
(write → fresh-session recall across both protocols, concurrent
sessions, daemon restart persistence, exact counts), then in
production through the real launcher: baseline 29,259 → test write →
fresh-session recall → forget → exactly 29,259; post-merge the same
cycle at 29,507. Hermes verifies from its side (gateway restart +
in-app cross-chat marker test) as the final acceptance.

**Standing rules.** The brain has ONE canonical store (Robin) and
ONE opener (the daemon). Never run a second process against the
store while the daemon is up; never re-point a client at a local
copy. The queue rows still in the table are inert history under
single ownership — and the #11 rule stands: never delete queue rows
without re-aligning `max_seq_id`.

## 15. brain-sync still stops the daemon; queue purge watermark stalled (OPEN, 2026-12-05)

Two operational leftovers from the v0.20.0 cutover, found during
Hermes' acceptance verification (which PASSED in full: stats
29,505/4,065, a marker write committed in the applied tables in
86 ms, fresh-session recall rank-1 — see #14):

1. **The hourly brain-sync bounces the daemon.** The sync
   wrapper stops `duckbot-brain-daemon` so it can open the
   store as sole owner, then restarts it. The 2026-12-05 17:00
   bounce crashed the daemon's relay pump (coredump) and left
   Hermes' gateway holding dead transport — every native brain
   call hung the full 420 s until the gateway itself was
   restarted. The sync timer is DISABLED in production until
   the sync is redesigned to work through the daemon (worker
   protocol) instead of pausing it. General form of the
   hazard: after Robin-side brain processes restart, a
   long-lived client's existing connection wedges silently;
   the remedy is a fresh connection on the client side.
2. **The embeddings_queue never purges past seq 110,534.**
   Measured 2026-12-05 ~17:55: 1,441 rows retained
   (seq 110,534-112,973) while applied embeddings total
   29,513 and still growing — writes apply fine; the rows
   are consumed but not deleted. Per-segment acks show the
   shape: METADATA segments are current (112,914-112,973),
   VECTOR segments lag (episodic 112,135, procedural
   109,993, semantic 109,651, working 95,864 — the working
   tier holds 2 chunks and its vector segment rarely
   advances). The retention floor sits exactly at the
   v0.19.3 sentinel rows (#11): purge has not advanced
   since the seq surgery. Impact today is hygiene, not
   correctness — recall and stats are verified live, and
   the retained queue is what makes a daemon restart
   replay-safe. But it grows ~50 rows per active hour and
   it trips the sync's queue-depth check (1,000-row limit),
   the proximate reason the 17:00 sync aborted. Fix path,
   together with the sync redesign: a maintenance pass
   through the daemon (segment flush / compaction via the
   Brain API), verified by before/after counts — never by
   hand-editing queue rows; the #11 rule stands.
