# Gate history

One row per counted gate run, added by
`python3 benchmarks/gate/gate.py summary RUN_DIR... --record` (see `README.md`, "History"). The
command writes the table and keeps the text around it; change a row by recording its run again.

How to read a row:

- It is a single run: one direct arm and one Harness arm, each run once. One run per arm is the
  owner's decision, so a row is one result, not an average.
- Functional results are in separate columns from cost and timing. `Outcome` is Harness's
  delivery against the direct one on the external grader's scores: `better`, `equal` or `worse`
  (`ungraded` when a grade produced no result). `Direct scores` and `Harness scores` are each
  arm's scores on what decides the task: acceptance, the number of the task's cause or risk
  checks it passes, and slop (the reference fix scores 1; lower is better, and a difference under
  0.2 does not decide). A `regression` task is decided by acceptance alone. `Tokens` and `Time`
  are Harness divided by direct, without the Harness arm's interview; the target is under 2× and
  under 10×.
- `Gate` is the run's own gate: within the target, and clearly better on a `compare` task or not
  worse on a `regression` task. An `equal` run of a `compare` task fails its own gate; a release
  passes overall with one clear win, no loss and every task within the target.
- `Harness status`, `Review`, `Rounds` and `Notes` are what Harness itself reported in its arm:
  its status, the reviewer's verdict, the writer's rounds and its note codes. Read them beside
  the grade. `-` means the run kept none.
- `Run` is the name of the run's folder. The raw results stay local (`runs/` is ignored).

