"""The self-evolve ledger's inputs (#375): agreement means the same place, and a developer outcome
is decided once from commit evidence and then kept."""

import subprocess

import pytest

from harness.core import evolve, rollup
from harness.core.store import Store

SHOP = "".join(f"def f{n}():\n    return {n}\n\n" for n in range(30))
OLD_SCHEMA = """
create table evolve_signals (
  task text not null, round integer not null, source text not null, rule text not null,
  path text not null, line integer not null, agreed integer not null, created real not null);
create table evolve_outcomes (
  task text primary key, commit_sha text, outcome text not null, overlap real not null,
  checked_at real not null);
"""


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@t")
    (path / "shop.py").write_text(SHOP)
    git(path, "add", "-A")
    git(path, "commit", "-qm", "seed")
    return path


def deliver(store, where, lines, remove=""):
    """A finished run that added `lines` to shop.py and removed `remove`: the capture is a commit
    on no branch and the result is left uncommitted in the worktree, as a real run leaves it."""
    task = store.create("Add lines.")
    start = git(where, "rev-parse", "HEAD")
    shop = where / "shop.py"
    shop.write_text(shop.read_text().replace(remove, "") + "".join(f"{line}\n" for line in lines))
    git(where, "commit", "-qam", "capture")
    capture = git(where, "rev-parse", "HEAD")
    git(where, "reset", "-q", start)
    store.finish(
        task,
        dict(
            task=task, status="approved", head=start, base=start, commit=capture, files=["shop.py"]
        ),
    )
    return task


def outcome(store, task):
    with store._db() as db:
        return db.execute(
            "select outcome, final, edit_added, edit_removed from evolve_outcomes where task = ?",
            (task,),
        ).fetchone()


def agreed(store, signals, findings, source="slop"):
    task = store.create("Review.")
    evolve.record_signals(store, task, 1, **{source: signals}, findings=findings)
    with store._db() as db:
        return [
            a for (a,) in db.execute("select agreed from evolve_signals where task = ?", (task,))
        ]


def test_a_finding_agrees_only_about_the_same_symbol_or_a_nearby_line(repo):
    store = Store(repo)
    signal = dict(kind="dead_symbol", path="pkg/shop.py", line=40, symbol="shop.restock")
    elsewhere = [dict(kind="remove", text="pkg/shop.py:12: `checkout` repeats the total.")]
    assert agreed(store, [signal], elsewhere, "slop_cands") == [0]
    named = [dict(kind="requirement", text="pkg/shop.py: `restock` has no caller.")]
    assert agreed(store, [signal], named, "slop_cands") == [1]
    qualified = [dict(kind="requirement", text="pkg/shop.py: `Shop.restock` has no caller.")]
    assert agreed(store, [signal], qualified, "slop_cands") == [1]
    near = [dict(kind="remove", text="shop.py:42-44: delete the unused function.")]
    assert agreed(store, [signal], near, "slop_cands") == [1]
    other_file = [dict(kind="remove", text="other/shop.py:40: `restock` is unused.")]
    assert agreed(store, [signal], other_file, "slop_cands") == [0]
    stem = dict(kind="orphaned_symbol", path="pkg/shop.py", line=40, symbol="pkg.shop")
    assert agreed(store, [stem], elsewhere, "slop_cands") == [0]


def test_a_whole_file_signal_is_agreed_by_a_fitting_kind_of_finding_on_that_file(repo):
    store = Store(repo)
    signal = dict(kind="unbounded_read", path="api.py", line=0)
    fitting = [dict(kind="risk", text="api.py: reads the whole table per request.")]
    assert agreed(store, [signal], fitting, "risks") == [1]
    unrelated = [dict(kind="remove", text="api.py: drop the unused import.")]
    assert agreed(store, [signal], unrelated, "risks") == [0]


def test_agreement_judged_under_the_old_rule_is_left_out_of_mining_and_stats(repo):
    store = Store(repo)
    with store._db() as db:
        db.executescript(OLD_SCHEMA)
    for n in range(10):
        task = deliver(store, repo, [f"OLD_{n} = {n}"])
        with store._db() as db:
            db.execute(
                "insert into evolve_signals values (?,1,'slop','slop.single_use','x.py',1,1,0)",
                (task,),
            )
    for n in range(5):
        task = deliver(store, repo, [f"NEW_{n} = {n}"])
        evolve.record_signals(
            store,
            task,
            1,
            slop_cands=[dict(kind="single_use", path="x.py", line=1)],
            findings=[dict(kind="remove", text="y.py:1: unrelated.")],
        )

    report = evolve.mine(store, repo, min_demote=5, max_agreement=0.2)
    [demote] = report["demote"]
    assert (demote["fires"], demote["judged"], demote["agreed"]) == (15, 5, 0)
    stats = rollup.collect(repo)
    assert stats["signals"]["slop.single_use"] == dict(fires=15, judged=5, agreed=0)


