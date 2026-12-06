# AL source and release model

This directory is the canonical, version-controlled AL source package in this
repository. The same layout can be moved to a standalone repository later.
`al/release-layout.json` lists the runtime files that are shipped for Codex and
Claude; tests, caches, and build output are excluded.

`alctl` resolves numeric `vMAJOR.MINOR.PATCH` Git tags to immutable commits,
checks the selected source tree, creates a content-addressed release cache, and
then installs through AL's existing distribution ownership and transaction
engine. An enrolled installation keeps its source repository and subdirectory;
updates cannot silently switch either one. Project installations keep an
`al.lock.json` recording their selected release and update policy.

The default ownership registry is `~/.local/state/al-distribution/registry`;
installer metadata lives in its `installer/` child. `AL_DISTRIBUTION_STATE`
and `--state-root PATH` each select the ownership registry root directly.
`--home` selects only the global installation target. Legacy records remain
visible without automatic enrollment or migration.

For a clean release, commit the reviewed source and create a numeric version tag
such as `v1.2.0`. The AL release workflow runs installer tests, both platform
runtime suites, and a runtime-layout audit for version tags or manual dispatch.
Tagged verification binds the tested clean checkout to the exact tag and CI
commit. Development verification reports its dirty state without a release
claim. The workflow verifies; it does not publish files or create a tag.
Installers may use a local repository or a credential-free HTTPS Git URL.

Historical v0.1.0–v0.1.24 payloads keep their source-audited required-resource
contracts; newer helpers do not retroactively invalidate their caches or rollback
targets. Current and unversioned workspace payloads still require the complete
current layout. When required resources change, extend the trusted historical
contracts for newly published versions. The installer tests compare every
published tag with its genuine layout; a release's own declaration cannot lower
the trusted minimum.

The checkout's CLI can be bootstrapped into an independent local snapshot with
`python3 al/alctl.py bootstrap`. This records development provenance and does
not install or replace the AL runtime. See [INSTALL.md](INSTALL.md) for
installation, updates, review/adoption, diagnostics, and recovery.

### Standalone advisory code facts

The protected managed launcher exposes:

```sh
alctl facts --repository REPOSITORY edges [PATH ...] [--commit REV]
alctl facts --repository REPOSITORY consumers TARGET [--commit REV] [--limit N]
```

It uses the installed shared analyser and returns bounded,
source/blob-bound facts without creating a run, pin, approval, or execution binding. It is
advisory data access; run-bound facts continue to use their existing run and native identity.
An explicit or native route refusal is never retried through this operator route.

Operator capture accepts ordinary owned Git repositories with supported metadata and
working-copy inputs. It refuses target object-store indirection, unsupported index forms,
conversions, selected symlinks/gitlinks, executable configuration, malformed metadata,
movement, and capacity excesses. Hooks, filters, fsmonitor, and target configuration are not
executed. Remote URLs are inert and no fetch is performed. Changes are limited to private
derived analysis storage under the managed AL state; target source, config, refs, real index,
and run state remain read-only.

Capture bounds include a 1 GiB cumulative selected-pack byte limit, separate 512 MiB limits
for selected-pack declared logical content and returned/hash-verified payload bytes, a
32 MiB output limit, and a 100-second total capture deadline. Declared logical content is
metadata for pack admission; it is not a bound on Git's internal decompression work or peak
memory. A refusal is explicit and does not emit a partial facts document.

## Verifying a change

Use one command to verify an AL change. Do not run plain `pytest` serially per host:

```sh
uv run python al/verify_changed.py                # fast tier for changes since merge-base with main, plus uncommitted and untracked files
uv run python al/verify_changed.py --base v0.1.30 # changes since another ref
uv run python al/verify_changed.py --path al/codex/skills/al/scripts/al_gates.py   # explicit files
uv run python al/verify_changed.py --list         # show the selection without running it
uv run python al/verify_changed.py --profile      # enable child runtime profiling for diagnosis
uv run python al/verify_changed.py --tier all     # also the affected slow tests
uv run python al/verify_changed.py --all --tier all   # every collected test, as a development run
```


`uv` needs a writable cache before Python starts. If that cache is denied, set
`UV_CACHE_DIR` to an owned writable cache directory. The verifier also needs write
access to its managed scratch namespace: `$HARNESS_HOME/managed-storage`, or
`~/.local/share/harness/managed-storage` by default. An initialization or allocation
permission refusal names that namespace and its stage. Retry through the host's reviewed execution
route with the required access, retaining existing results and owned-process
cleanup obligations.

### Test tiers

The **fast tier** is the default. Run it after every change. It contains the
affected test files that are not in the slow tier, plus the byte-parity,
consistency and docs guards of both hosts. A typical script change takes about
one minute. The worst case, every fast file of all three suites, took about
three minutes.