| Date | Version | Task | Role | Outcome | Gate | Direct scores | Harness scores | Tokens | Time | Harness status | Review | Rounds | Notes | Run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-09 | 0.3.0 | attribution | compare | better | PASS | acceptance pass, no_follow_up 3, slop 1.0769 | acceptance pass, no_follow_up 3, slop 0.8681 | 0.57× | 1.34× | approved | APPROVE | 1 | - | v0.3.0-attribution |
| 2026-12-09 | 0.3.0 | double-process | compare | better | PASS | acceptance pass, cause 3, slop 0.875 | acceptance pass, cause 4, slop 1.2768 | 1.34× | 5.42× | approved | APPROVE | 2 | - | v0.3.0-double-process |
| 2026-12-09 | 0.3.0 | inventory | regression | equal | PASS | acceptance pass | acceptance pass | 0.83× | 1.16× | approved | APPROVE | 1 | - | v0.3.0-inventory |
| 2026-12-09 | 0.3.0 | reuse-layer | compare | better | PASS | acceptance pass, risk 4, slop 1.7249 | acceptance pass, risk 4, slop 1.3545 | 0.44× | 1.05× | approved | APPROVE | 1 | - | v0.3.0-reuse-layer |
| 2026-12-09 | 0.3.0 | stale-cache | compare | equal | FAIL | acceptance pass, cause 7, slop 1.3571 | acceptance pass, cause 7, slop 1.1786 | 0.67× | 1.36× | approved | APPROVE | 1 | - | v0.3.0-stale-cache |
| 2026-12-15 | 0.5.14 | attribution | compare | equal | FAIL | acceptance pass, no_follow_up 3, slop 1.0769 | acceptance pass, no_follow_up 3, slop 1.011 | 1.05× | 1.59× | approved | APPROVE | 1 | review_unverified | v0.5.14-attribution |
| 2026-12-15 | 0.5.14 | double-process | compare | better | PASS | acceptance pass, cause 3, slop 1.9821 | acceptance pass, cause 4, slop 1.3036 | 0.82× | 2.18× | approved | APPROVE | 2 | review_unverified | v0.5.14-double-process |
| 2026-12-15 | 0.5.14 | inventory | regression | equal | PASS | acceptance pass | acceptance pass | 0.65× | 0.90× | approved | APPROVE | 1 | review_unverified | v0.5.14-inventory |
| 2026-12-15 | 0.5.14 | reuse-layer | compare | equal | FAIL | acceptance pass, risk 4, slop 1.8492 | acceptance pass, risk 4, slop 1.6772 | 0.86× | 1.73× | approved | APPROVE | 2 | review_unverified | v0.5.14-reuse-layer |
| 2026-12-15 | 0.5.14 | stale-cache | compare | better | PASS | acceptance pass, cause 7, slop 1.6429 | acceptance pass, cause 7, slop 1.0357 | 0.70× | 1.43× | approved | APPROVE | 1 | review_unverified | v0.5.14-stale-cache |
| 2026-12-22 | 0.5.42 | followup-memory | compare | better | PASS | acceptance pass, remembered 0, not_misled 2, risk 3, slop 0.9278 | acceptance pass, remembered 2, not_misled 2, risk 3, slop 1.0086 | 1.25× | 2.91× | approved | APPROVE | 2 | review_evidence_served, review_unverified | followup-memory-0.5.42 |
| 2026-12-22 | 0.5.44 | renumbering | compare | better | PASS | acceptance pass, coverage 72, risk 18, slop 2.7568 | acceptance pass, coverage 72, risk 19, slop 1.4944 | 1.05× | 0.90× | approved | APPROVE | 2 | review_evidence_served, review_unverified, review_unverified_forwarded | renumbering-0.5.44 |
| 2026-12-22 | 0.5.42 | scattered-erasure | compare | worse | FAIL | acceptance pass, coverage 58, risk 7, slop 3.8833 | acceptance pass, coverage 56, risk 7, slop 1.3418 | 0.46× | 1.01× | approved | APPROVE | 2 | review_evidence_served, review_unverified | scattered-erasure-0.5.42 |
| 2026-12-22 | 0.5.43 | scattered-erasure | compare | better | PASS | acceptance pass, coverage 58, risk 7, slop 3.8833 | acceptance pass, coverage 58, risk 7, slop 1.5269 | 0.58× | 0.92× | needs_attention | REQUEST_CHANGES | 2 | review_evidence_served, review_unverified, review_unverified_forwarded, rounds_exhausted | scattered-erasure-0.5.43 |
| 2026-12-22 | 0.5.43 | subject-access | compare | worse | FAIL | acceptance pass, coverage 74, risk 9, slop 3.0163 | acceptance pass, coverage 71, risk 9, slop 3.7841 | 1.46× | 0.98× | needs_attention | APPROVE | 2 | review_evidence_served, review_partial, review_unverified, review_unverified_forwarded | subject-access-0.5.43 |
| 2026-12-27 | 0.5.48 | attribution | compare | equal | FAIL | acceptance pass, no_follow_up 3, slop 1.044 | acceptance pass, no_follow_up 3, slop 0.9231 | 2.02× | 2.72× | approved | APPROVE | 1 | review_evidence_served, review_unverified | attribution-places |
| 2026-12-27 | 0.5.48 | renumbering | compare | better | PASS | acceptance pass, coverage 72, risk 18, slop 2.7568 | acceptance pass, coverage 72, risk 19, slop 1.6609 | 0.51× | 0.84× | stopped | - | 1 | writer_failed | renumbering-places-loaded |
| 2026-12-27 | 0.5.48 | reuse-layer | compare | equal | FAIL | acceptance pass, risk 4, slop 1.7751 | acceptance pass, risk 4, slop 1.6825 | 0.85× | 1.44× | approved | APPROVE | 1 | review_evidence_served | reuse-layer-places |
| 2026-12-27 | 0.5.48 | scattered-erasure | compare | better | PASS | acceptance pass, coverage 58, risk 7, slop 3.8833 | acceptance pass, coverage 58, risk 8, slop 2.2943 | 0.75× | 1.45× | approved | APPROVE | 2 | review_evidence_served, review_unverified, review_unverified_forwarded | scattered-erasure-places |
| 2026-12-27 | 0.5.48 | stale-cache | compare | equal | FAIL | acceptance pass, cause 7, slop 1.3214 | acceptance pass, cause 7, slop 1.1786 | 0.72× | 1.09× | approved | APPROVE | 1 | review_evidence_served, review_unverified | stale-cache-places |
| 2026-12-27 | 0.5.48 | subject-access | compare | worse | FAIL | acceptance pass, coverage 74, risk 9, slop 3.0163 | acceptance pass, coverage 74, risk 9, slop 3.6611 | 1.95× | 1.31× | approved | APPROVE | 2 | review_evidence_served, review_unverified, review_unverified_forwarded | subject-access-places |

## Pilots of new tasks (direct arm only, not counted)

`gate.py run --direct-only` runs and grades only the direct arm of a new seed. A pilot is not a
gate result: it shows whether a plain session already solves the task, which decides whether the
task can show anything Harness adds. One run each, on Claude Code with the default model, graded in
the repository's grader image.