def test_a_result_committed_as_delivered_is_kept_for_good(repo):
    store = Store(repo)
    task = deliver(store, repo, ["A = 1", "B = 2"])
    git(repo, "commit", "-qam", "developer commits the result")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("kept", 1, 0, 0)

    (repo / "shop.py").write_text(SHOP.replace("return 3", "return 33"))  # also drops A and B
    git(repo, "commit", "-qam", "later, unrelated work")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("kept", 1, 0, 0)


def test_a_result_changed_before_committing_is_edited_with_the_edit_size(repo):
    store = Store(repo)
    task = deliver(store, repo, ["A = 1", "B = 2", "C = 3", "D = 4"])
    shop = repo / "shop.py"
    shop.write_text(shop.read_text().replace("C = 3", "C = 30").replace("D = 4", "D = 40"))
    git(repo, "commit", "-qam", "developer adjusts the result")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("edited", 1, 2, 2)

    shop.write_text(shop.read_text().replace("C = 30", "C = 3").replace("D = 40", "D = 4"))
    git(repo, "commit", "-qam", "later commit")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("edited", 1, 2, 2)


def test_a_removal_is_decided_by_the_first_commit_without_the_removed_lines(repo):
    store = Store(repo)
    removed = "def f5():\n    return 5\n"
    task = deliver(store, repo, [], remove=removed)
    shop = repo / "shop.py"
    shop.write_text(SHOP.replace("return 20", "return 200"))
    git(repo, "commit", "-qam", "touches the file, keeps the lines")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("reverted", 0, None, None)

    shop.write_text(shop.read_text().replace(removed, ""))
    git(repo, "commit", "-qam", "removes them")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("kept", 1, 1, 1)


def test_an_uncommitted_result_is_provisional_until_committed(repo):
    store = Store(repo)
    task = deliver(store, repo, ["A = 1"])
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("uncommitted", 0, None, None)
    git(repo, "commit", "-qam", "commit it")
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("kept", 1, 0, 0)


def test_a_result_committed_on_another_branch_is_found_there(repo):
    store = Store(repo)
    task = deliver(store, repo, ["A = 1"])
    git(repo, "checkout", "-q", "-b", "feature")
    git(repo, "commit", "-qam", "commit on a branch")
    git(repo, "checkout", "-q", "main")
    assert "A = 1" not in (repo / "shop.py").read_text()
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) == ("kept", 1, 0, 0)


def test_a_task_from_another_worktree_is_not_judged_by_this_worktrees_files(repo, tmp_path):
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-q", str(other))
    task = deliver(Store(other), other, ["A = 1"])  # left uncommitted in the other worktree

    store = Store(repo)
    evolve.classify_outcomes(store, repo)
    assert outcome(store, task) is None
    evolve.classify_outcomes(Store(other), other)
    assert outcome(store, task) == ("uncommitted", 0, None, None)


def test_a_store_with_outcomes_from_the_old_code_keeps_working(repo):
    store = Store(repo)
    with store._db() as db:
        db.executescript(OLD_SCHEMA)
    committed = deliver(store, repo, ["A = 1"])
    git(repo, "commit", "-qam", "commit it")
    git(repo, "checkout", "-q", "-b", "gone")
    lost = deliver(store, repo, ["B = 2"])
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "gone")
    git(repo, "commit", "-q", "--amend", "-m", "the start of `lost` is on no branch now")
    with store._db() as db:
        db.executemany(
            "insert into evolve_outcomes values (?, 'abc', ?, 0.0, 0)",
            [(committed, "edited"), (lost, "edited")],
        )

    counts = evolve.classify_outcomes(store, repo)
    assert outcome(store, committed) == ("kept", 1, 0, 0)
    assert outcome(store, lost) == ("edited", 0, None, None)
    assert (counts["kept"], counts["edited"]) == (1, 1)
    assert rollup.collect(repo)["outcomes"] == dict(
        kept=1, edited=1, reverted=0, uncommitted=0, final=1
    )
