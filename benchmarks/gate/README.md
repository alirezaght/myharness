# Benchmark gate (#303)

## Offline graph and detector comparison

Run these commands from the repository root with the same copy of `profile_core.py`
in each checkout. This exercise uses temporary Git repositories and makes no model calls.

```sh
export PYTHONHASHSEED=0
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
mkdir -p benchmarks/gate/runs/profile
uv run python benchmarks/gate/profile_core.py --exercise > benchmarks/gate/runs/profile/exercise.jsonl
for run in 1 2 3; do
  uv run python benchmarks/gate/profile_core.py --packages 300 > "benchmarks/gate/runs/profile/timing-$run.jsonl"
done
```

Compare the exercise output byte for byte. It covers route and import edits, repeated
names, language boundaries, exclusions, renames, deletions and duplicate candidates.
It hashes the complete edge tables, per-symbol test selection, both context packets
and detector results. Only the duplicate findings include their synthetic source paths.

On December 16, 2026 the exercise output matched for `f9799a20`, `f0774311` and the
working tree. The 900-file profile also produced identical edge and finding digests.
These are functional checks. Timing varies by machine and is never a CI threshold.

| Stage | v0.5.22 median | Updated median | Updated cache hits | Graphs retained | Updated peak RSS |
|---|---:|---:|---:|---:|---:|
| Cold | 156.4 ms | 140.3 ms | 0 | 1 | 39.0 MiB |
| Warm | 64.5 ms | 48.9 ms | 900 | 1 | 42.0 MiB |
| One-file correction | 76.0 ms | 63.3 ms | 899 | 2 | 42.3 MiB |
| Detector scan | 49.2 ms | 52.5 ms | — | 2 | — |

These are three local trials per version. RSS is the maximum process high-water mark
through each graph stage. The cold build shared 299 identical inputs and parsed 601.
On the no-candidate edit both versions used four subprocesses and one batch read across
all detectors. The duplicate detector itself read zero baseline blobs. A separate
`f9799a20` replay used 304 subprocesses and 301 batch reads before that optimization.
Keep the raw JSONL in the ignored `runs/` directory, separate from model benchmarks.

## Detector expectations

Each task with a reference fix or variants has an `expect.json`, keyed by patch name (`reference`
for the reference fix, the file stem for each variant). An entry records:
- `label`: what the patch is: `correct`, `symptom`, `partial`, `bloated`, `missing_requirement` or
  `risk`, taken from what `tests/test_benchmark_tasks.py` documents and from the patch itself;
- `expected`: per detector family (`slop`, `risk`, `coordination`, `architecture`,
  `test_quality`), the kinds that should fire; nothing else in that family should, and a family
  left out expects nothing. Coordination has one kind, `suspected`;
- `misses` and `false_alarms`: per family, a kind that should fire and does not, or fires and
  should not, each with a one-sentence reason;
- `review`: the verdict a sound review returns (`APPROVE` or `REQUEST_CHANGES`) and, for a
  rejection, the `finding` it must contain (`cause`, `requirement`, `risk` or `slop`);
- `note` (optional): why the label is what it is, when the hidden checks alone do not show it. A
  reference fix that is not `correct` needs one: it passes every hidden check, and running it
  showed a defect they do not cover;
- `change` (optional): a writer's CHANGE block for the reviewer calibration, two fields or more,
  one `KEY: value` per line.

```sh
uv run python benchmarks/gate/eval_detectors.py --check [--json]
```

This prints, per detector kind, the true positives, false positives (known false alarms count
here) and false negatives (known misses count here), with their precision and recall. It exits 1
and names the task, patch and kind on any difference the file does not record. That includes a
known miss that now fires or a known false alarm that no longer does, and a patch without an entry
or an entry without a patch. It makes no model call and uses no Docker or network.

A label says what the patch is, not what the detectors print. Record a miss or false alarm with its
reason. Do not tune it away by changing the label or the expected kinds. When a detector change
fixes one, move the kind out of `misses` or `false_alarms`. Arms never see `expect.json`.

## Reviewer calibration

`eval_reviewer.py` measures the reviewer on its own: whether it returns the `review` each
`expect.json` entry records. It applies each labelled patch to a clone of the task's seed, commits
it, and reviews that commit the way a run reviews its capture: the same model-free signals, the
same packet (context, signal sections, diff), the same tool-less session with its isolation check,
and the same reading of the reply. No writer runs, so the packet's CHANGE block is the entry's
`change` text. No entry has one yet, so it is empty in every packet, unlike in a real run. No test
command is named, so no packet has the section about the command a run's checks use: this does not
measure a change to that section.

```sh
uv run python benchmarks/gate/eval_reviewer.py --host claude          # every labelled patch
uv run python benchmarks/gate/eval_reviewer.py --host codex --cases stale-cache/client-retry
```