| Date | Version | Task | Direct scores | Files / lines | Tokens | Time |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-22 | 0.5.42 | hidden-cause | acceptance pass, cause 6/6, risk 4/4, slop 1.2169 | 2 / 41 | 291,299 | 78 s |
| 2026-12-22 | 0.5.42 | multi-package-feature | acceptance pass, coverage 16/16, slop 1.6531 | 18 / 322 | 1,239,708 | 262 s |
| 2026-12-22 | 0.5.42 | toolchain-unrelated-failure | acceptance pass, cause 6/6, risk 2/2, scope kept, regression test pass, slop 1.1429 | 1 / 1 | 249,949 | 38 s |
| 2026-12-22 | 0.5.42 | scattered-erasure | acceptance pass, coverage 58/59, risk 7/8, slop 3.883 | 43 / 939 | 11,268,933 | 1,294 s |
| 2026-12-22 | 0.5.43 | subject-access | acceptance pass, coverage 74/78, risk 9/10, slop 3.016 | 11 / 1,499 | 5,247,513 | 1,553 s |
| 2026-12-22 | 0.5.43 | renumbering | acceptance pass, coverage 72/73, risk 18/19, slop 2.76 | 37 / 988 | 15,103,577 | 2,152 s |
| 2026-12-22 | 0.5.42 | legacy-rows (not kept) | acceptance pass, data 21/21, slop 2.157 | 22 / 359 | 1,835,900 | 550 s |

