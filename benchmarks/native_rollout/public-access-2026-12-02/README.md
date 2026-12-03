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

The December 3 comparison promotes the observed favorites 401/404 failure into the required maintenance suite. The current fixture has 21 build cases and 37 maintenance cases. Use the grader inside an archived release to reproduce its historical count.

Run `compare_reviews.py OUTPUT --reviews N --image IMAGE_ID` in an environment with the fixture dependencies and signed-in Codex. Use a fresh output directory for each arm. Zero reviews runs direct Codex and requires the ordinary delivered tests and public fixture checks to pass. One and two add the native Git checkpoint and the requested independent reviews. The runner records each writer and review attempt and measures from stage setup through approval. A second stage extends the first approved product. The frozen Docker image used by reviewed arms must include the same application dependencies and pytest. Raw provider transcripts stay in the operator's private output directory.

For the December 3 independent-review results, extract `public-access-native-reviews-replay-2026-12-03.tar.gz`. Run `python grader/replay_access.py wave1-direct/maintenance --maintenance` for the timed public oracle. Append `--review-finding` to also require a JSON error for an unknown positive listing ID with 5,000 digits. This supplemental case was measured after approval. The archive includes both waves, all three routes, and the historical red, green and HTTP-green/pytest-red controls.