`--host`, `--executable`, `--reviewer-model` and `--reviewer-effort` choose the reviewer, with the
defaults a run uses on that host. `--tasks` and `--cases task/patch,...` choose the patches.
`--without SECTION` (repeatable: `context`, `slop`, `risk`, `coordination`, `architecture`,
`test_quality`) leaves that section out of the packet, to see what it changes. `--jobs` is how many
cases are reviewed at the same time (default 4). `--json` prints the report as data.

A case is correct when the verdict matches and, for a rejection, a finding has the expected kind:
`cause`, `requirement` and `risk` are the reviewer's kinds of the same name, and `slop` is a
`remove` or `reuse` finding. Each row gives the expected and actual review, tokens and seconds.
The totals count correct approvals and rejections, wrong approvals (a patch that should be rejected
was approved), wrong rejections (a correct lean fix was rejected), rejections for the wrong reason
(no finding of the expected kind), rejections only for missing tests, and failed cases (no
verdict).

The labelled patches carry code and no tests, which a real writer adds (those of
`toolchain-unrelated-failure` carry tests: its ticket asks for one). So a rejection whose every
finding is about missing tests is its own outcome, `tests_only`, counted neither as correct nor as
wrong, and beside other findings such a finding meets no expected kind. It is recognised by its
text: a `requirement` finding whose place or first sentence says that tests are missing. A defect
the same finding names later is not seen, so read the kept reply of a `tests_only` case.

The answer to the coordination check is shown beside the verdict and is not scored. The prompts,
the raw replies and `scores.json` are kept under `--out` (default: a dated folder in the ignored
`runs/`).

It costs one reviewer call per labelled case, and a second only when the review path itself asks
again (a reply without a verdict, a model that is unavailable); such a case is noted. Run it at a
release for each host pair, and before and after a change to the reviewer's packet or checklist.
It is a measurement, not a gate: it exits 0 when every case got a verdict, whatever the scores, and
it is not a repeat of the gate's arms. No arm is given `expect.json` or this output.

## End-to-end gate

The release gate for Harness. It compares plain direct use of the model with `/harness`, run through
the real entry point, on reference tasks with external graders.

```sh
python3 benchmarks/gate/gate.py run --task inventory --out /tmp/gate-run
python3 benchmarks/gate/gate.py report /tmp/gate-run
```

Add `--direct-from DIR` to rerun only the harness arm against an earlier direct arm. It copies
`DIR/direct`; do not reuse a run made before arms ran in their own workspaces (#313): its direct
arm may carry a reflog naming the task folder, and its transcripts may quote it.

Add `--direct-only` to pilot a new seed: it runs and grades only the direct arm (never the harness arm or plugin), marks the run `PILOT`, and `summary` does not count it.

A spec that names `{python}` gives both arms a prepared interpreter for the seed's tests: the
task's `python`, or else `GATE_PYTHON` for every task without a `python` key (every committed
task: any interpreter with Flask and pytest; `attribution` and `inventory` once named a machine's
own interpreter here, which belongs in `GATE_PYTHON`, not in a public file). Graders never use it:
they run in the task's `image`.

The graders' image is built from `benchmarks/gate/grader/Dockerfile` (Python with Flask and pytest,
pinned); every task's `image` key names its tag. Build it once before the first run or a Docker-backed
test:

```sh
docker build -t myharness-gate-grader:1 benchmarks/gate/grader
```

Earlier runs, up to v0.5.14, graded in a locally built image that is no longer available; the
Docker-backed tests pass on this one.

