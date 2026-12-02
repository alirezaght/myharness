# Separate public synthetic access workload

This fixture adds local fake-account sessions to the existing public catalog example. It measures anonymous/member HTTP access and per-account favorites. The two fake passwords are published test inputs. No hosted identity or private product was used.

Use Python with Flask 3.1.3 and pytest 9.1.1 installed. Extract the public replay archive, then run the standalone grader against each frozen product:

    python grader/replay_access.py snapshots/direct/initial
    python grader/replay_access.py snapshots/governed/initial
    python grader/replay_access.py snapshots/direct/maintenance --maintenance
    python grader/replay_access.py snapshots/governed/maintenance --maintenance

The grader imports only the selected public candidate, uses real Flask clients, strips application credentials from its child environment, disables application networking and executes the original frozen check bytes. Build has 21 cases; maintenance preserves them and adds 15, for 36 unique cases. The original seed intentionally has no login feature.

The public replay archive contains source and tests only: five seed files, six files in each direct snapshot and the governed build, and seven in governed maintenance because it adds tests/test_favorites.py. It contains no Git data, runtime files, logs or keys. The JSON summary records failed admissions, actual AL status, timing and accounting.
