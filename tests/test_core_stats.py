"""The run receipt names what was used, and `harness stats` rolls the recorded runs up (#372)."""

import json
import shutil
import subprocess
import time

import pytest
from test_core_executor import execute, repo  # noqa: F401 - the stand-in CLI fixture

import harness
from harness.core import cli, context, evolve, rollup
from harness.core.stops import Stop
from harness.core.store import Store


def test_the_receipt_names_the_models_the_run_ended_on(repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(
        repo, writer_model="w-model", writer_effort="low", reviewer_model="unavailable"
    )
    result = run.execute()
    assert result["status"] == "approved"
    assert "reviewer_fallback" in {n["code"] for n in result["notes"]}
    used = dict(
        harness_version=harness.__version__,
        host="claude",
        reviewer_host="claude",
        writer_model="w-model",
        writer_effort="low",
        reviewer_model="default",
        reviewer_effort="medium",
    )
    assert {k: result[k] for k in used} == used
    recorded = json.loads(store.get(task)["result"])
    assert {k: recorded[k] for k in used} == used
    receipt = json.loads((store.folder(task) / "result.json").read_text())
    assert {k: receipt[k] for k in used} == used


def test_a_stopped_run_records_what_it_used(repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_WRITER_FAIL_ON", "1")
    store, task, run = execute(repo, writer_model="w-model")
    with pytest.raises(Stop):
        run.execute()
    recorded = json.loads(store.get(task)["result"])
    assert recorded["status"] == "stopped"
    assert recorded["harness_version"] == harness.__version__
    assert (recorded["host"], recorded["writer_model"]) == ("claude", "w-model")
    assert recorded["reviewer_model"] is not None and recorded["reviewer_effort"] == "medium"


def test_a_run_without_a_review_records_no_reviewer_model(repo, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo, reviewer_executable=str(tmp_path / "missing-reviewer"))
    assert run.execute()["review"] is None
    recorded = json.loads(store.get(task)["result"])
    receipt = json.loads((store.folder(task) / "result.json").read_text())
    for result in (recorded, receipt):
        assert result["reviewer_model"] is None and result["reviewer_effort"] is None
        assert result["host"] == result["reviewer_host"] == "claude"


def git_repo(path):
    path.mkdir(parents=True)
    for argv in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "seed"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv], cwd=path, check=True
        )
    return path


def usage(writer, reviewers, parts):
    sessions = {"writer": dict(tokens=writer)}
    sessions.update({f"reviewer{i}": dict(tokens=t) for i, t in enumerate(reviewers, 1)})
    breakdown = dict(zip(("input", "cache_write", "cache_read", "output"), parts, strict=True))
    return dict(tokens=sum(parts), breakdown=breakdown, sessions=sessions)


def seed(store, status, result, age_days=0):
    task = store.create("request text that must not be printed")
    result = dict(result, task=task, status=status)
    with store._db() as db:
        db.execute(
            "update tasks set status=?, result=?, created=? where id=?",
            (status, json.dumps(result), time.time() - age_days * 86400, task),
        )
    return task


