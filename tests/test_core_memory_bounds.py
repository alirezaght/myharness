"""The governed memory is bounded where it is written (#375): a cap per file and per repository,
an age limit for resolved findings, and the developer's decisions kept whatever the pressure."""

import json
import sqlite3
import subprocess

import pytest
from test_core_executor import execute
from test_core_executor import repo as runner  # noqa: F401 - the stand-in CLI fixture

from harness.core import cli, context, evolve
from harness.core.store import Store

DAY = 86400
FILES = ("shop.py", "cart.py", "till.py")


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


def new_repo(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@t")
    for name in FILES:
        (path / name).write_text(f"def {name[:-3]}():\n    return 1\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "seed")
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return new_repo(tmp_path / "repo")


def run(store, repo, name, files=("shop.py",), *, decide=None, account=None, resolved=(), open_=()):
    """One finished run written to memory the way the executor writes it: the change `name`, the
    developer's clarification, the writer's account, and the findings raised."""
    task = store.create(f"Change {name}.")
    if decide:
        store.amend(task, decide)
    result = dict(
        status="approved",
        commit=git(repo, "rev-parse", "HEAD"),
        files=list(files),
        open_findings=list(open_),
        root_cause=account,
    )
    raised = [("mutants", text, None) for text in (*resolved, *open_)]
    context.remember(store, repo, task, store.get(task)["spec"], result, raised)
    return task


def held(store, path=None):
    """The texts of the memory rows held, oldest first: all of them, or those naming `path`."""
    query, params = "select text from context_memory m", ()
    if path:
        query += (
            " where m.id in (select memory_id from context_memory_paths "
            "where scope = 'file' and path = ?)"
        )
        params = (path,)
    with store._db() as db:
        return [text for (text,) in db.execute(query + " order by m.id", params)]


def backdate(store, task, days):
    with store._db() as db:
        db.execute(
            "update context_memory set created = created - ? where task = ?", (days * DAY, task)
        )


def recalled(store, repo, path):
    blobs = {path: git(repo, "rev-parse", f"HEAD:{path}")}
    return context.recall(store, {path}, blobs)


def test_a_files_rows_stay_at_the_cap_and_every_developer_decision_survives(repo):
    store = Store(repo)
    run(store, repo, "cart", ["cart.py"], resolved=["cart r1", "cart r2"])
    for n in range(14):
        run(
            store,
            repo,
            f"shop {n}",
            decide=f"Decision {n}." if n % 3 == 0 else None,
            account=f"CHANGE: account {n}",
            resolved=[f"shop r{n}-{i}" for i in range(3)],
        )
        assert len(held(store, "shop.py")) <= context.MEMORY_PER_FILE

    kept = held(store, "shop.py")
    assert len(kept) == context.MEMORY_PER_FILE  # of the 75 rows the runs wrote on the file
    assert [t for t in kept if t.startswith("Decision")] == [
        f"Decision {n}." for n in (0, 3, 6, 9, 12)
    ]
    # the newest run is whole; a file under its cap lost nothing to its neighbour's pressure
    assert kept[-5:] == ["Change shop 13.", "CHANGE block: CHANGE: account 13"] + [
        f"shop r13-{i}" for i in range(3)
    ]
    assert held(store, "cart.py") == ["Change cart.", "cart r1", "cart r2"]


def test_a_long_list_of_places_is_cut_before_any_other_field_of_the_account(repo):
    from harness.core import parsing

    account = parsing.analysis(
        "CHANGE:\n- PLACE: shop.py\n- OWNER: the shop\n- CHANGE: erase in each store\n"
        "- REUSE: `erase()`\n- PLACES:\n"
        + "".join(f"  - store {n}: the rows of the person are deleted\n" for n in range(60))
        + "- CHOICE: the owner-side fix\n- OPTIONS: the owner or a flag"
    )
    store = Store(repo)
    run(store, repo, "erasure", account=account)
    row = held(store)[-1]
    # the row is cut at its limit, and the cut falls in the list: the fields of the change stay
    assert len(row) == 600 and row.startswith("CHANGE block: PLACE: shop.py\nOWNER: the shop\n")
    assert (
        "\nCHANGE: erase in each store\nREUSE: `erase()`\nCHOICE: the owner-side fix\n"
        "OPTIONS: the owner or a flag\nPLACES: - store 0: the rows of the person are deleted - "
    ) in row


def test_under_pressure_resolved_findings_go_first_then_changes_and_accounts_then_open_findings(
    repo, monkeypatch
):
    monkeypatch.setattr(context, "MEMORY_PER_FILE", 6)
    store = Store(repo)
    run(store, repo, "A", resolved=["A r1", "A r2"], open_=["A open"])
    run(store, repo, "B", resolved=["B r1"], open_=["B open"])
    # seven rows on a file that keeps six: the oldest resolved finding goes, nothing else
    assert held(store) == ["Change A.", "A r2", "A open", "Change B.", "B r1", "B open"]

    run(store, repo, "C", open_=["C open"])
    # the remaining resolved findings go, the older first, before any change or open finding
    assert held(store) == ["Change A.", "A open", "Change B.", "B open", "Change C.", "C open"]

    run(store, repo, "D", open_=["D open"])
    # no resolved finding is left: the oldest changes go, and every open finding stays
    assert held(store) == ["A open", "B open", "Change C.", "C open", "Change D.", "D open"]

    run(store, repo, "E", account="CHANGE: account E", open_=["E open"])
    # a change and a writer's account are one rank, oldest first
    assert held(store) == [
        "A open",
        "B open",
        "C open",
        "D open",
        "CHANGE block: CHANGE: account E",
        "E open",
    ]

    run(store, repo, "F", open_=["F open"])
    assert held(store) == ["A open", "B open", "C open", "D open", "E open", "F open"]

    run(store, repo, "G", open_=["G open"])
    # only open findings are left to give: the oldest goes
    assert held(store) == ["B open", "C open", "D open", "E open", "F open", "G open"]


def test_items_of_a_reverted_task_go_before_others_of_their_rank_and_not_before_a_lower_rank(
    repo, monkeypatch
):
    monkeypatch.setattr(context, "MEMORY_PER_FILE", 4)
    store = Store(repo)
    run(store, repo, "A", resolved=["A r"])
    reverted = run(store, repo, "B", resolved=["B r"])
    evolve._ensure(store)
    with store._db() as db:
        db.execute(
            "insert into evolve_outcomes (task, commit_sha, outcome, overlap, checked_at) "
            "values (?, null, 'reverted', 0.0, 0)",
            (reverted,),
        )

    run(store, repo, "C", resolved=["C r"])
    # both older resolved findings go; the reverted task's change is of a later rank and stays
    assert held(store) == ["Change A.", "Change B.", "Change C.", "C r"]

    run(store, repo, "D", open_=["D open"])
    # among the changes the reverted task's goes first, though the change of A is older
    assert held(store) == ["Change A.", "Change C.", "Change D.", "D open"]


def test_a_reverted_tasks_resolved_finding_goes_before_an_older_one_of_a_kept_task(
    repo, monkeypatch
):
    monkeypatch.setattr(context, "MEMORY_PER_FILE", 5)
    store = Store(repo)
    run(store, repo, "A", resolved=["A r"])
    reverted = run(store, repo, "B", resolved=["B r"])
    evolve._ensure(store)
    with store._db() as db:
        db.execute(
            "insert into evolve_outcomes (task, commit_sha, outcome, overlap, checked_at) "
            "values (?, null, 'reverted', 0.0, 0)",
            (reverted,),
        )
    run(store, repo, "C", open_=["C open"])
    assert held(store) == ["Change A.", "A r", "Change B.", "Change C.", "C open"]


def test_an_old_resolved_finding_is_removed_under_the_caps_and_a_decision_as_old_stays(repo):
    store = Store(repo)
    old = run(
        store,
        repo,
        "old",
        decide="Old decision.",
        account="CHANGE: old account",
        resolved=["old resolved"],
        open_=["old open"],
    )
    backdate(store, old, context.RESOLVED_FINDING_DAYS + 1)
    recent = run(store, repo, "recent", resolved=["recent resolved"])
    backdate(store, recent, context.RESOLVED_FINDING_DAYS - 1)

    run(store, repo, "cart", ["cart.py"], resolved=["cart resolved"])  # a write on another file

    assert held(store) == [
        "Change old.",
        "Old decision.",
        "CHANGE block: CHANGE: old account",
        "old open",
        "Change recent.",
        "recent resolved",
        "Change cart.",
        "cart resolved",
    ]


def test_the_repository_cap_removes_the_least_valuable_rows_of_any_file(repo, monkeypatch):
    monkeypatch.setattr(context, "MEMORY_PER_REPOSITORY", 10)
    store = Store(repo)
    run(store, repo, "shop", decide="Shop decision.", resolved=["shop r1", "shop r2"])
    run(store, repo, "cart", ["cart.py"], resolved=["cart r"], open_=["cart open"])
    run(store, repo, "till", ["till.py"], resolved=["till r"], open_=["till open"])
    assert len(held(store)) == 10

    run(store, repo, "shop 2", open_=["shop open"])
    assert "shop r1" not in held(store) and "shop r2" not in held(store)

    run(store, repo, "till 2", ["till.py"], open_=["till open 2"])
    # the write named till.py; the oldest resolved finding left is the one of cart.py
    assert held(store) == [
        "Change shop.",
        "Shop decision.",
        "Change cart.",
        "cart open",
        "Change till.",
        "till open",
        "Change shop 2.",
        "shop open",
        "Change till 2.",
        "till open 2",
    ]


def test_a_kind_or_source_pruning_does_not_know_is_left_alone(repo, monkeypatch):
    monkeypatch.setattr(context, "MEMORY_PER_FILE", 2)
    monkeypatch.setattr(context, "MEMORY_PER_REPOSITORY", 2)
    store = Store(repo)
    task = run(store, repo, "first")
    unknown = [
        ("verification", "harness", "resolved", "uv run pytest -q"),
        ("decision", "team", "agreed", "A decision from a source added later."),
    ]
    with store._db() as db:
        for kind, source, status, text in unknown:
            row = db.execute(
                "insert into context_memory (task, kind, source, text, paths, blobs, commit_sha, "
                "status, created) values (?,?,?,?,?,'{}',null,?,0)",
                (task, kind, source, text, json.dumps(["shop.py"]), status),
            )
            db.execute(
                "insert into context_memory_paths values (?, 'shop.py', 'file')", (row.lastrowid,)
            )

    run(store, repo, "second", resolved=["second r"], open_=["second open"])

    # over both caps and written at the epoch, yet every row pruning may remove went instead
    assert held(store) == [text for *_, text in unknown]


def test_a_row_naming_two_files_counts_for_each_and_is_removed_whole(repo, monkeypatch):
    monkeypatch.setattr(context, "MEMORY_PER_FILE", 3)
    store = Store(repo)
    run(store, repo, "both", ["shop.py", "cart.py"], open_=["shop.py:1: only the shop"])
    assert held(store, "cart.py") == ["Change both."]
    assert held(store, "shop.py") == ["Change both.", "shop.py:1: only the shop"]

    run(store, repo, "shop", open_=["shop.py:2: again"])

    # shop.py was one over; its least valuable row named cart.py too and left both files
    assert held(store, "shop.py") == [
        "shop.py:1: only the shop",
        "Change shop.",
        "shop.py:2: again",
    ]
    assert held(store, "cart.py") == [] and recalled(store, repo, "cart.py") == []


def test_the_path_index_holds_no_row_for_a_removed_item(repo, monkeypatch):
    monkeypatch.setattr(context, "MEMORY_PER_FILE", 3)
    store = Store(repo)
    run(store, repo, "A", open_=["A open 1", "A open 2"])
    run(store, repo, "B", resolved=["B resolved"])  # written last, and the first row to go
    assert held(store) == ["A open 1", "A open 2", "Change B."]
    with store._db() as db:
        indexed = {i for (i,) in db.execute("select memory_id from context_memory_paths")}
        rows = {i for (i,) in db.execute("select id from context_memory")}
    assert indexed == rows

    # the next row may be given the removed row's id: it must not be found under the old paths
    run(store, repo, "cart", ["cart.py"])
    assert [m["text"] for m in recalled(store, repo, "cart.py")] == ["Change cart."]
    assert "Change cart." not in [m["text"] for m in recalled(store, repo, "shop.py")]
    assert held(store, "shop.py") == ["A open 1", "A open 2", "Change B."]


def test_recall_still_returns_the_newest_decisions_and_findings_after_pruning(repo):
    store = Store(repo)
    for n in range(12):
        run(
            store,
            repo,
            f"shop {n}",
            decide=f"Decision {n}." if n in (0, 11) else None,
            resolved=[f"r{n}-{i}" for i in range(3)],
            open_=[f"open {n}"],
        )
    kept = held(store, "shop.py")
    assert len(kept) == context.MEMORY_PER_FILE and "r0-0" not in kept  # 62 rows were written

    memory = recalled(store, repo, "shop.py")

    assert [(m["kind"], m["source"], m["text"]) for m in memory[:2]] == [
        ("decision", "developer", "Decision 11."),
        ("decision", "developer", "Decision 0."),
    ]
    findings = memory[2:]
    assert len(findings) == 6 and {m["kind"] for m in findings} == {"finding"}
    # the newest run's findings, resolved and open, then the run before it
    assert {m["text"]: m["status"] for m in findings[:4]} == {
        "r11-0": "resolved",
        "r11-1": "resolved",
        "r11-2": "resolved",
        "open 11": "open",
    }
    assert {m["text"] for m in findings[4:]} <= {"r10-0", "r10-1", "r10-2", "open 10"}


def test_a_read_only_store_is_not_pruned_and_raises_nothing(repo):
    store = Store(repo)
    old = run(store, repo, "old", resolved=["old resolved"])
    backdate(store, old, context.RESOLVED_FINDING_DAYS + 1)
    before = store.path.read_bytes()

    assert context.prune(Store(repo, read_only=True), ["shop.py"]) == 0

    assert store.path.read_bytes() == before
    assert held(store) == ["Change old.", "old resolved"]
    # the same rows through a store opened for writing: there was something to remove
    assert context.prune(store, ["shop.py"]) == 1
    assert held(store) == ["Change old."]


def test_a_pruning_error_is_a_note_and_the_run_and_its_memory_stand(runner, monkeypatch):  # noqa: F811
    def locked(store, paths=()):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(context, "prune", locked)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, started = execute(runner)

    result = started.execute()

    assert result["status"] == "approved"
    [note] = [n for n in result["notes"] if n["code"] == "context_unavailable"]
    assert "memory not pruned: database is locked" in note["detail"]
    assert json.loads(store.get(task)["result"])["notes"] == result["notes"]
    with store._db() as db:
        (written,) = db.execute(
            "select count(*) from context_memory where task = ?", (task,)
        ).fetchone()
    assert written >= 1 and f"{written} item(s) written" in note["detail"]


def stats(capsys, *argv):
    assert cli.main(["stats", "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_stats_reports_the_memory_rows_by_kind(repo, capsys):
    store = Store(repo)
    old = run(store, repo, "old", decide="Keep it.", resolved=["old r"])
    backdate(store, old, 30)
    run(store, repo, "new", account="CHANGE: account", resolved=["r1", "r2"], open_=["open"])

    report = stats(capsys, "--repository", str(repo))
    assert report["memory"] == dict(total=8, by_kind=dict(change=2, decision=2, finding=4))

    # with a time limit, the rows written in that time
    recent = stats(capsys, "--repository", str(repo), "--since", "7")
    assert recent["memory"] == dict(total=5, by_kind=dict(change=1, decision=1, finding=3))

    assert cli.main(["stats", "--repository", str(repo)]) == 0
    text = capsys.readouterr().out
    section = text[text.index("memory (rows by kind)") : text.index("by_version")].split("\n")
    assert [line.split() for line in section[1:-1]] == [
        ["total", "8"],
        ["change", "2"],
        ["decision", "2"],
        ["finding", "4"],
    ]
    assert "Keep it." not in text and "old r" not in text


def test_stats_adds_the_stores_up_and_reads_one_without_a_memory_table(repo, tmp_path, capsys):
    run(Store(repo), repo, "first", resolved=["r"])
    other = new_repo(tmp_path / "other")
    run(Store(other), other, "second", open_=["open"])
    bare = new_repo(tmp_path / "bare")
    Store(bare).create("Recorded, never run.")  # a store from before any memory was written

    assert stats(capsys, "--repository", str(bare))["memory"] == dict(total=0, by_kind={})
    report = stats(capsys, "--all", "--repository", str(tmp_path))
    assert report["memory"] == dict(total=4, by_kind=dict(change=2, finding=2))
