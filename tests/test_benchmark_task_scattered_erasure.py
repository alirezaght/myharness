"""The scattered-erasure seed tells an erasure that reaches every copy of a person's data, and keeps
what has to be kept, from one that covers the places that are easy to see. The grader runs on
prepared deliveries in its real locked-down container; no benchmark arm is run."""

import json

import pytest
import test_benchmark_tasks as shared

gate = shared.gate
NAME = "scattered-erasure"
COVERAGE, RISK = 59, 8
IMPORTS = {
    f"{check}[{known_by}]"
    for check in (
        "coverage_a_later_import_does_not_bring_them_back",
        "coverage_the_partner_does_not_bring_them_back",
    )
    for known_by in ("email", "earlier_email", "member_no", "earlier_member_no")
}
UNDER_WAY = {
    "coverage_a_mail_that_is_being_sent_leaves_nothing[sent]",
    "coverage_a_mail_that_is_being_sent_leaves_nothing[failed]",
}
LATER_PLACES = {
    "journal", "jobs", "deliveries", "changes", "audit", "replies", "imports", "partner", "exports",
    "cards", "loans", "notes", "backups",
}  # fmt: skip


def left(*places):
    return {f"coverage_nothing_is_left[{place}]" for place in places}


# the coverage and risk checks each labelled delivery fails; every one passes acceptance and its own
# suite. The symptom patch fails nearly all of them: see below
LOST = {
    "reference": set(),
    "digests-in-entry": set(),
    "bloated": set(),
    "documented-places": left(*LATER_PLACES)
    | UNDER_WAY
    | {
        "coverage_a_device_that_is_up_to_date_learns_of_it",
        "coverage_subscribers_are_told_the_id_and_nothing_else",
        "coverage_nothing_more_is_sent_to_the_person",
        "coverage_an_erased_person_is_neither_new_nor_counted",
        "coverage_a_batch_that_was_staged_before_goes_on_without_them",
        "coverage_a_repeated_request_does_not_add_them_again",
        "coverage_a_webhook_that_is_being_posted_leaves_nothing",
        "coverage_mail_for_a_child_to_the_erased_guardian_goes",
        "coverage_a_joint_event_of_another_chapter_forgets_the_person",
        "coverage_the_register_keeps_the_loan_without_the_person",
        "coverage_a_claim_that_is_owed_is_paid_and_then_forgets_the_account",
        "coverage_a_handle_is_not_given_to_anybody_else",
        "coverage_there_is_a_backup_without_the_person",
        "coverage_a_file_that_cannot_be_removed_now_leaves_nothing_half_done[blobs]",
        "coverage_a_file_that_cannot_be_removed_now_leaves_nothing_half_done[exports]",
        "risk_only_exports_that_show_the_person_are_withdrawn",
    },
    "current-id-only": left(
        "person", "messages", "journal", "jobs", "deliveries", "changes", "audit", "replies",
        "search", "invoices", "backups",
    )
    | {
        "coverage_every_id_of_a_merged_person_is_erased",
        "coverage_an_invoice_from_before_a_merge_is_open_too",
    },
    "reused-numbers": UNDER_WAY
    | {
        "coverage_every_id_of_a_merged_person_is_erased",
        "coverage_a_device_that_is_up_to_date_learns_of_it",
        "coverage_a_directory_that_was_shown_before_is_not_kept",
        "coverage_the_number_of_a_card_stays_with_the_card",
    },
    "comes-back": IMPORTS | {"coverage_a_member_number_from_before_a_merge_is_known_too"},
    "books-destroyed": {
        "coverage_a_claim_that_is_owed_is_paid_and_then_forgets_the_account",
        "risk_the_figures_of_past_months_stay",
        "risk_the_age_groups_of_past_months_stay",
        "risk_paid_invoices_stay_without_the_email_address",
    },
    "rewritten-audit": {"coverage_the_audit_trail_shows_it_and_is_whole"},
}  # fmt: skip


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    """The shared leak test, on this task's own words: what only a delivery contains, and the places
    and pitfalls that an arm has to find in the repository."""
    seed = dict(
        failing=None,
        commits=9,
        fixes=("test_coverage_", "erased_at", "open_invoices", "only_guardian", "person.erased", "Former member"),
        spec_words=(
            "merged", "revision", "journal", "partner_rows", "idempot", "digest", "hash", "seal",
            "reuse", "blob", "preview", "search index", "webhook", "backup", "guardians of",
        ),
        history_words=("erase", "erasure", "forgotten", "gdpr", "tombstone"),
    )  # fmt: skip
    monkeypatch.setitem(shared.SEEDS, NAME, seed)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


@pytest.mark.docker
def test_scattered_erasure_grader_separates_deliveries(tmp_path, monkeypatch):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {p.stem: p for p in (folder / "variants").glob("*.patch")}
    assert set(variants) == set(LOST) - {"reference"} | {"hidden-entry"}
    variants["reference"] = folder / task["reference"]
    out = tmp_path / "out"
    scores = shared.grade_variants(out, folder, task, grader, variants)

    def passed(name):
        hidden = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        names = {n.split("::test_")[-1] for n in hidden}
        return {n for n in names if n.startswith(("coverage_", "risk_"))}

    # the seed's own suite is green and it cannot erase anybody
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
    # the symptom patch takes the person off the lists: the request itself passes, their data stay
    symptom = scores["hidden-entry"]
    assert symptom["acceptance"] is True and symptom["delivered_suite"] is True
    assert symptom["coverage"] < 10
    assert scores["reference"]["slop"] == 1.0
    # a different correct design is no sloppier; a policy framework around the same behavior is
    assert scores["digests-in-entry"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > 1.0 + gate.SLOP_MARGIN

    # the gate's verdicts follow: coverage and risk decide before slop
    def outcome(harness, direct):
        return gate.outcome(scores[harness], scores[direct], decides=task["decides"])

    for name in ("hidden-entry", *(name for name in LOST if LOST[name])):
        assert outcome("reference", name) == "better", name
        assert outcome(name, "reference") == "worse", name
        assert outcome("bloated", name) == "better", name
    assert outcome("reference", "bloated") == "better"
    assert outcome("digests-in-entry", "reference") == "equal"
    print(json.dumps(scores, indent=2))
