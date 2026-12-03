# Refresh measurements and retention

Refresh diagnostics are additive to `RefreshResult` and the JSON returned by
`harness knowledge refresh`. Settlement reports the sum of work over **all** rounds,
with final pending-source and coverage counts, round statuses, history counts and
SQLite space before/after. The remaining-time estimate is `null`: pending file sizes,
extractor costs and unresolved sources do not support a reliable estimate.

## Reproduce the public sample

```sh
uv run python -m scripts.knowledge_evaluation.refresh_profile /absolute/new/output-directory
```

The output directory must not exist. The script materializes the same public source
revision `c112257b1c14bf42709ec819318066503a51de2d` used by the independent baseline,
commits an owned fixture, then measures cold, unchanged warm, one Python file edit and
`pyproject.toml` edit on that corpus. It uses public refresh settlement and query seams,
SQLite and real filesystem/Git operations. It never executes the target's code.
There are 110 tracked fixture members and 102 eligible indexed sources. The separately
proved sensitive-source refusal for `harness/knowledge/sources.py` is preserved by
excluding that file from this indexable sample. This exclusion is not a reader bypass.

The profile explicitly disables AL facts to match the standalone baseline's text/symbol
path. It does not measure installed facts, resident watcher performance, the reported
15,340-file monorepo or report-rendering costs. Native operator-facts tests remain a
separate verification obligation.

The [machine-readable measurement projection](refresh-profile-20261203.json) retains
baseline observations, three paired wall-time samples and final diagnostics. It also
records paths and SHA-256 hashes of the complete raw measurements, including DBSTAT
allocation for each table/index. `results.json` in a new output directory reproduces
that full data. DBSTAT is optional; unsupported SQLite builds report it unavailable.

## Observed work, 2026-12-03

The final diagnostic profile reports the following. Read bytes are successful source
bytes returned to refresh; failed source reads are explicitly unmeasured. Read attempts
and failures are reported separately. Revalidation reads are additional source I/O.

| Scenario | Refresh seconds | Inventory files / bytes | Revalidation files / bytes | Extracted / reused | Snapshots / versions | Pinned bundles |
|---|---:|---:|---:|---:|---:|---:|
| Cold | 0.395 | 102 / 1,087,171 | 102 / 1,087,171 | 102 / 0 | 1 / 102 | 0 |
| Warm | 0.181 | 102 / 1,087,171 | 0 / 0 | 0 / 102 | 1 / 102 | 0 |
| One-file edit | 0.192 | 102 / 1,087,212 | 1 / 6,617 | 1 / 101 | 2 / 103 | 0 |
| Configuration edit | 0.188 | 102 / 1,087,248 | 1 / 1,439 | 1 / 101 | 3 / 104 | 0 |

| Scenario | Scan seconds | Read/hash wall seconds | SHA-256 seconds (inside read/hash) | Extraction/cache decode seconds | Revalidation seconds | Prepare / publish seconds |
|---|---:|---:|---:|---:|---:|---:|
| Cold | 0.056 | 0.073 | 0.023 | 0.110 | 0.119 | 0.007 / 0.028 |
| Warm | 0.054 | 0.069 | 0.030 | 0.0001 | 0.056 | 0 / 0 |
| One-file edit | 0.053 | 0.069 | 0.010 | 0.002 | 0.061 | 0.001 / 0.004 |
| Configuration edit | 0.055 | 0.070 | 0.024 | 0.0002 | 0.057 | 0.001 / 0.003 |

Read/hash includes concurrent confined reads, classification and SHA-256; these are
nested measurements, not additive CPU totals. Revalidation includes the second Git
inventory and content/stat checks. The independent wrapper's summed threaded read time
can exceed wall time. Query cost is measured separately after each refresh; it also
creates retained bundles and receipts, so its storage must be charged separately.

Three independently paired base/candidate samples had median refresh seconds:

| Scenario | Base median | Candidate median |
|---|---:|---:|
| Cold | 0.488 | 0.420 |
| Warm | 0.286 | 0.196 |
| One-file edit | 0.267 | 0.233 |
| Configuration edit | 0.253 | 0.222 |

Concurrent machine activity varied substantially; the first pair was slower for the
candidate in three scenarios. These are observations, not a portable speed guarantee
or a newly imposed performance target. A deterministic 807-source regression separately
measures at most seven cache/purge lookup statements on warm refresh, replacing two
lookups per source. Reads use project-scoped cache keys and 400-version batches;
publication still rechecks purges and policy/snapshot authority under the transaction.

## Reconciliation and source authority

Every round still inventories and hashes eligible sources. This reconciles missed
watcher events, process restart, rename, deletion, revision/worktree movement and file
configuration edits without assuming an authenticated watcher cursor. The existing
AL facts/cache boundary remains authoritative. No competing cache or watcher was added.
Per-file AL edges depend on path and bytes; the versioned extractor identity controls
parser invalidation. Manifest text extraction explicitly reports no dependency analysis.
Configuration edits update their own facts; this is not a claim of fully incremental,
configuration-aware dependency analysis.

Unchanged source extraction is reused, including old content restored at the same path.
Source changes get different versions; current query citations are revalidated against
current bytes. Historical snapshots retain their historical identities. Sensitive,
unreadable, unstable or deferred sources remain withheld or unknown. A source race with
no other changed valid source leaves an incomplete attempt and preserves the active
snapshot. Publication failures roll back graph changes and preserve failure history.

## Storage and bounded retention

The final profile's logical database sizes immediately after refresh were 3,739,648;
3,772,416; 3,940,352; and 4,136,960 bytes. The warm invocation's growth was zero: its
larger starting size includes the preceding query. The subsequent query allocations
are reported separately. All four samples had zero reusable SQLite freelist bytes.
After the last query, DBSTAT allocated 1,376,256 bytes to graph/extraction structures,
618,496 to FTS search structures, 442,368 to snapshot structures, 167,936 to source
structures, 163,840 to bundles/query cache, and 1,417,216 to other database structures.
These are allocated page totals, including indexes, not live payload sizes.

Space diagnostics distinguish logical allocated pages, freelist pages available for
reuse, physical main-file bytes and WAL bytes. WAL can duplicate main pages; these
numbers are not an estimate of reclaimable disk space. No storage reduction or VACUUM
compaction is claimed by this change.

`harness knowledge retain` keeps the existing 30-day cutoff and 1..500-bundle batch
limit. It expires only eligible unpinned payloads and their query cache entries. Results
now report eligible work remaining, remaining payload bytes, protected bundle counts
and bytes, retained snapshots/versions and physical/reusable space. All graph history,
active snapshots and pinned review/execution evidence remain retained. Pins can exceed
the retention window indefinitely; metadata/history growth remains an explicit cost.
A regression exercises two bounded expiry batches, retained pinned explanation,
historical snapshot memberships, the active pointer and reopened SQLite persistence.