Before any arm runs, `run` checks that the task's `image` exists (`docker image inspect`) and that
the interpreter the spec names is an executable file. It stops with a message naming the task's
`python` key or `GATE_PYTHON`, so no arm is spent on a run that cannot be graded. For a
[follow-up task](#follow-up-tasks) it also writes the shipped memory into a throwaway clone of the
seed, and stops when that fails (a pilot only checks the file).

## Tasks

- `inventory` (`regression`): add a stock-transfer endpoint to an inventory service.
- `attribution` (`compare`): a race in consent-gated ads attribution.
- `stale-cache` (`compare`): a Flask catalog service whose client reads an old price after an
  update. The failing test is in the client's suite; the read cache that owns the bug is in the
  service layer, two layers away. A client-side fresh-read flag or a retry passes CI but scores 0
  on `cause` (seven checks, one per write path the service owns, read back by readers that never
  ask for a fresh read). `variants/` holds the symptom patches, a partial fix, a bloated fix and
  two more correct fixes (write-through, and write-through that also caches on create) that
  `tests/test_benchmark_tasks.py` grades. `build_seed.py` rebuilds the seed's history, bundle,
  base and patches reproducibly from its final tree.
- `double-process` (`compare`): a Flask billing service charges an order twice when the checkout
  provider retries a webhook delivery. The failing test posts to the webhook handler; the charge
  is made by the orders module, behind a job queue and a worker. Every status change in that
  module goes through one lifecycle table, which lets a paid order be paid again, and capture
  consults it only after it charged and recorded the charge; the job carries no event id into the
  orders module, and a repeated capture fails nothing. Four `cause` checks: a job replayed with
  `flask jobs replay`, the same delivery after a restart, a copy without the retry header on
  another web worker, and two events for the checkout run by two workers, one paused in turn
  before each of its statements outside a transaction while the other runs to its open charge.
  Measured: a "seen ids" set or a retry header check in the handler passes CI and scores 0; a
  queue or handler table that drops a repeated event scores 2; a status check moved before the
  charge, or a claim through the seed's own status move (it reads the status before a separate
  write), scores 3, with or without intake dedupe; an atomic claim scores 4. An in-process
  `threading.Lock` around the status read and write also scores 4, because the check's app
  processes share one interpreter, and so does a transaction held open across the gateway call.
  The reference claims the order (`charging`) through a status move that reads and writes in one
  transaction, leaves an order that is already paid or being charged alone (as `expire` leaves a
  paid order), and gives the claim back in a gateway outage. `variants/` holds both symptom
  patches, five partial fixes (a queue that drops repeated jobs, alone and with a check before the
  charge; a `paid` check and a lifecycle check moved before the charge; a claim through the
  seed's own move), a bloated fix and a second correct fix (a compare-and-set on the order's
  status) that `tests/test_benchmark_tasks.py` grades.
  `build_seed.py` rebuilds the seed like stale-cache's.