def stats(capsys, *argv):
    assert cli.main(["stats", "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def note(code):
    return dict(code=code, kind="advisory", detail="finding text src/secret.py")


def test_stats_counts_status_notes_review_rounds_and_usage(tmp_path, state, capsys):
    path = git_repo(tmp_path / "repo")
    store = Store(path)
    known = dict(harness_version="0.5.31", host="claude")
    a = seed(
        store,
        "approved",
        dict(known, rounds=1, review="APPROVE", notes=[], seconds=10)
        | dict(usage=usage(60, [40], (50, 10, 30, 10))),
    )
    b = seed(
        store,
        "approved",
        dict(known, host="codex", rounds=2, review="APPROVE", seconds=30)
        | dict(notes=[note("reviewer_fallback")], usage=usage(200, [100], (150, 50, 50, 50))),
    )
    c = seed(
        store,
        "needs_attention",
        dict(known, rounds=3, review="REQUEST_CHANGES", seconds=20)
        | dict(notes=[note("rounds_exhausted"), note("review_partial")])
        | dict(usage=usage(150, [30, 20], (100, 0, 80, 20))),
    )
    seed(  # recorded before the receipt named a version or host
        store,
        "needs_attention",
        dict(rounds=1, review=None, seconds=40, usage=usage(300, [100], (200, 40, 120, 40)))
        | dict(notes=[note("review_unverified"), note("review_unverified")]),
    )
    seed(store, "stopped", dict(known, round=1, seconds=5, notes=[note("writer_fallback")]))
    old = seed(store, "approved", dict(known, rounds=1, review="APPROVE", seconds=99), age_days=30)
    store.create("still waiting")  # no result: not counted
    evolve._ensure(store)
    with store._db() as db:
        db.executemany(
            "insert into evolve_signals values (?,1,'risk',?,'x.py',1,?,0,?)",
            [
                (t, "n_plus_one", agreed, evolve.AGREEMENT_RULE)
                for t, agreed in ((a, 1), (c, 0), (old, 1))
            ],
        )
        db.executemany(
            "insert into evolve_outcomes (task, commit_sha, outcome, overlap, checked_at) "
            "values (?,'abc',?,1.0,0)",
            [(a, "kept"), (b, "edited"), (old, "reverted")],
        )

    report = stats(capsys, "--repository", str(path), "--since", "7")

    assert report["runs"] == dict(total=5, approved=2, needs_attention=2, stopped=1)
    assert report["notes"] == {
        "review_partial": dict(approved=0, needs_attention=1, stopped=0),
        "review_unverified": dict(approved=0, needs_attention=1, stopped=0),
        "reviewer_fallback": dict(approved=1, needs_attention=0, stopped=0),
        "rounds_exhausted": dict(approved=0, needs_attention=1, stopped=0),
        "writer_fallback": dict(approved=0, needs_attention=0, stopped=1),
    }
    assert report["review"] == dict(
        with_verdict=3,
        without_verdict=2,
        review_partial=1,
        reviewer_fallback=1,
        review_unverified=1,
    )
    assert report["rounds"] == dict(
        by_rounds={"1": 3, "2": 1, "3": 1}, two_or_more=2, two_or_more_approved=1
    )
    assert report["usage"] == dict(
        tokens_per_run=dict(median=250, p90=400),
        seconds_per_run=dict(median=20, p90=40),
        tokens_by_role=dict(writer=0.71, reviewer=0.29),
        tokens_by_part=dict(input=0.5, cache_write=0.1, cache_read=0.28, output=0.12),
        tokens_per_approved_run=500,
    )
    assert report["signals"] == {"n_plus_one": dict(fires=2, judged=2, agreed=1)}
    assert report["outcomes"] == dict(kept=1, edited=1, reverted=0, uncommitted=0, final=0)
    assert report["by_version"] == {
        "0.5.31": dict(approved=2, needs_attention=1, stopped=1),
        "unknown": dict(approved=0, needs_attention=1, stopped=0),
    }
    assert report["by_host"]["codex"] == dict(approved=1, needs_attention=0, stopped=0)
    assert report["by_host"]["unknown"] == dict(approved=0, needs_attention=1, stopped=0)

    assert cli.main(["stats", "--repository", str(path)]) == 0
    text = capsys.readouterr().out
    assert "rounds_exhausted" in text and "n_plus_one" in text
    assert "request text" not in text and "secret.py" not in text


def test_a_read_only_store_without_evolve_tables_is_read_and_left_unchanged(
    tmp_path, state, capsys
):
    path = git_repo(tmp_path / "repo")
    store = Store(path)
    seed(store, "approved", dict(rounds=1, review="APPROVE", notes=[], seconds=3))
    files = sorted(store.root.rglob("*"))
    before = {p: p.read_bytes() for p in files if p.is_file()}
    modes = {p: p.stat().st_mode for p in [store.root, *files]}
    for p in [store.root, *files]:
        p.chmod(0o555 if p.is_dir() else 0o444)
    try:
        report = stats(capsys, "--repository", str(path))
        after = sorted(store.root.rglob("*"))
        assert after == files and {p: p.read_bytes() for p in before} == before
    finally:
        for p, mode in modes.items():
            p.chmod(mode)
    assert report["runs"] == dict(total=1, approved=1, needs_attention=0, stopped=0)
    assert report["by_version"] == {"unknown": dict(approved=1, needs_attention=0, stopped=0)}
    assert report["signals"] == {} and report["outcomes"]["kept"] == 0


def test_all_reads_each_store_once_and_skips_a_repository_that_is_gone(tmp_path, state, capsys):
    first = git_repo(tmp_path / "first")
    worktree = tmp_path / "first-feature"
    subprocess.run(["git", "worktree", "add", "-q", str(worktree)], cwd=first, check=True)
    gone = git_repo(tmp_path / "gone")
    seed(Store(first), "approved", dict(rounds=1, review="APPROVE", notes=[], seconds=1))
    seed(Store(worktree), "stopped", dict(round=1, notes=[], seconds=1))
    seed(Store(gone), "approved", dict(rounds=1, review="APPROVE", notes=[], seconds=1))
    shutil.rmtree(gone)

    report = stats(capsys, "--all", "--repository", str(tmp_path))

    assert report["runs"] == dict(total=2, approved=1, needs_attention=0, stopped=1)


def versioned_store(tmp_path):
    store = Store(git_repo(tmp_path / "repo"))
    plain = dict(rounds=1, review="APPROVE", notes=[], seconds=1)
    failed = dict(rounds=1, review=None, seconds=1, notes=[note("reviewer_failed")])
    seed(store, "needs_attention", failed)  # recorded before the receipt named a version
    seed(store, "needs_attention", dict(failed, harness_version="0.5.9"))
    seed(store, "needs_attention", dict(failed, harness_version="0.5.39"))
    seed(store, "approved", dict(plain, harness_version="0.5.40"))
    seed(store, "approved", dict(plain, harness_version="0.5.44"))
    seed(store, "needs_attention", dict(plain, harness_version="0.6.0", rounds=2))
    return store


def test_stats_reads_each_side_of_a_release(tmp_path, state, capsys):
    path = str(versioned_store(tmp_path).repo)

    newer = stats(capsys, "--repository", path, "--from-version", "0.5.40")
    older = stats(capsys, "--repository", path, "--before-version", "0.5.40")

    # 0.5.9 is older than 0.5.40 as numbers, though it sorts after it as text.
    assert newer["runs"] == dict(total=3, approved=2, needs_attention=1, stopped=0)
    assert newer["notes"] == {} and newer["review"]["without_verdict"] == 0
    assert list(newer["by_version"]) == ["0.5.40", "0.5.44", "0.6.0"]
    assert newer["rounds"]["two_or_more"] == 1
    assert older["runs"] == dict(total=3, approved=0, needs_attention=3, stopped=0)
    assert older["notes"] == {"reviewer_failed": dict(approved=0, needs_attention=3, stopped=0)}
    assert list(older["by_version"]) == ["unknown", "0.5.9", "0.5.39"]
    both = stats(capsys, "--repository", path)
    assert both["runs"]["total"] == newer["runs"]["total"] + older["runs"]["total"]


def test_the_two_version_bounds_together_give_one_span(tmp_path, state, capsys):
    path = str(versioned_store(tmp_path).repo)
    span = stats(
        capsys, "--repository", path, "--from-version", "0.5.39", "--before-version", "0.5.44"
    )
    assert list(span["by_version"]) == ["0.5.39", "0.5.40"]
    assert span["runs"]["total"] == 2


def test_signals_and_outcomes_follow_the_version_filter(tmp_path, state, capsys):
    store = Store(git_repo(tmp_path / "repo"))
    plain = dict(rounds=1, review="APPROVE", notes=[], seconds=1)
    old = seed(store, "approved", dict(plain, harness_version="0.5.30"))
    new = seed(store, "approved", dict(plain, harness_version="0.5.44"))
    evolve._ensure(store)
    with store._db() as db:
        db.executemany(
            "insert into evolve_signals values (?,1,'risk','n_plus_one','x.py',1,1,0,?)",
            [(old, evolve.AGREEMENT_RULE), (new, evolve.AGREEMENT_RULE)],
        )
        db.executemany(
            "insert into evolve_outcomes (task, commit_sha, outcome, overlap, checked_at) "
            "values (?,'abc',?,1.0,0)",
            [(old, "reverted"), (new, "kept")],
        )
    report = stats(capsys, "--repository", str(store.repo), "--from-version", "0.5.44")
    assert report["signals"] == {"n_plus_one": dict(fires=1, judged=1, agreed=1)}
    assert report["outcomes"]["kept"] == 1 and report["outcomes"]["reverted"] == 0


def test_a_version_that_is_not_numbers_counts_as_recorded_before_any(tmp_path, state, capsys):
    store = Store(git_repo(tmp_path / "repo"))
    plain = dict(rounds=1, review="APPROVE", notes=[], seconds=1)
    seed(store, "approved", dict(plain, harness_version="dev"))
    seed(store, "approved", dict(plain, harness_version="v0.5.44"))
    report = stats(capsys, "--repository", str(store.repo), "--from-version", "0.5.44")
    assert list(report["by_version"]) == ["v0.5.44"]


def test_a_version_bound_that_is_not_a_version_is_refused(tmp_path, state, capsys):
    path = str(Store(git_repo(tmp_path / "repo")).repo)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["stats", "--repository", path, "--from-version", "latest"])
    assert stopped.value.code == 2
    assert "not a version" in capsys.readouterr().err


def test_versions_order_by_their_leading_numbers():
    key = rollup.version_key
    assert key("0.5.9") < key("0.5.40") < key("0.5.44") < key("0.6.0") < key("1.0")
    assert key("v0.5.44") == key(" 0.5.44 ") == key("0.5.44") == key("0.5.44.0")
    # a suffixed release sorts with its numbers, not before every version
    assert key("0.5.44") < key("0.6.0rc1") == key("0.6.0") < key("1.0.0+local")
    for unnamed in (None, "", "dev", "unknown", 5, ["0.5"], "9" * 5000):
        assert key(unnamed) == ()
    assert key("dev") < key("0.0.1")


def test_a_bound_that_is_no_version_is_refused_by_collect_too(tmp_path, state):
    path = Store(git_repo(tmp_path / "repo")).repo
    for bounds in (dict(from_version="dev"), dict(before_version="dev"), dict(from_version="")):
        with pytest.raises(ValueError, match="version"):
            rollup.collect(path, **bounds)


@pytest.mark.parametrize("value", ["1_0", "-1", "-0.5", "0. 5.44", "0.5.44rc1", "vv0.5", "٣.١"])
def test_a_bound_must_be_dotted_numbers(tmp_path, state, capsys, value):
    path = str(Store(git_repo(tmp_path / "repo")).repo)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["stats", "--repository", path, f"--from-version={value}"])
    assert stopped.value.code == 2 and "not a version" in capsys.readouterr().err