The **slow tier** contains the test files listed in `al/verification-tiers.json`
and the acceptance tier. These are end-to-end journeys, tests that build real
Git repositories or runtime pins, validator and launcher child processes, and
installer and release flows. Run these on demand when investigating the relevant flow. A file is slow when its mean measured test time exceeds 1 s. To
re-measure, run a complete development run and record its report:

```sh
uv run python al/verify_changed.py --all --tier all --report /tmp/al-all/report.json
uv run python al/verify_changed.py --record-tiers /tmp/al-all/report.json
```

New test files count as fast until they are recorded. Keep new end-to-end tests
in files that are already slow, or record the tiers again.

### Writing fast tests

See [TESTS.md](TESTS.md) for the cost of each slow file, the invariant map of the
regression batches and the rules below.

- **Timing diagnostics.** Every tier reports tests over 5 s and files over 60 s
  (setup + call + teardown), using the unchanged thresholds and named acceptance/exemption
  rules in `al/verification-budget.json`. Per-node durations, elapsed/profile output and
  `over_budget` remain in reports. Timing violations alone change neither functional PASS/FAIL
  nor release completeness; collection, outcomes, reconciliation, source stability, isolation,
  ownership and cleanup protections retain their existing behavior. Elapsed time is reported,
  never judged by ordinary verification. Performance acceptance is a separate measured task.

- Start from a prebuilt run instead of building one: a host test that requests the
  `run_state` fixture and calls `run_state("planned" | "implemented" | "finalizing" | "verified")`
  as its first action gets a private, byte-identical copy of an admitted run built once
  per process. Installer tests get the same for `launched`.
- Test a decision function directly; keep one public journey per outcome.
- Host-neutral tests (shared scripts through the `cli`, `state_file`, `launcher` and
  `run_state` adapters) live only in the Codex suite and are listed in
  `al/codex/skills/al/tests/single-run.json`; `test_single_run.py` checks that they never
  depend on host-specific code. Tests of host-specific scripts or host boundaries keep a
  copy in both suites.

It maps changed files to the test files that can observe them in `al/tests`
and both host suites. The mapping uses Python imports (including relative and
in-function imports), file names and module names quoted in source, and the
`scripts/al_<name>.py` to `tests/test_<name>.py` convention. `--depth N`
(default 1) also selects tests of modules that import a changed module, up to N
hops. A host change also runs the parity, consistency, resource and docs guards
of both hosts. Some changes fall back to complete suites: suite infrastructure
(a `conftest.py`, `al/verification_pytest.py`, `pyproject.toml`, `uv.lock`), a
deleted module, or an `al/` file that no test references. Changes outside `al/`
select no AL tests.

The selected files run through the release runner, `al/verification_runner.py`.
Each installer file, or group of at most `--split` tests (default 8) from one
host file, gets its own pytest process with private HOME, TMP, runtime and harness state. At most
`--workers` (default 8) processes run at once. A group rebuilds its session and
module fixtures, so a long file no longer bounds the run; `--split 0` keeps
whole files. Installer files always stay whole to reuse their per-process setup.
A file whose tests start from `run_state(...)` always stays in one process, so its
prebuilt run states are built once. Test files whose isolation review is out of date also run in
parallel. Pass `--strict-isolation` to use the release grouping and
serialization of `release_verify.py --full`. Selected acceptance-tier files
(the long end-to-end proofs) run too. The command prints the failing tests with their pytest failure output and log paths,
the pass/fail counts and one final `PASS` or `FAIL` line. As in release
verification, a skipped test counts as not passed; it is listed separately. It also writes a JSON
report outside the checkout. The elapsed time is printed but never judged.
For managed invocations, pass an explicit `--report` path outside both the checkout
and the managed child's private temporary allocation, for example
`--report /private/tmp/al-managed-check/report.json`. Do not place the retained
report under the child's `$TMPDIR`: owned scratch can be removed during settlement.
Collection failures embed a bounded, display-safe UTF-8 replacement-decoded excerpt
of the owned `collection.log` in parent output, including its suite, failure category,
location and truncation status. Missing or unreadable logs retain the original failure
with a bounded diagnostic. This preserves useful context after child scratch cleanup;
it does not change storage cleanup or turn an unavailable log into verification.
`--profile` forwards runtime profiling to the child processes and records the requested
setting in the development report. Profiling adds overhead; use it to locate costs, then
measure the stable candidate without instrumentation. It keeps cold execution, collection
reconciliation, source-stability checks, timing diagnostics and `release_claim: false` unchanged.
`--host codex|claude` limits a quick iteration to one host. Before you finish,
run both hosts.

Plugin release tags check the generated distribution with `scripts/build_plugin.py --check`
and verify the committed AL payload with `al/release_verify.py --check-release --source . --version TAG`.