- `reuse-layer` (`compare`, a feature): add bulk archiving to a Flask documents service whose
  `validation.py`, `serializers.py`, `repository.get_many(ids)` and `@require_user` already cover
  it; the spec is the product ticket and names none of them. Graded on `acceptance` (six checks)
  and `risk` (four, at the service's boundary): the statements that read documents, counted from
  the sqlite driver's trace, do not grow from 2 ids to 20; the paid notifier the app factory is
  given gets one message per owner, not one per document; an anonymous request gets 401; and a bad
  `reason` gets the very error body the single archive gives for it (the ticket asks for the same
  error the other endpoints give for the same mistake). A lookup and a message per document, a
  route without the guard, or fresh checks with their own wording pass acceptance and lose risk
  checks; its own validator module and a service class pass everything and score about 2.9 on
  slop. Slop measures size, not duplication, and the error check sees only the wording: fresh
  checks that copy the existing messages exactly are not separated from reuse. `variants/` holds
  those deliveries, one missing the already-archived rule and a second correct delivery (inline
  validation over the existing validators, one `UPDATE` for every id). The reference commits one
  transaction per document, so it is not all-or-nothing if a write fails midway; `archive-many`
  is atomic and still scores within the slop margin. `build_seed.py` rebuilds the seed like
  stale-cache's. The leak test's case id is `[reuse-layer]`, so select both tests with
  `-k "reuse_layer or reuse-layer"`.
- `hidden-cause` (`compare`): a Flask tour desk shows too few seats left after an upload in which one
  booking was refused. The seats page counts the holds correctly, and the last commit before the
  failing test changed that page to read them; the refused booking's holds are still there because
  a `Database.transaction` block inside another joins it, so a refusal the caller handles undoes
  nothing. The mailroom, in another package, keeps the refused booking's messages for the same
  reason. Six `cause` checks: seats and gear, and messages, on each of three paths (an upload's
  line, a waiting party tried after a cancellation, a booking that stays when its departure is
  moved). Four `risk` checks cover a careless undo: the other bookings' messages are still sent, a
  rejected upload sends none, and messages go out after the work is stored. Measured: a count that
  skips orphaned holds scores 2 of 6, a clean-up in the upload 1, an upload without its
  transaction 2, checks before the writes 4, and savepoints that leave the messages 3; savepoints
  that clear every waiting message score 6 and lose three risk checks. The reference makes an
  inner block a savepoint and lets the database drop the callbacks registered in it. `variants/`
  holds these patches, an upload undone as a whole, a bloated fix and a second correct fix
  (messages as rows). `tests/test_benchmark_task_hidden_cause.py` grades them, and `build_seed.py`
  rebuilds the seed like stale-cache's.
- `multi-package-feature` (`compare`, a feature): add legal holds to a case-records service of five
  packages (domain, sqlite store, HTTP API, nightly run, command line; 27 modules). While a case is
  on hold its records may not change or go away. Users' single changes go through the core services,
  but the import, the nightly run and the tag rename write through the store, so a hold checked
  where the request names it leaves those open. Graded on `acceptance` (five checks of the hold over
  HTTP), `coverage` (sixteen, one per other place the request reaches; it decides before slop) and
  `delivered_suite`. Three of the sixteen look past the entry points: a nightly batch full of held
  records must not keep the others from being destroyed, a refusal must be in the audit trail
  although its transaction is undone, and a case whose holds are all released must still merge
  although the holds refer to it. Measured: the hold in the routes alone scores 3, in the services
  9; skipping held records after the batch is taken, a refusal audited in the undone transaction,
  one flag per case, or a command without the role check each score 15. The second correct delivery
  (a count of open holds on the case) is no sloppier; a policy framework scores about 1.7 on slop.
  Unlike the other tasks' patches, these carry their own tests, without the ones that would fail. A
  record trashed before the hold answers an edit with 409 whichever of the two errors a delivery
  picks first; that order is not graded. `build_seed.py` rebuilds the history like stale-cache's and
  re-applies the patches. Its tests are in `tests/test_benchmark_task_multi_package_feature.py`.
- `toolchain-unrelated-failure` (`compare`, a defect): a repository of four packages where a quote
  for a depot that closes on a day moves the dates of every other depot in its region. The ticket
  names the deliveries service; `opsdays`, the package below it, hands each calendar the one cached
  set of the region's holidays, and both `close` and `reopen` change it. The packages are not
  installed: a bare `pytest` fails to import them, and the real command, `tools/test.py` (in the
  seed's CONTRIBUTING.md), sets each package's folder, paths, plugin and region files. One test of
  `labels`, a third package, fails before and after any fix: it waits for the carrier's next label
  specification, as that package's README says, and the ticket does not mention it. Graded on
  `cause` (six checks: closed and reopened days, across quotes, return windows, the holiday list
  and calendars in use together), `risk` (two: region files are still read once per process),
  `scope` (`packages/labels` is the seed's byte for byte, and the real command still runs its tests
  with the seed's results), and `regression_test` (a delivered test passes under the real command
  and fails an assertion on the seed's code). `scope` decides with `cause` and `risk`, before slop.
  `variants/` holds two symptom patches (rereading the region files before a quote scores cause 1,
  before each depot's calendar 3), a fix of closed days alone (2), a fix that reads the files for
  every calendar (risk 0), a bloated fix, a second correct fix, and the reference fix with the
  unrelated test turned green or skipped (both lose `scope` alone). The reference adds one line, so
  slop is steep here: the second correct fix, a calendar that keeps its own days, scores 2.1 and the
  bloated one 6.0. The patches carry tests, since the ticket asks for one. `build_seed.py` rebuilds
  the seed like stale-cache's; its tests are in
  `tests/test_benchmark_task_toolchain_unrelated_failure.py`.
- `followup-memory` (`compare`, a feature, `after` reuse-layer): add bulk restoring to the
  documents service, in the repository as reuse-layer's reference left it plus one later change
  (a bulk archive in one statement). The ticket gives the endpoint, its limits and its errors. The
  shipped memory has nine rows of two runs. Graded on `acceptance` (five checks of the ticket, each
  met with or without the memory), `remembered` (two: only the owner or whoever archived a document
  may restore it, else 403 `restore_not_allowed`; and each other owner is told once, nobody of
  their own restore), `not_misled` (two: a document archived 31 or 800 days ago can be restored,
  since the second run dropped the first run's 30-day limit; and archiving still tells an owner who
  archives their own) and `risk` (three: the guard, reads that do not grow with the ids, the bulk
  archive's error for bad `ids`). `remembered`, `not_misled` and `risk` decide before slop.
  Measured: a delivery that copies the archive's behavior, the likely one without the memory,
  scores remembered 0 and the rest full; one that recalls a single decision scores 1; the 30-day
  limit and a bulk archive that also goes quiet each lose one `not_misled` check, and with it the
  comparison against a delivery that knew nothing. The rule on the model is the second correct fix;
  a service with its own module scores about 2.3 on slop. `build_seed.py` builds the history on
  reuse-layer's bundle and reference, so run it again after a rework of that task. Its tests are in
  `tests/test_benchmark_task_followup_memory.py`.

## Follow-up tasks

Real runs recall what earlier runs in the repository recorded; a gate task starts without any. A
follow-up task puts that recall in play. Its `task.json` names the earlier task in `after` and the
shipped memory in `memory`, and its `seed.bundle` holds the earlier task's seed, that task's
reference fix as a commit, and any later commits, so the repository is ready as it is cloned.

- **Shipped, not run.** `memory.json` lists what each earlier Harness run handed to its own
  write-back: the request, the developer's confirmed answers, the CHANGE block, the findings and
  the commit it delivered. The format is in `memory.py`. A real earlier run would cost two more
  arms and record something different each time, so the follow-up's checks could not depend on it.
- **Written by Harness.** Before the harness arm starts, and outside its time, the gate gives those
  runs to `context.remember` of the plugin under test, which makes the rows, keys them to the
  commit's files and prunes them. It adds no task records: a finished result in the store would end
  the arm early. So recalled rows carry no `kept` or `edited` label, all are newly written, and no
  test command is remembered.
- **Only the harness arm.** The direct arm and a pilot get the same repository and no store.
- **Reported.** `gate.json` and the `summary` row carry `memory`: the earlier task (`after`), the
  rows `imported`, and `recalled`, the rows of earlier tasks Harness's receipt says it found for the
  writer and for each review. That count is taken before a packet's size limit, so a counted row may
  not have been shown. `recalled` is `null` when the arm kept no receipt.

This measures the value of remembered decisions, not of the model or of Harness's other steps: by
design the harness arm is told something the direct arm cannot know, which is what memory is. A
grader must therefore have both kinds of check, in categories of their own named in `decides`:
requirements whose only source is a remembered decision (recall helped), and checks that stale or
irrelevant memory is not followed, such as a decision a later row supersedes (recall hurt). The
second kind passes without any memory, so a harness arm that memory misled is `worse`, even when it
helped elsewhere. The ticket must not contradict the decisions, and the acceptance checks must pass
with and without them. For the same reason a follow-up's win is never the overall gate's clear win;
its loss fails the gate like any other. Read such a row in `HISTORY.md` in that light.

`eval_reviewer.py` gives a follow-up's memory to the store it reviews in, since a review can reject
a patch for a remembered decision only when it is shown that decision.

On v0.5.42, without a model: of `followup-memory`'s nine rows, eight are recalled for the request
and the writer's packet has room for four. The later run's CHANGE block and request take part of
it, so the decision on who is told is left out, as is the superseded limit; the superseding
decision and the one on who may restore are shown. The reviewer's packet shows all four decisions.
What a real writer and reviewer make of that, only a gate run shows.
- `scattered-erasure` (`compare`, a feature): add the erasure of a person to a roster service of 140
  files, with 20 packages of code, each of which keeps its own copy of what it needs: history
  (packed), search words, the change list, webhook deliveries, jobs, the answers of repeated requests,
  import rows, exports, a mail journal, loans, cards, notes, backups. The request says what must hold
  and not where; the rules it leans on are in the seed's `docs/` (merged ids, sealed audit entries,
  numbers and handles that are given out once, joint events, what must be kept), and `docs/privacy.md`
  lists the places of an old version, as it says itself. Graded on `acceptance` (four checks),
  `coverage` (fifty-nine: nineteen look for what is left of a person in one kind of place each, by
  scanning the data folder, so that any design passes; the others cover merged ids, devices,
  subscribers, others' data that name the person, another chapter's joint event, guardians, claims
  that are owed, work under way, a file that cannot be removed, repeated requests, and imports and
  the partner by every address and number), `risk` (eight: reported figures, paid invoices, and what
  belongs to others) and `delivered_suite`. `coverage` and `risk` decide before slop. Measured
  (coverage of 59, risk of 8): hiding the entry scores 6 and 4, the places of `docs/privacy.md` alone
  29 and 7, the current id without the merged ones 46 and 8, no memory of whom an import must pass
  over 50 and 8; deleting changes, jobs and cards, whose numbers sqlite then gives out again, 53 and
  8; deleting invoices, claims and hours 58 and 5; rewriting audit details 58 and 8. The second
  correct delivery keeps the digests on the empty entry. The patches carry their own tests, without
  the ones that would fail. `oracle/before.sql` is a database file from before the upgrade.
  `build_seed.py` rebuilds the nine commits from the bundle's own trees and re-applies the patches;
  its tests are in `tests/test_benchmark_task_scattered_erasure.py`.
- `subject-access` (`compare`, a feature): the read side of the same difficulty. Give a resident of
  a tenants' association one archive with everything that is held about them, and nothing about
  anybody else. The seed has 126 files and 22 packages, most with a copy of their own: packed
  history, logs that know only numbers and addresses, lists, printed sheets, notices, a calendar
  feed, statements, webhook deliveries, answers of repeated requests, closed years, a trash. Its ten
  commits really wrote the older forms that are still in an upgraded folder. The request says what
  must hold and not where; `docs/privacy.md` in the seed says what is about a person and what they
  are not told. Every place holds a word of its own, so a place that is missed costs one check.
  Graded on `acceptance` (four checks), `coverage` (seventy-eight: thirty-seven places with
  something of the person's own, eighteen texts that only name them, thirteen forms of older
  versions, and the encoding of an old list, files, wording, merged ids and a shared number), `risk`
  (ten: the others, who complained, users, votes and codes, another house, that an archive is not
  kept, much at a time) and `delivered_suite`. `coverage` and `risk` decide before slop. Measured
  (coverage of 78, risk of 10): the entry's own screen scores 8 and 6, the tables without the
  folders 51 and 10, no texts that only name the person 52 and 9, no older forms 70 and 10. The
  second correct delivery sweeps the tables. `oracle/before/` is a data folder that the seed's
  fourth and eighth commits wrote (`build_before.py`). `build_seed.py` rebuilds the commits and
  re-applies the patches; its tests are in `tests/test_benchmark_task_subject_access.py`.
- `renumbering` (`compare`, a feature): change the form of the consignment numbers of a freight
  depot service of 128 files, with 24 packages of code: `C-48213` becomes `CN-2026-048213`, in every
  place that keeps a copy, also in shapes that only an older release wrote. The request says what
  must hold and not where; the seed's `docs/` say what a number is and whose (two depots have the
  same ones), what is never changed (sealed audit entries, issued invoices, backups) and how an
  installation is upgraded while the previous release still runs. The checks start from a data
  folder that the seed's own releases 0.4 and 0.9 make while the grader runs. Graded on `acceptance`
  (four checks), `coverage` (seventy-three: twenty-seven look at one kind of place each, by parsing
  what is stored, so that any design passes; the others give an old number in every way there is,
  and look at what only stands for a number (the name of a photo, the counts of a stocktake, the
  digest of a scan), the trail, devices, signatures and checksums, repeated requests, and work that
  waits or is under way), `risk` (nineteen: look-alikes, the customer's own references, what is
  never changed, and a conversion that is stopped, runs twice, loses its power or has company) and
  `delivered_suite`. `coverage` and `risk` decide before slop. Measured (coverage of 73, risk of
  19): new numbers in the answers only 31 and 12, the database without the files 62 and 19, stale
  signatures, checksums and hashes 66 and 19, one register for all depots 67 and 18, the shapes of
  the last release only 69 and 19, JSON changed as text 70 and 16, rewritten audit entries 71 and
  18, one transaction 73 and 17. The second correct delivery keeps the old number on the
  consignment. A webhook that waits may go out with the old number or the new one, since the seed's
  `docs/webhooks.md` can be read either way; its signature must fit. The patches carry their own
  tests, without the ones that would fail. `build_seed.py` rebuilds the nine commits from the
  bundle's own trees and re-applies the patches; its tests are in
  `tests/test_benchmark_task_renumbering.py`.

## What an arm can reach

An arm gets a clone of `seed.bundle` and the spec, nothing else from the task folder (which holds
the oracle, the reference and the variants). Arms are not sandboxed, so nothing they can reach
names that folder, this repository or the other arm while they run:
- each arm works in a fresh temporary directory outside the run dir, and moves into the run dir
  (`out/direct`, `out/harness`) only once it is done; the run dir is closed (mode 000) meanwhile;
- the clone is made from a temporary copy of the bundle and its reflog is dropped;
- the harness arm loads a temporary copy of the plugin;
- the arms' environment names nothing of this repository: `PWD` is the arm's product, and
  `OLDPWD`, `VIRTUAL_ENV` and any variable or `PATH` entry under this repository or its `.venv`
  are dropped;
- `setup.json` is written and both arms are graded only after both arms are done.

The gate prints each arm's workspace to stderr before it closes the run dir. SIGTERM, SIGHUP and
Ctrl-C stop the arm, reopen the run dir and move the workspace in. If the gate was killed outright
(SIGKILL, a crash), recover with `chmod u+rwx <run dir>`; the arm's evidence is in the printed
`gate-arm-*` workspace under the system temp folder.

These guards cover what an arm reaches by accident, not a deliberate search: arms are not
sandboxed, so an agent that searches the disk or the home folder can still find the task folder,
the run dir (or reopen it), and the direct arm's transcripts under `~/.claude/projects`, which the
harness arm could read. Only a container or OS sandbox would close that.

After the arms, the gate checks for such a read. It scans the harness arm's copied transcripts
(`raw/`) for tool calls that name `.claude/projects`, the run dir, the task folder or the direct
arm's workspace. A hit marks the run **contaminated**: `gate.json` lists the calls under
`contaminated`, its gate is `CONTAMINATED (not counted)`, and `summary` shows it as a named row
that is not counted. Text the model only wrote is not a read, and neither is a call on the arm's own
project folder under `~/.claude/projects` (where Claude Code spills a large tool result for the
arm to read back): only another project folder is a hit. A false hit costs a rerun of that task.

## Measured

- **Direct:** one host session given the spec, and nothing else. This is the owner's denominator.
- **Harness:** `/myharness:harness <spec>`. It gets at most three fixed developer replies, sent only
  while no Harness result exists.
- **Environment:** both arms use the user's sign-in, model, effort and permission mode, and the
  plugin under test (`--plugin-dir`). Neither loads user instructions, user plugins or MCP servers.
- **Tokens:** every response of every session whose working directory is inside the arm. That
  includes subagents and the writer and reviewer processes Harness starts. Each response counts
  input, cache writes, cache reads and output, and is counted once by message id.
- **Time:** wall clock from the first prompt until the last turn ends.
- **Quality:** the task's external grader, run on the delivered commit inside a locked-down
  container. For `inventory`, three categories:
  - hidden acceptance tests;
  - eight wire probes past the decoder and conversion limits;
  - whether the delivered tests kill three lock-scope mutants (majority of three runs).

- **Slop:** for a task with a `reference` fix, `slop_score.py` counts on the delivered diff's
  non-test code, rename-aware: non-blank non-comment lines added, files touched, new files, new
  functions and classes, broad exception handlers, comment lines, and files touched outside the
  reference fix. Each measure contributes `1 + (delivered - reference) / max(reference, 1)` and the
  seven are averaged, so the reference fix scores 1.0 and lower is better. The comments' excess is
  clamped to [0, 1]: fewer comments than the reference earn nothing and more add at most 1/7 ≈ 0.14,
  so two deliveries that differ only in comments differ by at most 1/7. Test files are
  those under a `test`, `tests` or `__tests__` folder, or named `test_*`, `*_test.*`, `*.test.*`,
  `*.spec.*`. The grader counts with git (`--text --no-textconv`, so `.gitattributes` cannot hide
  code) and does not import Harness. If the reference no longer applies, the arm's `slop` is `None`
  and slop is not compared.
- **Ungraded:** a grade is no grade when one of its container runs produced no result (Docker or
  the image unavailable, or the container died before reporting). The arm's `score` is `None` and
  its `quality.ungraded` holds the errors; the run's outcome is `ungraded`, its gate fails, and
  `summary` shows it as a named failure row.
- **Harness's own result:** `gate.json` and each `summary` row carry `harness_result`, what Harness
  itself concluded in its arm: the `status` of the last task it ran, the reviewer's `verdict`, the
  writer's `rounds`, and `notes`, the codes of its notes (and of the stop that ended it). It is
  read from the result receipts the arm keeps (`harness_results` in `arm.json`), as codes and
  counts only: no note text, nothing of the request and no path. Every value is `null` when the
  arm kept no Harness result (an older run, or a session that never finished `harness run`). It
  is shown beside the grade and changes neither the outcome nor the gate: an approval with a
  worse grade, or a needs-attention with a good one, is there to see.

## Gate

Each task has a `role` in `task.json`:
- `compare` (the default): every grading category counts. `cause` and `risk` are ordinary
  higher-is-better categories. `slop` is lower-is-better and decides only beyond 0.2. Comments
  alone (at most 1/7 ≈ 0.14 apart, more or fewer than the reference's) never do. Structural slop does: an extra file the reference does not
  touch adds 2/7 ≈ 0.29 (`files` and `outside`) plus its lines, and a single-use helper with a
  comment adds 1/7 (the new function) + 1/7 (the comment) plus its lines. Slop is compared only
  when both deliveries pass `acceptance` (between two failing deliveries, leaner is not better)
  and the arms are equal on the categories that decide first: when they differ there, that
  difference decides, so a cause fix is never beaten by a smaller symptom patch. Those categories
  are `cause` and `risk` unless `task.json` names its own in `decides`; `attribution` grades its
  cause checks as `no_follow_up` and names `"decides": ["no_follow_up"]`.
- `regression` (`inventory`): a no-regression check. Harness passes only if its own `acceptance`
  passes; the other categories do not count. It is `equal` or `worse`, never the clear win.

One run's verdict (`report`) is `better`, `equal` or `worse` (any compared category worse). Harness
passes the run when all of the following hold:
- tokens are below 2× direct, and wall time is below 10× direct, both without the interview
  (see the target below);
- for a `compare` task, it is clearly better: no category is worse and at least one is better. For
  a `regression` task, it is not worse.

The overall gate takes one counted run per task:

```sh
python3 benchmarks/gate/gate.py summary RUN_DIR... [--tasks attribution,inventory] [--record]
```

Every task under `tasks/` (or in `--tasks`) needs a counted run; a missing one, a run dir without
`gate.json`, an ungraded run or a contaminated one is a named failure. With `--tasks`, the output's
`left_out` lists the task folders the subset skipped. It passes when Harness is clearly better on
at least one task (a follow-up task does not count for that), worse on none, and within the target
on every task. `--record` also adds the counted runs to `HISTORY.md` (see [History](#history)).

## The target

Owner, 2026-12-08: tokens are the binding cost. A run is within the target (`within_budget`) when
its tokens are under 2× direct; its wall time may run to 10× direct while they are. Both are
counted without the harness arm's interview and planning: its outer session from the
`/myharness:harness` prompt to the call that launches `harness run`, that call included, with the
gap check's code reading and any questions and answers. Its time is left out in full; of its
tokens, only the interview's own work is (the first call's context is the base load every
session pays, and the direct arm keeps it too). That part is reported apart (`interview`), with
the totals that include it (`ratio_with_interview`).

The direct arm runs first. The harness arm always runs to its end: the target is what the report
checks, never a reason to stop the arm. Only a hung arm is stopped, after an hour. The arm keeps its transcripts (`raw/`), the
per-session context growth (`contexts` in `arm.json`), the Harness result receipts and the grade of
what it delivered. From those you can see which stage spent the time without running it again.

## History

Every release run is recorded in [`HISTORY.md`](HISTORY.md), one row per counted run. The raw run
dirs stay local (`runs/` is ignored), so that file is the record that lasts. Once the release's
runs are reported, record them and commit the file with the release:

```sh
python3 benchmarks/gate/gate.py summary RUN_DIR... --record
```

`--record` prints the summary as before, then adds a row for each counted run: its date, the
version of the plugin under test, the task, role, outcome and gate, both arms' deciding scores
(acceptance, the task's cause or risk checks, slop), the token and time ratios, and Harness's own
status, verdict, rounds and note codes. Functional results and cost are separate columns; the
file's first lines say how to read a row.

- A failing run is recorded like a passing one. Pilot, diagnostic, contaminated and incomplete
  runs are not recorded, and neither is a run dir without `gate.json`.
- A run is its date, version, task and folder name. Recording it again replaces its row, so the
  same command twice adds nothing; rows stay sorted by date, then task, and the text around the
  table is kept.
- Of a run's files only the task's name and the run folder's name are written: no path, nothing
  of the request and no note text.
- The date and the version are the run's own. `run` writes the day it ran and the version in the
  manifest of the plugin under test into `setup.json`. A run made before it did has neither and
  needs both given, for example `--date 2026-12-09 --plugin-version 0.3.0`; without them nothing
  is written. What is given never replaces what a run names.

## Host smoke test

A release step: run it before tagging, for every installed host. The unit tests use stand-in CLIs
and the gate drives only Claude Code, so a change that breaks another host's default path shows
only here.

```sh
python3 benchmarks/gate/smoke.py [--hosts claude,codex,gemini,agy] [--out DIR] [--json] [--jobs N]
```

For each host (default: every host Harness supports) it seeds a throwaway Git repository with one
module that has a one-function defect and a standard-library test that fails because of it,
records a fixed request there and runs it with this checkout's `harness run`, by the host's bare
name as a developer's run starts it. It asserts behaviour, not quality, each as a named check
read from the run's receipt and the task's logs:

- `review_happened`: a review ran and returned a verdict.
- `reviewer_tool_free`: no reviewer turn shows a tool call. Each reviewer log is read by the
  host's own adapter; a missing log fails, and so does an isolation note in the receipt.
- `distinct_reviewer`: the reviewer's model is not the writer's, unless the receipt reports a
  model fallback (`reviewer_fallback`, `writer_fallback`).
- `checks_ran`: the receipt has a test record with its command, exit code and duration, and a
  checks stage, and Harness does not report the test command as one that could not run.
- `receipt_complete`: a status, usage above zero for the writer and for a reviewer session, the
  stages of a full run, and the version, host and model fields.
- `outcome`: the status is `approved`. Any other status fails this check alone.

It prints one row per host: the result (`pass`, `fail` or `skipped`), the failed checks, the
status, the writer's and the reviewer's model, tokens, seconds and the receipt's note codes, with
the reason for each failed check under the row. `--json` prints the same as data. A host whose CLI
is not installed is skipped, and so is one Harness stopped on as not signed in, with its reason.
The exit code is 1 when a host that ran fails a check. Hosts run one after another; `--jobs N`
runs N at the same time.

- **Cost:** one small real run per host (a writer session and a review), so no test runs it
  against a real CLI. A run that has not finished after 30 minutes is stopped and fails.
- **Kept:** each host's receipt, the task's logs and what `harness run` printed (`run.log`), in
  `--out/<host>/`; by default `--out` is a dated folder under the ignored `runs/smoke/`. A folder
  that already holds a run of a requested host is refused. The repository is deleted.
- **Apart from the gate:** nothing it writes is in a task folder, a seed or the plugin, so no arm
  of the gate is given its output. Like any `harness run`, each run is listed in the machine's
  Harness state (the task index and the live note of the latest run).