def test_an_empty_span_is_said_not_shown_as_zero_runs(tmp_path, state, capsys):
    path = str(versioned_store(tmp_path).repo)
    for low, high in (("0.6.0", "0.5.40"), ("0.5.40", "0.5.40"), ("0.5.40.0", "0.5.40")):
        argv = ["stats", "--repository", path, "--from-version", low, "--before-version", high]
        assert cli.main(argv) == 2
        captured = capsys.readouterr()
        assert captured.out == "" and "no version is both" in captured.err


def test_the_output_names_the_filter_and_memory_is_of_every_version(tmp_path, state, capsys):
    store = versioned_store(tmp_path)
    context._ensure(store)
    with store._db() as db:
        db.executemany(
            "insert into context_memory (task, kind, source, text, paths, blobs, commit_sha, "
            "status, created) values ('t', 'decision', 'team', ?, '[]', '{}', null, 'agreed', ?)",
            [(f"decision {n}", time.time()) for n in range(3)],
        )
    path = str(store.repo)

    newer = stats(capsys, "--repository", path, "--from-version", "0.5.44")
    nothing = stats(capsys, "--repository", path, "--from-version", "9.0")
    assert newer["filter"] == dict(since=None, from_version="0.5.44", before_version=None)
    assert newer["memory"]["total"] == nothing["memory"]["total"] == 3
    assert nothing["runs"]["total"] == 0 and nothing["usage"]["tokens_per_approved_run"] is None

    assert cli.main(["stats", "--repository", path, "--from-version", "9.0"]) == 0
    text = capsys.readouterr().out
    assert "filter" in text and "from_version" in text and "9.0" in text
    assert "memory (rows by kind, of every version)" in text
    assert cli.main(["stats", "--repository", path]) == 0
    plain = capsys.readouterr().out
    assert "filter" not in plain and "memory (rows by kind)" in plain
