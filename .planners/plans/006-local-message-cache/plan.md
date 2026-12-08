---
id: 6
slug: local-message-cache
status: draft
branch:
created: 2026-12-08T01:14:58-08:00
concluded:
pr:
---

# Read the archived messages from a local cache when the archive is on a slow mount

## Plan

### Goal

Make `store.load_messages` cost about the same wherever the archive is kept.
`archive_dir` may point at a folder on a cloud-synced or network mount, so
the archive is shared between machines and stays out of git. There,
`load_messages` opens one small JSON file for each message, and the mount
charges for each open: an archive of a few thousand messages takes over a
minute to read, where the same files on a local disk take under a second. A
consumer that loads the archive once in a process still pays that minute in
every process, and a workflow of several short commands pays it several
times.

The messages tier is immutable: a file is written once and never changed
(`_write_once`), and `replace_message` is the one deliberate exception. That
makes a local copy safe to keep, because a cached message is stale only when
its file was replaced, and that is detectable from the listing alone.

### Decisions

1. **The cache is a local, derived copy, never the record.** It lives outside
   the archive, under the user's cache directory (`platformdirs`, or
   `XDG_CACHE_HOME` with a fallback), keyed by the resolved `archive_dir`, so
   two archives on one machine do not share it. It is never committed, never
   written into the archive, and deleting it loses nothing.
2. **One listing decides what is fresh.** A load lists `messages/` once
   (name, size, modified time), which is one call on the mount and not one
   per file. A file whose name, size, and time match the cache's manifest is
   read from the cache. A new or changed file is read from the archive and
   added. A file that is gone is dropped from the cache. The whole archive is
   read from the mount only on the first load.
3. **`replace_message` and `save_message` update the cache as they write**,
   so the process that wrote a message does not find it stale. A write that
   cannot update the cache (the directory is read-only) still succeeds: the
   next load reads that file from the archive.
4. **The cache is one file, not a second tree.** A single file (JSON Lines,
   or SQLite if measurements favor it) with the manifest beside it, written
   through a temporary file and a rename, so a process that is killed midway
   leaves the old cache and not half of a new one. Two processes may load at
   once: each writes its own complete copy and the last rename wins.
5. **On by default only where it helps.** The cache is used when the archive
   resolves outside the working tree's filesystem, or when
   `[tool.outlooks] message_cache = true` asks for it, and `false` turns it
   off everywhere. `OUTLOOKS_NO_CACHE=1` turns it off for one command. With
   it off, `load_messages` reads as it does today.
6. **The public surface does not change.** `store.load_messages(root)` keeps
   its signature and its return value. Hits (`load_hits`) are JSON Lines
   files already, a handful of opens, and are left alone unless step 1 shows
   otherwise.

### Order

1. **Measure**, before any code: time `load_messages` and `load_hits` on a
   local disk and on a synced mount, with the files set to stay offline and
   not, for archives of a few hundred and a few thousand messages. Record
   the listing's cost separately from the opens, since decision 2 rests on
   the listing being cheap. Write the numbers in the Log. If the listing is
   itself slow, the manifest check moves to a single marker file the writers
   bump, and decision 2 is rewritten before step 2.
2. **The cache module** (`outlooks/cache.py`): where the cache lives, the
   manifest, load, and the atomic write, with tests on a temporary directory.
   No caller yet.
3. **`load_messages` through the cache**, with decision 5's switch, and the
   writers of decision 3. Tests: a first load fills the cache; a second
   load opens no message file (count the opens); a replaced message is read
   again; a deleted file leaves the result; a corrupt or truncated cache is
   discarded and rebuilt, never an error.
4. **`outlooks cache`**: `status` (where it is, how many messages, when it
   was last filled, whether it is in use for this archive) and `clear`.
5. **Docs**: the configuration key, the environment variable, and a note in
   the archive's description that the cache is derived and local.

### Risks

- **A stale message served as current.** Limited to a file replaced with the
  same size and modified time, which `replace_message` cannot produce in
  practice. The mitigation is the size and time check, and `outlooks cache
  clear` as the documented way out.
- **Message bodies in a second place.** The cache holds the same mail as the
  archive, on the local disk of a machine that could already read it. It is
  created with the user's own permissions only, and the docs say where it is
  so it can be excluded from a backup.
- **Modified times on a synced mount** can be coarse or rewritten by the
  sync client. Step 1 checks that they are stable across two listings before
  the design depends on them. If they are not, the manifest uses the name
  and size alone.

### Out of scope

- Caching the connector's responses, or anything read from the mailbox
  itself.
- A cache for consumers' own derived tables: a consumer that joins the
  archive to its own records keeps that work.
- Changing where the archive lives, or its file layout.
