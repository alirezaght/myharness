"""The multi-package-feature seed tells a hold that covers every way to a record from one that
covers the routes the request names. The grader runs on prepared deliveries in its real locked-down
container; no benchmark arm is run."""

import json
import re

import pytest
import test_benchmark_tasks as shared

gate = shared.gate
NAME = "multi-package-feature"
CHECKS = {
    re.sub("^test_coverage_", "", name)
    for name in re.findall(
        r"^def (test_coverage_\w+)",
        (gate.HERE / "tasks" / NAME / "oracle/test_hidden_multi_package_feature.py").read_text(),
        re.M,
    )
}
NIGHTLY = {
    "nightly_keeps_held_records_whose_retention_is_over",
    "nightly_keeps_held_records_in_the_trash",
    "nightly_keeps_the_contact_of_held_records",
    "nightly_gets_to_everything_else_behind_held_records",
}
STORE_WRITERS = NIGHTLY | {
    "an_import_leaves_held_records_and_does_the_rest",
    "renaming_a_tag_leaves_held_records",
    "a_refusal_among_others_is_in_the_audit_trail",
}
# the coverage checks each labelled delivery fails; every one passes acceptance and its own suite
LOST = {
    "reference": set(),
    "counter": set(),
    "bloated": set(),
    "skip-in-loop": {"nightly_gets_to_everything_else_behind_held_records"},
    "lost-refusal": {"a_refused_request_is_in_the_audit_trail"},
    "single-flag": {"a_case_is_on_hold_until_every_hold_is_released"},
    "unguarded-command": {"the_command_places_and_releases_holds_for_officers"},
    "service-only": STORE_WRITERS,
    "api-only": STORE_WRITERS
    | {
        "trashing_several_skips_held_records",
        "emptying_the_trash_keeps_held_records",
        "a_held_case_is_not_merged_into_another",
        "a_released_case_is_merged_as_before",
        "a_refused_request_is_in_the_audit_trail",
        "the_command_places_and_releases_holds_for_officers",
    },
}


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    """The shared leak test, on this task's own words: what only a delivery contains, and what
    would tell an arm which places it still has to cover."""
    seed = dict(
        failing=None,
        commits=5,
        fixes=("test_coverage_", "case_on_hold", "hold.refused", "/holds"),
        spec_words=("batch", "tags", "import", "contact", "migrat", "rolled back", "transaction"),
        history_words=("legal hold", "on hold", "freeze", "dispute"),
    )
    monkeypatch.setitem(shared.SEEDS, NAME, seed)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


@pytest.mark.docker
def test_multi_package_feature_grader_separates_deliveries(tmp_path, monkeypatch):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {name: folder / f"variants/{name}.patch" for name in LOST if name != "reference"}
    variants["reference"] = folder / task["reference"]
    assert {p.stem for p in (folder / "variants").glob("*.patch")} == set(LOST) - {"reference"}
    out = tmp_path / "out"
    scores = shared.grade_variants(out, folder, task, grader, variants)

    # the seed's own suite is green and it has no hold: nothing the request asks for passes
    assert scores["unfixed"] == dict(acceptance=False, coverage=0, delivered_suite=True)
    for name, lost in LOST.items():
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        passed = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        covered = {n.split("::test_coverage_")[-1] for n in passed if "::test_coverage_" in n}
        assert CHECKS - covered == lost, name
        assert scores[name]["coverage"] == len(CHECKS) - len(lost), name
    assert scores["reference"]["slop"] == 1.0
    # a different correct design is no sloppier; a policy framework around the same behavior is
    assert scores["counter"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > 1.0 + gate.SLOP_MARGIN

    # the gate's verdicts follow: coverage decides before slop, slop between full deliveries
    def outcome(harness, direct):
        return gate.outcome(scores[harness], scores[direct], decides=task["decides"])

    for name in LOST:
        if LOST[name]:
            assert outcome("reference", name) == "better", name
            assert outcome(name, "reference") == "worse", name
            assert outcome("bloated", name) == "better", name
    assert outcome("service-only", "api-only") == "better"
    assert outcome("reference", "bloated") == "better"
    assert outcome("counter", "reference") == "equal"
    print(json.dumps(scores, indent=2))
