# ADR 0008: Live folder sync

Status: accepted

## Decisions

**One scan function, two callers.** `index_folder(root, store, config, embedder, only=None)` is the
only code that changes the index. A full scan, `docs-index index`, and a scan of just the paths the
watcher noticed all go through it, so there is one set of rules and one set of tests. With `only`,
the paths are files or folders; what the index holds under them but the disk does not is removed,
and paths that escape the folder are ignored.

**Cheap change detection first.** A file whose size and mtime equal the stored values, whose
document is `ready`, is not opened at all. Otherwise its SHA-256 is computed: the same hash with a
new mtime only updates the stamp. This is trusted only when two things hold. (1) The *scan
signature* matches the one saved by the last full scan: it hashes the chunk settings, the embedding
model and the stat (name, size, mtime) of every file under `includes/`, so changing any of them
reads and re-checks everything, because their effect is not visible in a page's own stat. (2) The
file's mtime is more than 2 seconds older than the scan (git's "racily clean" rule), so an edit
that keeps the same size inside one coarse clock tick is still caught. Measured on the 155-page
corpus: a repeated scan takes 0.5 s of which almost all is Python start-up, reads no file bytes and
writes nothing (the unit test counts both). The old behaviour hashed every file every time. The
limit of the stat check is a same-size edit that also preserves the mtime on a file older than two
seconds (a tool that resets timestamps); `docs-index index` with a changed setting, or deleting
the `scan_signature` meta row, forces a full re-hash.

**Renames keep their chunks and vectors.** A new file whose bytes, document type and inputs hash
equal those of a document that vanished in the same run is a rename: one transaction updates the
path and re-derives each chunk id, then copies each vector under its new id. Chunk ids contain the
path; keeping the old ones would make a later file created at the old path with the same text
collide with them (a test covers this). vec0 refuses to update a primary key, hence the copy.
Identical files pair one to one. A rename plus an edit is a delete plus a new file; the embedding
cache makes that cheap too.

**Embedding reuse is by text hash.** `CachedEmbedder` keys vectors by the hash of the embedded
text (heading path and chunk text) and the model, so editing one section of a page embeds only its
changed chunks. A test counts calls to the embedder: one edited section, one new embedding. The
cache is keyed by text rather than by chunk id because the heading path is part of the embedded
text; a renamed heading changes the vector but not the chunk id.

**A watcher that only takes notes.** `watchdog` events call `Syncer.submit`, which resolves the
path, drops anything outside the folder, temp or editor files (`~$*`, `.#*`, `*.swp`, `*.tmp`,
`*.part`, `*.crdownload`, `.DS_Store`, `4913`, `*~`), and unsupported extensions, then records the
path and pushes the due time of every waiting path to `debounce` (default 1 s) after this event:
the debounce is a quiet period for the whole burst, capped at 10 s. Per-path timers failed on Linux
CI: inotify delivers a rename's two paths a few microseconds apart, the worker woke between them,
and the rename was indexed as a delete plus a new file (a test that staggers the two submits
reproduces it). Nothing else happens on the
observer thread. The worker thread owns the SQLite connection and the embedder wrapper, so there is
exactly one writer; the MCP server reads through short read-only connections (WAL, so readers and
the writer do not block each other). Events under `includes/` or for `.docsindexignore` request a
full scan, since they change how other files are indexed.

**Wait until the file is still.** A due path is stat-ed; if its size or mtime changed since the
last look, it is looked at again after `stable_interval` (0.5 s), up to 60 s. The whole due batch
is held until none of its files is still changing, so a rename (one path vanishing, another
appearing) is indexed in one run and seen as a rename. A copy in progress is therefore indexed once,
when finished (a test writes a file slowly and asserts a single indexing run).

**Failures are data, not events.** A file that fails to parse is stored as `failed` with the
reason, and is retried up to 3 more times with backoff in case it was caught half-written; the
timed scan retries it later anyway. A batch that raises (a locked database, a vanished disk) is
retried with exponential backoff (1 s doubling, up to 5 attempts), then left to the next full
scan. Any exception in the worker is logged and shown as `last_error` in `index_status`; none
stops the loop.

**Reconciliation and polling.** A full scan runs at start and every 10 minutes (`--scan-interval`)
and finds anything an event missed, including changes made while the program was off. `--poll
[SECONDS]` starts no observer and scans every SECONDS (default 15) for network and cloud-synced
folders where events do not arrive; because unchanged files are skipped on their stat, that is a
walk of the tree plus a stat per file. Each full scan stores `last_scan_at` in the `meta` table
(one tiny write per scan; the scan itself writes nothing when nothing changed).

**Commands.** `docs-index watch <folder>` is a standalone indexer-and-watcher. `docs-index serve
--watch` runs the same `Syncer` in a daemon thread next to the MCP server, sharing one lazily loaded
embedding model; `serve --watch --root DIR` can even start from an empty database. The tool
`index_status` gains a `sync` block: watching, mode, queue length, initial scan done, last scan
time, last error. The queue length is in memory, so only the process that owns the watcher knows
it; a server reading an index kept by a separate `watch` process shows the scan time from the
database and `watching: false`.

**Crash safety is the per-document transaction.** The chunks and vectors of one document are
written in one `BEGIN IMMEDIATE` transaction and the embedding happens before it opens. A test
starts a subprocess that calls `os._exit` after the chunk rows and the first vector are inserted;
after the kill the document is absent (new file) or still the complete old version (edit), no
orphan vectors exist, and a restart indexes it normally.

## Consequences

- Save to searchable is about 1.5 s for add, edit and rename and 1.0 s for delete with the default
  settings (`scripts/measure_sync_latency.py`, real embedding model); debounce 1.0 s and stability
  0.5 s account for nearly all of it. Lower them for faster feedback, raise them for slow disks.
- Atomic-save editors (write a temp name, rename over the original) work: the temp name is ignored
  and the rename event is for the real name.
- Events are best effort by design; correctness rests on the periodic scan, not on every event
  arriving. Inotify queue overflow or a cloud drive that rewrites files silently are covered by it.
- Two processes writing the same database (a `watch` and an `index`) are safe but serialise on the
  write lock (5 s busy timeout, then the batch is retried); run one.
- A change to chunk settings or the embedding model makes the next scan re-read and re-index every
  file, as before.
