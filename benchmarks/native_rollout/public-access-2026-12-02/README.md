# Separate public synthetic access workload

This fixture adds local fake-account sessions to the existing public catalog example. It measures anonymous/member HTTP access and per-account favorites. The two fake passwords are published test inputs. No hosted identity or private product was used.

Use Python with Flask 3.1.3 and pytest 9.1.1 installed. Extract the public replay archive, then run the standalone grader against each frozen product:

    python grader/replay_access.py snapshots/direct/initial
    python grader/replay_access.py snapshots/governed/initial
    python grader/replay_access.py snapshots/direct/maintenance --maintenance
    python grader/replay_access.py snapshots/governed/maintenance --maintenance

The grader imports only the selected public candidate, uses real Flask clients, strips application credentials from its child environment, disables application networking and executes the original frozen check bytes. Build has 21 cases; maintenance preserves them and adds 15, for 36 unique cases. The original seed intentionally has no login feature.

The public replay archive contains source and tests only: five seed files, six files in each direct snapshot and the governed build, and seven in governed maintenance because it adds tests/test_favorites.py. It contains no Git data, runtime files, logs or keys. The JSON summary records failed admissions, actual AL status, timing and accounting.


## Direct and independent-review comparison for #240

The December 3 comparison promotes the observed favorites 401/404 failure into the required maintenance suite. The v0.1.100 fixture had 21 build cases and 37 maintenance cases. Use the grader inside an archived release to reproduce its historical count.

Run `compare_reviews.py OUTPUT --reviews N --image IMAGE_ID` in an environment with the fixture dependencies and signed-in Codex. Use a fresh output directory for each arm. Zero reviews runs direct Codex and requires the ordinary delivered tests and public fixture checks to pass. One and two add the native Git checkpoint and the requested independent reviews. The runner records each writer and review attempt and measures from stage setup through approval. A second stage extends the first approved product. The frozen Docker image used by reviewed arms must include the same application dependencies and pytest. Raw provider transcripts stay in the operator's private output directory.

For the December 3 independent-review results, extract `public-access-native-reviews-replay-2026-12-03.tar.gz`. Run `python grader/replay_access.py wave1-direct/maintenance --maintenance` for the timed public oracle. Append `--review-finding` to also require a JSON error for an unknown positive listing ID with 5,000 digits. This supplemental case was measured after approval. The archive includes both waves, all three routes, and the historical red, green and HTTP-green/pytest-red controls.


## Adaptive comparison for #240

Use `compare_reviews.py OUTPUT --route direct|adaptive|active --image IMAGE_ID`. Each lane retains the same signed-in Codex writer from build through maintenance and any repairs. Both routes require delivered tests and the independent public suite. The current counts are 22 build checks and 39 maintenance checks. The JSON 404 case runs for guests and members, and maintenance checks that separate application instances have separate favorites. Historical archives include the original grader for their published counts.

The adaptive route additionally runs frozen HTTP and pinned pytest checks. The policy in `checkpoint.py` maps operator requirements to executed test IDs. It leaves the unpredictability of session tokens as a review obligation because testing accepted and rejected tokens cannot establish the strength of the issuance source. The reviewer sees the uncovered requirement and candidate source. Use the archive's bundled grader when replaying earlier comparisons.

Use the additional `--listing-repair` option on either route to benchmark the covered maintenance task on the frozen v0.1.100 direct build. Its 24 required checks include source-scope verification and a red/green replay of the delivered tests against the original and corrected detail handler. The existing session implementation lies outside the permitted edit. All important listing-repair requirements have executable checks. The adaptive route issues workload approval with zero reviews when they all pass.

## Writer-trace comparison for #240

The v0.1.102 listing experiment uses identical writer prompts, repository scope, baseline observation, and 24 acceptance checks in both routes. The fixture owner assigns one direct Codex writer in its local AGENTS.md. The operator runs the delivered regression on the defective and repaired handlers. The writer uses the local delivered tests for feedback. The benchmark records the baseline and all failed attempts in their original order. Independent runs have different writer trajectories even when they start with identical prompts.

To reconcile a lane, run `python benchmarks/native_rollout/audit_listing_writer.py --sessions ~/.codex/sessions LANE` using its retained operator output directory. The report groups local actions at model tool-call boundaries and reconciles each attempt's input, cached input and output to individual provider responses. It omits raw transcript text. Compare the same direct-approved commit under native acceptance to measure the incremental cost of the gate independently from writer variability.

The active route calls the packaged `finish` operation on the current writer’s frozen output after its ordinary mandatory gates pass. Each passing ordinary candidate receives a timestamp before native checks and any gap review. Count writer usage from resumed turn deltas and every reviewer turn in `verification.json`. Independent direct runs supply the end-to-end baseline. The same-output timestamp isolates the extra checkpoint cost.
