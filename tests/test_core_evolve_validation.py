"""Self-evolve proposals (#375): a rule is validated on tasks it was not mined from, and carries
the tasks it came from and the date to look at it again."""

import json
import subprocess
from datetime import UTC, date, datetime, timedelta

import pytest

from harness.core import cli, evolve, risk
from harness.core.store import Store

RULES = ".myharness/rules.json"


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


def make_repo(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@t")
    (path / "app.py").write_text("START = 0\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "seed")
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return make_repo(tmp_path / "repo")


def run(store, at, line, finding=None, *, captured=True):
    """A finished run recorded at time `at` whose diff adds `line`; `finding` is its reviewer
    finding. Without `captured` its result names no commits to replay."""
    repo = store.repo
    task = store.create("Change the app.")
    base = git(repo, "rev-parse", "HEAD")
    app = repo / "app.py"
    app.write_text(app.read_text() + line + "\n")
    git(repo, "commit", "-qam", "change")
    result = dict(
        task=task,
        status="needs_attention" if finding else "approved",
        files=["app.py"],
        findings=[dict(kind="risk", text=finding)] if finding else [],
    )
    if captured:
        result.update(head=base, base=base, commit=git(repo, "rev-parse", "HEAD"))
    store.finish(task, result)
    with store._db() as db:
        db.execute("update tasks set created = ? where id = ?", (at, task))
    return task


def flagged(store, at, call="raw_sql", **kwargs):
    text = f"app.py:{at}: avoid calling `{call}` without the tenant filter"
    return run(store, at, f"rows_{at} = {call}('q')", text, **kwargs)


def checklist(store, at):
    return run(store, at, f"x_{at} = 1", "Validate tenant ownership in every handler.")


def branches(repo):
    return git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()


def recorded(store):
    """The proposal records in the history, by id."""
    with store._db() as db:
        rows = db.execute("select id, detail from evolve_history").fetchall()
    return {pid: json.loads(detail) for pid, detail in rows}


def propose(store, **mining):
    report = evolve.mine(store, store.repo, **mining)
    return evolve.propose(store, store.repo, report, create_branch=True)


def in_days(n):
    return (datetime.now(UTC).date() + timedelta(days=n)).isoformat()


# -- validation on tasks the rule has not seen ----------------------------------------------------
def test_a_pattern_that_also_hits_newer_tasks_is_proposed_with_both_sets(repo):
    store = Store(repo)
    # Recorded out of order: age decides the split, not the order of the rows or the ids.
    tasks = {at: flagged(store, at) for at in (6, 2, 4, 1, 5, 3)}
    clean = [run(store, 10 + n, f"ok_{n} = {n}") for n in range(2)]

    [item] = propose(store)

    assert item["status"] == "proposed"
    assert item["branch"] in branches(repo)
    replay = recorded(store)[item["id"]]["replay"]
    assert replay["mined_tasks"] == [tasks[at] for at in (1, 2, 3, 4)]
    assert replay["held_out_tasks"] == [tasks[at] for at in (5, 6)]
    assert (replay["mined_hits"], replay["mined_total"]) == (4, 4)
    assert (replay["held_out_hits"], replay["held_out_total"]) == (2, 2)
    assert (replay["clean_hits"], replay["clean_total"]) == (0, len(clean))
    assert replay["false_alarm_rate"] == 0.0


@pytest.mark.parametrize("newer_hits, status", [(1, "proposed"), (0, "rejected_replay")])
def test_a_pattern_must_hit_half_of_the_held_out_tasks(repo, newer_hits, status):
    store = Store(repo)
    for at in range(1, 5):
        flagged(store, at)
    for n in range(2):  # the same finding, on code the mined pattern may not match
        flagged(store, 5 + n, "raw_sql" if n < newer_hits else "execute_text")

    [item] = propose(store)

    assert item["status"] == status
    replay = item["replay"]
    assert (replay["mined_hits"], replay["mined_total"]) == (4, 4)
    assert (replay["held_out_hits"], replay["held_out_total"]) == (newer_hits, 2)
    proposed = status == "proposed"
    assert (len(branches(repo)) > 1) is proposed
    assert bool(recorded(store)) is proposed


def test_newer_tasks_do_not_shape_the_pattern(repo):
    store = Store(repo)
    # Over all six tasks `newer_call` is named most; over the older four it is `older_call`.
    calls = ("older_call", "older_call", "newer_call", "third_call", "newer_call", "newer_call")
    for at, call in enumerate(calls, 1):
        flagged(store, at, call)

    [candidate] = evolve.mine(store, repo)["promote"]

    assert candidate["pattern"] == "older_call"


def test_a_pattern_that_fires_on_approved_tasks_is_still_rejected(repo):
    store = Store(repo)
    for at in range(1, 4):
        flagged(store, at)
    run(store, 10, "fine = raw_sql('constant')")

    [item] = propose(store)

    assert item["status"] == "rejected_replay"
    assert item["replay"]["held_out_hits"] == 1
    assert item["replay"]["false_alarm_rate"] == 1.0
    assert branches(repo) == ["main"]


def test_a_candidate_without_a_newer_task_needs_evidence_and_gets_no_branch(repo, capsys):
    store = Store(repo)
    flagged(store, 1)
    flagged(store, 2)

    argv = ["evolve", "--repository", str(repo), "--propose", "--branch", "--min-promote", "2"]
    assert cli.main(argv) == 0

    out = capsys.readouterr().out
    assert "needs_evidence" in out
    assert "recurred in 2 tasks; none after the rule could have been mined" in out
    assert branches(repo) == ["main"]
    assert recorded(store) == {}


def test_held_out_tasks_without_a_captured_diff_are_not_a_measurement(repo):
    store = Store(repo)
    flagged(store, 1)
    flagged(store, 2)
    flagged(store, 3, captured=False)

    [item] = propose(store)

    assert item["status"] == "needs_evidence"
    assert "no held-out task has a captured diff" in item["missing"]
    assert branches(repo) == ["main"]


def test_a_core_rule_is_replayed_in_every_repository_it_was_mined_from(repo, tmp_path):
    store, other = Store(repo), Store(make_repo(tmp_path / "other"))
    flagged(store, 1)
    flagged(store, 2)
    newest = flagged(other, 3)

    [item] = propose(store, cross_repo=True)

    assert (item["scope"], item["status"]) == ("core", "proposed")
    assert item["replay"]["held_out_tasks"] == [newest]
    assert (item["replay"]["held_out_hits"], item["replay"]["held_out_total"]) == (1, 1)


def test_a_checklist_candidate_is_recorded_as_recurrence_only(repo):
    store = Store(repo)
    tasks = [checklist(store, at) for at in (1, 2, 3)]

    [item] = propose(store)

    assert item["status"] == "proposed"
    record = recorded(store)[item["id"]]
    assert record["evidence"] == "recurrence only"
    assert record["replay"] is None
    assert record["recurrence"] == dict(tasks=3, first_task=tasks[0], last_task=tasks[-1])
    line = evolve.format_proposal(item)
    assert "recurrence only" in line and "validated" not in line


def noisy(store, votes, rule="single_use"):
    """One judged alarm per vote, oldest first: 1 is an alarm the reviewer agreed with."""
    for at, vote in enumerate(votes, 1):
        task = store.create("Review.")
        evolve.record_signals(
            store,
            task,
            1,
            slop_cands=[dict(kind=rule, path="app.py", line=1)],
            findings=[dict(kind="remove", text="app.py:1: unused.")] if vote else [],
        )
        with store._db() as db:
            db.execute("update evolve_signals set created = ? where task = ?", (at, task))


@pytest.mark.parametrize(
    "votes, status",
    [
        ([0] * 10, "proposed"),
        ([0] * 9 + [1], "needs_evidence"),  # 10% overall, but the newer half is at 20%
        ([1] + [0] * 9, "needs_evidence"),
    ],
)
def test_a_noisy_check_is_demoted_only_when_both_halves_are_noisy(repo, votes, status):
    store = Store(repo)
    noisy(store, votes)

    [item] = propose(store)

    assert item["status"] == status
    if status == "needs_evidence":
        assert f"older {sum(votes[:5])}/5, newer {sum(votes[5:])}/5" in item["missing"]
        assert recorded(store) == {}


# -- incident and review date ---------------------------------------------------------------------
def test_a_proposal_and_its_rule_carry_the_incident_and_review_date_and_the_rule_fires(repo):
    store = Store(repo)
    before = in_days(90)
    tasks = [flagged(store, at) for at in range(1, 6)]

    [item] = propose(store)

    due = item["review_after"]
    assert before <= due <= in_days(90)
    saved = json.loads((store.root / "evolve" / f"{item['id']}.json").read_text())
    for record in (saved, recorded(store)[item["id"]]):
        assert record["review_after"] == due
        assert record["incident"]["tasks"] == tasks
        assert len(record["incident"]["examples"]) == 3
        assert all("raw_sql" in e and "\n" not in e for e in record["incident"]["examples"])

    git(repo, "merge", "-q", item["branch"])  # the owner adopts it
    [rule] = json.loads((repo / RULES).read_text())["rules"]
    assert rule["incident"]["tasks"] == tasks
    assert "raw_sql" in rule["incident"]["reason"] and "\n" not in rule["incident"]["reason"]
    assert rule["review_after"] == due

    # A rule past its date keeps firing.
    (repo / RULES).write_text(
        json.dumps(dict(version=1, rules=[dict(rule, review_after="2020-01-01")]))
    )
    git(repo, "commit", "-qam", "age the rule")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("again = raw_sql('q')\n")
    git(repo, "commit", "-qam", "use it")
    fired = risk.signals(repo, base, git(repo, "rev-parse", "HEAD"))
    assert rule["id"] in [s.get("rule") for s in fired]


def test_a_learned_agents_line_carries_them_and_stays_in_its_section(repo):
    store = Store(repo)
    (repo / "AGENTS.md").write_text(
        "# Agents\n\n## Harness learned rules\n\n- Old line.\n\n## Release\n\n- Tag it.\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "agents")
    tasks = [checklist(store, at) for at in (1, 2, 3)]

    [item] = propose(store)
    git(repo, "merge", "-q", item["branch"])

    learned, release = (repo / "AGENTS.md").read_text().split("## Release")
    note = f"(from tasks {', '.join(tasks)}; review after {item['review_after']})"
    [line] = [row for row in learned.splitlines() if "tenant ownership" in row]
    assert line.startswith("- ") and line.endswith(note)
    assert release == "\n\n- Tag it.\n"
    # The report reads the line back: dated, so only the line without a date is due.
    due = evolve.mine(store, repo)["review_due"]
    assert [(r["rule"], r["review_after"]) for r in due] == [("Old line.", None)]


def test_the_report_lists_rules_past_their_date_undated_and_with_low_agreement(repo, capsys):
    store = Store(repo)
    dates = {
        "repo.past": in_days(-1),
        "repo.undated": None,
        "repo.current": date.max.isoformat(),
        "repo.agreed": date.max.isoformat(),
    }
    rules = [
        dict(id=rid, pattern="x", **({"review_after": due} if due else {}))
        for rid, due in dates.items()
    ]
    (repo / ".myharness").mkdir()
    (repo / RULES).write_text(json.dumps(dict(version=1, rules=rules)))
    for rid, finding in (("repo.current", "app.py:90: other."), ("repo.agreed", "app.py:1: yes.")):
        for _ in range(5):
            evolve.record_signals(
                store,
                store.create("Review."),
                1,
                risks=[dict(kind="repo_rule", rule=rid, path="app.py", line=1)],
                findings=[dict(kind="risk", text=finding)],
            )

    assert cli.main(["evolve", "--repository", str(repo), "--report", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert {r["rule"]: r["review_after"] for r in report["review_due"]} == {
        "repo.past": dates["repo.past"],
        "repo.undated": None,
    }
    [low] = report["low_agreement"]
    assert (low["rule"], low["agreed"], low["judged"]) == ("repo.current", 0, 5)

    assert cli.main(["evolve", "--repository", str(repo), "--report"]) == 0
    text = capsys.readouterr().out
    assert f"repo.past [{RULES}] review after {dates['repo.past']}" in text
    assert f"repo.undated [{RULES}] undated" in text
    assert f"repo.current [{RULES}] (0/5 agreed, 0%)" in text
    assert "repo.agreed" not in text