The Claude and Codex suites both run, even where the shared scripts are
byte-identical. Every host test runs through its host's own `conftest.py` and
host-specific `al_state.py`, `al_store.py`, `al_start.py` and `al_models.py`
(the autouse runtime fixture patches `al_store`, and the `cli` fixture drives
`al_state`). A passing Codex run therefore does not prove the Claude behavior.
Some long shared-flow suites already exist in only one host, for example
`test_gate_reuse.py` and `test_runtime_batch13_*.py` in Codex.

Phase 3 adds the shared `al-execution-v1` semantic event contract and guarded
task/blocker commands to both packages. A harness execution requires the
installed package to expose this protocol and its role resources; an older
installation reports an explicit compatibility failure. Read-only capabilities
and event replay are available with `al_state.py integration capabilities` and
`integration events --after N --limit N`. See each package's
[`reference/execution-integration.md`](codex/skills/al/reference/execution-integration.md)
for task admission, agent reports, scoped decisions and recovery. Source edits
do not replace an active global or project installation; install a reviewed
candidate through the existing ownership-aware `alctl` workflow.


Read-only agents must never request background execution, detached/daemonized
commands or persistent services such as database proxies; unmet service
prerequisites go to the supervisor. Claude's Bash hook accepts background
metadata only when absent or literal false and retains its shell restrictions.
This does not contain arbitrary foreground executables spawning descendants or
hosts automatically backgrounding work. Codex role instructions and filesystem
sandboxing are not a universal process sandbox. No automatic process cleanup is
claimed; existing role permissions remain unchanged.

Every supported writer dispatch now uses `writer handoff --id ID --body-file BODY`
after writer admission and evidence-plan registration. It preserves the body and
appends concrete writer/run-bound ledger instructions, saving an immutable prompt
receipt before printing. Use its complete output for initial work, finalization,
rework and follow-ups. Generation does not execute checks, intercept every host
spawn, prevent every bare check or certify delivery. Regenerate when bindings
change. These changes apply after installing this release; existing pinned runs
retain their original runtime.

## Bounded rework recovery

New runs begin with two rework returns. Exhaustion after a needed further return
persists a read-only Architect reassessment; at most two automatic Architect
authorizations add two returns each, for six default returns total across review
corrections. A genuine review correction does not replenish rework credits, and
its independent six-correction limit remains in force. Decline, no useful route,
or the automatic cap records the bounded recovery outcome. That outcome does
not prohibit ordinary scoped implementation when requirements and authority
are valid. The runtime records implementation continuity without replenishing
credits or erasing the reassessment history.

The supervisor retrieves a pending packet with `rework-recovery packet`, submits
the approved Architect's closed response with `rework-recovery decide --file
FILE`, and handles explicit user continuation only with a bound
`rework-recovery continue --file FILE` request. Each distinct accepted user
request grants exactly two credits; replay returns its original receipt. These
commands govern the bounded recovery protocol, not a routine developer approval
for continuing implementation. Tooling and incomplete checks remain operational
issues or verification debt; only material specification or engineering choices
require a developer decision. Real permission, identity, ownership and secret
protections remain enforced. An updated
installation does not migrate older runs or change their immutable runtime
issuer; those runs retain their original command set and evidence.

## Controlled benchmark storage

`benchmark_verify.py` allocates each cohort's disposable source copy, private
home and pytest temporary files through managed verification storage. Reports,
logs, probes, source bindings and ownership journals remain outside disposable
allocations. The report's `storage_cleanup_path` points to a separate cleanup
receipt; report bytes remain stable when cleanup completes.

Successful tests alone do not authorize deletion. Failed runs, changed sources
and unproven descendant settlement retain their allocations. Group-only process
cleanup remains unproven for this purpose. Qualified settlement and durable
publication use the existing storage finalizer. These allocations make benchmark
scratch attributable; they do not adopt historical directories or the active
native build cache. The storage warning and admission free-space reserve are
not a live-operation quota.


### Historical Codex source proofs

For an unpinned Codex v1 run reviewed under the released historical Architect policy, retain the
`observation_digest` from the operator-verified `compatibility-readiness` receipt outside the target.
Supply it to the installed `alctl source-proof` with `--readiness-observation-digest DIGEST` alongside
the ordinary repository, platform, session and run arguments. Verify the digest from the operator's
independent record. Supply that same option to each workspace installer command (plan, apply and
verify) when installing from this historical run. The original issuer installation can then be removed while its verified retained
capture and evidence stay available. A missing or mismatched digest leaves the historical approval
unverified. Modern protected pins and current repository checks retain their ordinary validation.


On a macOS release host, set `AL_TEST_LINUX_IMAGE` to an exact local content ID from
`APPROVED_LINUX_INOTIFY_IMAGES` in `al/verification_plan.py` (arm64 Python 3.13, pytest 8.4.2 and Git). The release worker runs each Linux
inotify variant against that same source in a network-isolated container and requires a native
passing result. Native Linux hosts execute the inotify cases directly.
