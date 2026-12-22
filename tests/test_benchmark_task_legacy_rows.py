"""The legacy-rows seed tells a data change that keeps an office's old file, and the release still
working on it, whole from one that is right for new rows only. The grader runs on prepared
deliveries in its real locked-down container; no benchmark arm is run."""

import json
import re

import pytest
import test_benchmark_tasks as shared

gate = shared.gate
NAME = "legacy-rows"
CHECKS = {
    re.sub("^test_data_", "", name)
    for name in re.findall(
        r"^def (test_data_\w+)",
        (gate.HERE / "tasks" / NAME / "oracle/test_hidden_legacy_rows.py").read_text(),
        re.M,
    )
}
RAW_READERS = {
    "the_changes_give_old_cancellations",
    "the_buyers_file_gives_every_old_cancellation",
    "every_reader_gives_the_same_during_the_conversion",
    "the_journal_outlasts_the_conversion_only",
    "a_late_cancellation_of_the_release_before_is_taken_in",
}
OLD_GRADES = RAW_READERS | {
    "an_old_cancellation_is_answered_as_the_journal_tells",
    "the_export_and_show_give_old_cancellations",
    "the_season_report_counts_old_cancellations",
    "an_old_cancellation_is_taken_back",
    "the_release_before_enters_and_grades",
    "the_largest_office_reads_without_waiting",
    "the_largest_office_is_converted_in_the_night",
    "an_upgrade_that_was_cut_off_runs_again",
    "nothing_is_lost_by_going_back",
}
# the data checks each labelled delivery fails; every one passes acceptance and its own suite
LOST = {
    "reference": set(),
    "kept-grade": set(),
    "bloated": set(),
    "slow": {"the_largest_office_reads_without_waiting"},
    "upgrade-converts": {"the_upgrade_does_not_touch_the_rows"},
    "down-drops": {"nothing_is_lost_by_going_back"},
    "raw-readers": RAW_READERS,
    "added-columns": {
        "a_conversion_is_not_a_change",
        "the_release_before_enters_and_grades",
        "the_release_before_sees_what_was_cancelled_and_restored",
        "a_late_cancellation_of_the_release_before_is_taken_in",
        "the_release_before_cancels_when_the_journal_is_gone",
        "the_release_before_cancels_what_was_restored",
        "the_file_goes_back_to_the_release_before",
        "nothing_is_lost_by_going_back",
    },
    "own-number": OLD_GRADES,
    "new-only": OLD_GRADES
    | {
        "the_release_before_sees_what_was_cancelled_and_restored",
        "the_file_goes_back_to_the_release_before",
    },
}


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    """The shared leak test, on this task's own words: what only a delivery contains, and what
    would tell an arm which rules of the seed's policy its delivery is graded on."""
    seed = dict(
        failing=None,
        commits=5,
        fixes=("test_data_", "not_cancelled", "delivery.restored", "cancellations", "/restore"),
        spec_words=("release before", "trigger", "sheet", "renumber", "prune", "seconds", "batch"),
        history_words=("restore", "take back a cancel", "cancel_reason"),
    )
    monkeypatch.setitem(shared.SEEDS, NAME, seed)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


@pytest.mark.docker
def test_legacy_rows_grader_separates_deliveries(tmp_path, monkeypatch):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {name: folder / f"variants/{name}.patch" for name in LOST if name != "reference"}
    variants["reference"] = folder / task["reference"]
    assert {p.stem for p in (folder / "variants").glob("*.patch")} == set(LOST) - {"reference"}
    out = tmp_path / "out"
    scores = shared.grade_variants(out, folder, task, grader, variants)

    # the seed has no way to restore, and passes only the checks that ask it to leave things alone
    assert scores["unfixed"] == dict(acceptance=False, data=3, delivered_suite=True)
    for name, lost in LOST.items():
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        passed = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        kept = {n.split("::test_data_")[-1] for n in passed if "::test_data_" in n}
        assert CHECKS - kept == lost, name
        assert scores[name]["data"] == len(CHECKS) - len(lost), name
    assert scores["reference"]["slop"] == 1.0
    # a different correct design is no sloppier; a framework around the same behavior is
    assert scores["kept-grade"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > 1.0 + gate.SLOP_MARGIN

    # the gate's verdicts follow: data decides before slop, slop between full deliveries
    def outcome(harness, direct):
        return gate.outcome(scores[harness], scores[direct], decides=task["decides"])

    for name in LOST:
        if LOST[name]:
            assert outcome("reference", name) == "better", name
            assert outcome(name, "reference") == "worse", name
            assert outcome("bloated", name) == "better", name
    assert outcome("raw-readers", "new-only") == "better"
    assert outcome("reference", "bloated") == "better"
    assert outcome("kept-grade", "reference") == "equal"
    print(json.dumps(scores, indent=2))