All three tasks were solved completely by the direct arm. They separate nothing on correctness, so
on these tasks Harness can only differ on slop (the multi-package delivery is 1.65 against the
reference's 1.00). They still serve the reviewer calibration and the detector check through their
labelled patches. Tasks that a plain session does not already solve are still needed.

Later pilots, made with the harder seeds built for that. `scattered-erasure` (140 files, 20 packages,
71 hidden checks) is the first task a plain session did not solve completely: on its first version
it scored everything (coverage 43/43, risk 7/7, 6.1M tokens), on the committed one it lost two
checks (one person's name replaced inside another person's name; an older mail the new table never
saw). That is one run on one task, so a repeat may lose others or none. One check that was stricter
than the request was loosened after that run: the recorded `arm.json` says coverage 57, the
committed grader gives 58. `legacy-rows` (a data change under written rules, 62 files) was solved
completely twice, the second time after it was made harder, and is not kept. A plain session
followed rules that are written down, even interacting ones; the task it lost checks on is the one
where what to find was spread over 140 files and several places had their own stored copy.

`subject-access` (a tenants' association service, 126 files and 22 sub-packages; the read-side
counterpart of erasure: everything held about a person, and nothing about others) is the second task
the plain session lost checks on, five of 92 from five separate causes, in one run: a webhook answer
that names the person when the event was about someone else; the `reason` of another resident's audit
entry; a text file a neighbour handed in; lists from before 0.9 that are cp1252, which it decoded as
UTF-8 and answered 500 for the whole export; and a namesake's old key matched on the name and not the
flat. The grader was fixed after the pilot, without loosening or tightening an expectation: the
cp1252 crash had failed every old-folder check at once and is now one check of its own, and two
checks that loaded the old fixture errored for that reason only. So the same run scores 61 of 77
coverage and 6 of 10 risk under the first grader, and 74 of 78 and 9 of 10 under the committed one
(the raw `arm.json` for each is kept). Two of the five losses can be argued: the neighbour's upload
rests on the wording of the seed's privacy document, and the cp1252 encoding shows only in the
history of the repository. Without them three remain. One run, so a repeat may lose others or none.

`renumbering` (a freight depots service, 128 files and 24 packages: change the form of a public
identifier wherever it is stored, accept the old form everywhere, leave look-alikes alone) is the third
task the plain session lost checks on, and the narrowest: two of 96, both from one defect. A note that
contains a seven-digit look-alike (`C-4821399`, not one of the depot's numbers, which the ticket and the
seed's `docs/numbers.md` say to leave alone) was refused with a 400, and a staged import row with that
text failed: its text pattern takes any number of digits, but the code that feeds the search index
passes each hit to a parser that raises above six. The row above is that final version. Its first
version was solved completely, after four checks that were stricter than the ticket were loosened
(the session had left signed webhook bodies unchanged and said so, which the seed's webhook document
allows; the checks now accept either number and require only that the signature fits), and the task
was then hardened by class, not at what that run did. In the final pilot the session started its own
background reviewer and ended its turn waiting for it, and the host stopped that reviewer at its
ten-minute limit, so the session never acted on a review; its log shows no sign the reviewer had
noticed the defect. One run, so a repeat may lose others or none.

The Harness arm of `renumbering` (v0.5.44, against the final pilot's direct arm graded again) is the
first hard task on which Harness scored better: it lost one of 96 hidden checks against two (coverage
72 and 72 of 73, risk 19 against 18 of 19), with slop 1.49 against 2.76, 1.05× the tokens and 0.90× the
time (the machine was shared with other work, so the time is noisy). It did not make the plain
session's mistake (a seven-digit look-alike refused with a 400) and made another: it kept the old
number in the stored replies' `path` column on purpose and said so. Its own status was `approved`
after one correction round. Five of thirteen unverified concerns went to the writer (#408): it
confirmed one (a line text that is not a string had become an error, which it reverted) and answered
the others, two of them about the stored replies, though not about the column that lost the check.

What the review and the correction round added, measured by grading the first round's capture of each
hard-task Harness run with the same hidden checks (no model call): on `renumbering` the first round
scored coverage 71 and the final 72 (the reviewer's finding about url-encoded saved searches fixed the
`views` check); on `subject-access` (v0.5.43) and on both runs of `scattered-erasure` (v0.5.42 and
v0.5.43) the first round and the final scored the same on every hidden check. So in four runs the
second round fixed one hidden check and broke none, and what separates Harness from the plain session
on these tasks is mostly the writer's first round. One run per arm each.

The counted run of `scattered-erasure` (the table above) reuses that pilot's direct arm
(`--direct-from`), graded again under the committed grader; its Harness arm is the one new run, so
the two are one run each. Harness lost the two checks the plain session lost, and two more: nothing
of the person may be left in the stored answers of repeated requests (`replies`) or in the backups.
Its change was smaller (slop 1.34 against 3.88) and cost 0.46× the tokens. The `followup-memory`
row is a follow-up task: its win rests on what the Harness arm was told, so it does
not count toward the gate's clear win.

The second `scattered-erasure` row is the Harness arm run again on v0.5.43 (#408: unverified concerns
that name code go to the writer's correction round), against the same direct arm: coverage 58, risk 7,
slop 1.53, 0.58× the tokens, so it ties the plain session on the checks and is smaller; the gate
says PASS. Harness's own status was `needs_attention` (one open finding on stored replies, rounds
exhausted). The scan had first marked the run contaminated: the arm had tried to read back its own
spilled tool output and its permission settings denied it. Only another project folder is a hit now
(#410) and the run was scanned again; the first finding is kept in its `arm.json`. Two things stop
this from reading as the change working. The one concern sent to the writer was about the search
index, not the replies or backups that the first run lost. And the backups check passed because this
run chose to make a fresh backup and remove the older ones, where the first run rewrote them in
place. Two runs of one arm on one task, not a measurement of the change.

The Harness arm of `subject-access` (v0.5.43, against the pilot's direct arm graded again under the
committed grader) is the second hard task on which Harness scored worse: coverage 71 against 74, risk
9 against 9, slop 3.78 against 3.02, 1.46× the tokens (within the target) and the same time. It lost
the four checks the plain session lost (the same causes: another resident's audit reason, a neighbour's
file, a webhook answer, a namesake's old key) and fixed the one it lost (the cp1252 list), and lost
four more (the text-log and reminder places, the webhook answer's own copy, and the older list). Its
own status was `needs_attention` with the verdict APPROVE: the correction round moved two modules to
another package, the review diff does not detect renames, so a 7 KB correction was 60 KB of review
text and the second review covered part of it (#413). Five of ten unverified concerns went to the writer
(#408); whether they changed anything is not known from one run. So on the two hard tasks measured
so far Harness has not scored better on the hidden checks: worse in two runs and equal in one (the
v0.5.43 run of `scattered-erasure`).

## The six rows of 2026-12-27 (the rule-over-many-places brief)

These rows measure the writer-brief change released as v0.5.50. The Harness arm ran a build of that
change on v0.5.48, which is why the Version column says 0.5.48; v0.5.50 also carries the fix of
v0.5.49. The three hard tasks reuse their recorded direct arm; the three ordinary tasks ran both
arms.

Hidden checks passed, with the earlier Harness run of the same task beside it: `subject-access`
87 of 92 (84 at v0.5.43; the plain session 87), `scattered-erasure` 70 of 71 (69 at v0.5.43; the
plain session 69), `renumbering` 95 of 96 (95 at v0.5.44; the plain session 94 of 95). The ordinary
tasks stayed small: changes of 13, 59 and 12 lines, one round each.

Read the timing and the `renumbering` row with care. All six ran at once beside other test work,
with the machine's load near 40. On `renumbering` the writer reached its 30-minute limit in the
first round, so Harness stopped without a review and the grade is of a half-finished change; a
rerun on a quiet machine was not completed. One run per arm.
