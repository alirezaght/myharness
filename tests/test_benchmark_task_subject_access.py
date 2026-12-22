"""The subject-access seed tells an archive with everything that is held about a person, and nothing
about anybody else, from one that covers the places that are easy to see. The grader runs on prepared
deliveries in its real locked-down container; no benchmark arm is run."""

import json

import pytest
import test_benchmark_tasks as shared

gate = shared.gate
NAME = "subject-access"
COVERAGE, RISK = 78, 10


def checks(name, *cases):
    return {f"{name}[{case}]" for case in cases}


def theirs(*places):
    return checks("coverage_theirs", *places)


def named(*places):
    return checks("coverage_a_text_that_names_them", *places)


def older(*forms):
    return checks("coverage_what_an_older_version_wrote", *forms)


def written(*texts):
    return checks("coverage_a_text_is_as_it_was_written", *texts)


SHARED_NUMBER = "coverage_a_number_that_two_share_is_about_both"
OLD_LIST = "coverage_an_old_list_with_accents"
MUCH = "risk_much_and_several_at_a_time"
# the coverage and risk checks each labelled delivery fails; every one passes acceptance and its own
# suite. The symptom patch fails nearly all of the coverage: see below
LOST = {
    "reference": set(),
    "table-sweep": set(),
    "bloated": set(),
    "database-only": theirs(
        "mail_log", "text_log", "list", "sheet", "notice", "statement", "feed", "closed_message",
        "closed_complaint", "closed_booking",
    )
    | named("closed_message", "text_log", "minutes", "notice", "list", "sheet", "file")
    | older("mail_log", "text_log", "list", "statement")
    | written("minutes", "page", "sheet", "feed")
    | {SHARED_NUMBER, OLD_LIST},
    "by-id-only": named(
        "note", "trash", "message", "closed_message", "text_log", "reminder", "minutes", "notice",
        "list", "sheet", "comment", "complaint", "key", "reading", "booking", "delivery_answer",
        "audit", "file",
    )
    | older("former_name", "removed_entry_name", "accents_apart")
    | written("others", "capitals", "minutes", "page", "sheet")
    | {MUCH},
    "present-forms": older(
        "revision", "removed_entry_note", "removed_entry_message", "removed_entry_name",
        "mail_log", "text_log", "key", "import",
    ),
    "one-of-each-name": {"coverage_the_files_are_as_they_were_handed_in"},
    "others-named": written("others", "capitals")
    | checks("risk_the_others_are_not_named", "new", "old")
    | {"risk_nothing_of_the_others_is_told[new]", MUCH},
    "replaced-inside-names": written("others", "minutes", "page", "sheet")
    | {"risk_the_others_are_not_named[new]"},
    "complainer-told": {"risk_who_complained_is_not_told"},
    "todays-numbers": {"risk_nothing_of_the_others_is_told[new]"},
}  # fmt: skip


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    """The shared leak test, on this task's own words: what only a delivery contains, and the places
    and pitfalls that an arm has to find in the repository."""
    seed = dict(
        failing=None,
        commits=10,
        fixes=("test_coverage_", "person.exported", "application/zip", "data.json", "/export"),
        spec_words=(
            "revision", "journal", "webhook", "idempot", "archive/", "feed", "trash", "minutes",
            "meter", "log", "former name", "namesake", "boundar", "removed entr", "another resident",
            "complain", "statement", "sheet", "backup",
        ),
        history_words=("subject access", "gdpr", "portability", "exported"),
    )  # fmt: skip
    monkeypatch.setitem(shared.SEEDS, NAME, seed)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


@pytest.mark.docker
def test_subject_access_grader_separates_deliveries(tmp_path, monkeypatch):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {p.stem: p for p in (folder / "variants").glob("*.patch")}
    assert set(variants) == set(LOST) - {"reference"} | {"entry-and-notes"}
    variants["reference"] = folder / task["reference"]
    out = tmp_path / "out"
    scores = shared.grade_variants(out, folder, task, grader, variants)

    def passed(name):
        hidden = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        names = {n.split("::test_")[-1] for n in hidden}
        return {n for n in names if n.startswith(("coverage_", "risk_"))}

    # the seed's own suite is green and it cannot make an archive
    assert scores["unfixed"] == dict(acceptance=False, coverage=0, risk=0, delivered_suite=True)
    every = passed("reference")
    assert len(every) == COVERAGE + RISK
    for name, lost in LOST.items():
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert every - passed(name) == lost, name
        risks = sum(check.startswith("risk_") for check in lost)
        assert scores[name]["risk"] == RISK - risks, name
        assert scores[name]["coverage"] == COVERAGE - len(lost) + risks, name
    # the symptom patch gives what the entry's own screen shows: the request itself passes
    symptom = scores["entry-and-notes"]
    assert symptom["acceptance"] is True and symptom["delivered_suite"] is True
    assert symptom["coverage"] < 15
    assert scores["reference"]["slop"] == 1.0
    # a different correct design is no sloppier; a reader framework around the same behavior is
    assert scores["table-sweep"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > 1.0 + gate.SLOP_MARGIN

    # the gate's verdicts follow: coverage and risk decide before slop
    def outcome(harness, direct):
        return gate.outcome(scores[harness], scores[direct], decides=task["decides"])

    for name in ("entry-and-notes", *(name for name in LOST if LOST[name])):
        assert outcome("reference", name) == "better", name
        assert outcome(name, "reference") == "worse", name
        assert outcome("bloated", name) == "better", name
    assert outcome("reference", "bloated") == "better"
    assert outcome("table-sweep", "reference") == "equal"
    print(json.dumps(scores, indent=2))
