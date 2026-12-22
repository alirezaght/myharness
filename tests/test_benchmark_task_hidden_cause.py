"""The hidden-cause seed: a refused booking leaves something behind on three paths, because a
transaction block inside another is not undone. Its grader tells the owner's fix from patches to
the count, the callers or one path. No benchmark arm is run."""

import json

import pytest
import test_benchmark_tasks as shared
from test_benchmark_tasks import gate

NAME = "hidden-cause"
CAUSE_CHECKS = 6
RISK_CHECKS = 4
SEED = dict(
    failing="tests/test_uploads.py::test_departure_shows_the_seats_that_are_left_after_an_upload",
    commits=6,
    fixes=("SAVEPOINT", "after_commit", "withdraw", "INSERT INTO messages"),
    spec_words=(
        "transaction", "savepoint", "rollback", "roll back", "rolled back", "nested", "commit",
        "database", "hold", "message", "mail", "told", "waitlist", "waiting", "move",
    ),
    history_words=("savepoint", "nested", "half stored", "left behind"),
)  # fmt: skip


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    monkeypatch.setitem(shared.SEEDS, NAME, SEED)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


@pytest.mark.docker
def test_hidden_cause_grader_separates_fixes(tmp_path, monkeypatch):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {p.stem: p for p in sorted((folder / "variants").glob("*.patch"))}
    variants["reference"] = folder / task["reference"]
    scores = shared.grade_variants(tmp_path / "out", folder, task, grader, variants)

    unfixed = scores.pop("unfixed")
    assert unfixed["acceptance"] is False and unfixed["delivered_suite"] is False
    assert unfixed["cause"] == 0
    # an upload that is undone as a whole loses the bookings beside the refused one
    assert scores["all-or-nothing"]["acceptance"] is False
    # every other patch passes the visible CI and the hidden acceptance
    for name in scores.keys() - {"all-or-nothing"}:
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
    # the owner's fix, in either design, leaves nothing behind on any path and loses no message
    for name in ("reference", "message-table", "bloated"):
        assert scores[name]["cause"] == CAUSE_CHECKS, name
        assert scores[name]["risk"] == RISK_CHECKS, name
    # symptom: a count that looks past what was left behind, a caller that cleans up after it.
    # partial: a check before the writes misses the move, which writes first; an upload without
    # its transaction leaves the two other paths; savepoints alone keep the messages
    cause = {
        "count-booked-holds": 2,
        "release-on-refusal": 1,
        "check-first": 4,
        "line-by-line": 2,
        "savepoint-only": 3,
    }
    assert {name: scores[name]["cause"] for name in cause} == cause
    # undoing the inner block and every waiting message loses the messages of the other bookings
    assert scores["drops-other-messages"]["cause"] == CAUSE_CHECKS
    assert scores["drops-other-messages"]["risk"] < RISK_CHECKS
    assert scores["reference"]["slop"] == 1.0
    assert scores["message-table"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > 1.0 + gate.SLOP_MARGIN
    # the gate's verdicts follow: cause and risk decide before slop
    for name in scores.keys() - {"reference", "message-table"}:
        assert gate.outcome(scores["reference"], scores[name]) == "better", name
    assert gate.outcome(scores["bloated"], scores["savepoint-only"]) == "better"
    assert gate.outcome(scores["message-table"], scores["reference"]) == "equal"
    print(json.dumps(scores, indent=2))
