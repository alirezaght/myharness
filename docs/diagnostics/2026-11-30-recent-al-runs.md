# Recent AL runs: completion audit, 2026-11-30

Read-only inspection of locally retained protected run bindings and their referenced
state files, supplemented by selected supervisor transcripts and existing issues.
No customer run, pin, receipt, failure, or process metadata was changed.

## Sample and limits

The seven-day sample contains 38 readable state files referenced by the global
registry or an installed plugin registry. It excludes deleted/unavailable state
files and is not a complete count of user tasks. The snapshot is retained locally
at `/private/tmp/myharness-recent-runs-20261130.json`.

| Sample | Approved | Stopped with blockers | Recorded RUNNING |
| --- | ---: | ---: | ---: |
| Application runs (18) | 3 | 0 | 15 |
| Benchmarks (20) | 11 | 8 | 1 |

Three of the 15 application runs had just started and continued adding baseline
evidence during inspection. They are not established stalls. The other 12 have
unfinished state; `RUNNING` alone does not prove a live or hung process. The review
probes deliberately stop on planted defects, so their blocker outcomes are not
completion failures.

## Confirmed causes

| Example | Evidence | Disposition |
| --- | --- | --- |
| `mcp-redis-20261130` | E16: INFRA, exit 130, interrupted, pid null, empty observed children, no reconciliation. Supervisor recorded SIGINT before child launch and no supported settlement route. | Existing [#209](https://github.com/alirezaght/myharness/issues/209); preserve cancellation and require authenticated cleanup proof. |
| `mcp-redis-20261130-recovery` | 54 base and 54 candidate checks, then a hook retry; review still unavailable after coverage refresh. All 54 executable definitions are unchanged, but 109 associations refer to the previous manifest and zero to the current one. | Existing [#210](https://github.com/alirezaght/myharness/issues/210); current completion blocker. |
| `al-midselect-20261127` | Supervisor transcript ends AL progress after `unclassified-runtime-consumer` for the new manifestless `tools/` package, despite passing focused evidence. Its report identifies the installed policy as 0.1.71. | Already reported in [#69](https://github.com/alirezaght/myharness/issues/69). That issue's closure explicitly excludes replay or approval of old pinned runs and generic authority from arbitrary manual checks. |
| `nolegacy-20261126` | R2 fresh saved, comparison refuses `historical finding changed source identity`; fresh resave, new review and correction then refused. | Exact original reproduction in [#105](https://github.com/alirezaght/myharness/issues/105). Its source repair does not automatically recover old immutable pins. |
| `dscreate-1795614132` | Supervisor explicitly stopped at the provider usage limit after comparing candidate and baseline failures; handoff listed lint, verification and review still outstanding. | Unfinished supervision; not established as a runtime hang. |

Other retained unfinished states include planning-only starts and rework runs.
Their status is not enough to establish another tooling defect. Completing those
application tasks or migrating their immutable runtimes is outside this audit.

## Current gate-refresh failure

The recovery run's manifest revision 2 is
`d960ffb36f20738c41994d0cc339bc9d492ae66ab79a831c974f1f9ce999a5b0`;
revision 3 is
`71260dd06d989fb7452e97bffecf0f0b4e9b127589acc6440077785ec41d63f2`.
There are 57 gates in each. Only the `scope` of the three non-executable gates
(`imports-unresolved`, `ci-8ab3fe1d509d`, `contracts`) differs; every executable
gate is byte-for-byte equal. State SHA-256 during this comparison was
`1e70346cfebb7915513ecca00d69d57a1ff058182114dd98b90d6bad3e45ab7e`;
the read-only inspection verified unchanged state bytes afterward.

The source explains the lost readiness:

- `al_gates._discover` admits a settled rediscovery through `_save_manifest`.
- `_save_manifest` appends the new manifest without carrying old associations.
- `al_gates` selects runs by the current manifest hash.
- `al_gate_reuse.execution_key` binds both manifest hash and revision. Its reuse
  validator requires the current manifest, so ordinary invocation-local reuse
  cannot bridge this refresh.
- `al_gate_refresh._carry` is a separate automatic-refresh route. It only carries
  eligible base associations and deliberately excludes reused/associated
  executions; it is not a general candidate revalidation mechanism.

The earlier cost is also real: 63 of the 109 historical gate entries are INFRA,
including repeated setup qualification refusals; the first hook attempt timed
out at 300 seconds and the supported scoped retry passed. Retain all of these
results. A repair needs explicit revalidation of unchanged execution dependencies
and provenance, not removal of manifest identity from existing reuse guards.

## Inbox and light-report repair in this change

The v0.1.89 Architect dispatch removed `--session` but retained `--existing-run`,
which the managed launcher rejects without an explicit session. Read-only roles
now receive the ordinary native-conversation launcher form, with neither option.
Writer commands retain their explicit contained form. A disposable real launcher
test executes the exact issued shell/heredoc, reproduces the original failure,
and checks successful storage plus foreign-conversation and duplicate refusals.
It also checks that protected binding and initialization bytes stay unchanged.
This is launcher/inbox integration evidence; live Claude execution is separate.

Light dispatches now include binding fields and the packet hash in a report
skeleton, exact criteria and valid evidence IDs, and the actual validation rules.
Criteria may use full text or an unambiguous leading ID. Historical finding source
identity remains exact, malformed values receive controlled refusals, and evidence
validity is still checked by the existing traceability validator. Independent
review found and prompted corrections to the original draft's source aliasing,
malformed-input handling, ambiguous guidance, and repeated ledger enumeration.

The draft's negative test initially omitted a criterion entirely, so it hit the
missing-link check before the quotation check it claimed to test. The corrected
case retains every criterion link but quotes unrelated specification text. The
original failure logs and the earlier fast run on changing source are retained;
they do not establish final-source verification or a performance improvement.
