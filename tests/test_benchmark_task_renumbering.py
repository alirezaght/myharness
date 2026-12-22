"""The renumbering seed tells a conversion that reaches every stored copy of a number, in the shape that
the copy has, from one that covers what is easy to see. The grader runs on prepared deliveries in its real
locked-down container; no benchmark arm is run."""

import json

import pytest
import test_benchmark_tasks as shared

gate = shared.gate
NAME = "renumbering"
COVERAGE, RISK = 73, 19


def left(*places):
    return {f"coverage_nothing_old_is_left[{place}]" for place in places}


REFERENCE_OF_CUSTOMER = "risk_the_customers_reference_stays[changes and webhooks]"
LOST = {
    "reference": set(),
    "old-number-column": set(),
    "bloated": set(),
    "current-shapes": left("log of 0.4", "revisions of 0.4", "mails of 0.4", "journal of 0.4"),
    "database-only": left(
        "slips", "scans", "mails of 0.4", "journal", "journal of 0.4", "archive", "exports", "pages"
    )
    | {
        "coverage_an_export_can_be_fetched_and_has_its_checksum",
        "coverage_the_trail_says_that_an_archived_one_was_renamed",
        "coverage_a_stocktake_says_the_new_numbers[stocktake of 0.4]",
    },
    "raw-text": left("log of 0.4", "imports", "jobs")
    | {
        REFERENCE_OF_CUSTOMER,
        "risk_the_customers_reference_stays[history]",
        "risk_the_customers_reference_in_imports_and_the_archive_stays",
    },
    "shared-by-depots": left("log of 0.4", "revisions of 0.4", "revisions", "notes")
    | {
        REFERENCE_OF_CUSTOMER,
        "coverage_the_photos_are_found",
        "coverage_work_that_waited_goes_out_with_the_new_number",
    },
    "stale-hashes": {
        "coverage_every_signature_is_right",
        "coverage_an_export_can_be_fetched_and_has_its_checksum",
        "coverage_labels_can_be_printed_again",
        "coverage_the_photos_are_found",
        "coverage_a_scan_that_is_sent_again_is_written_once",
        "coverage_work_that_waited_goes_out_with_the_new_number",
        "coverage_a_webhook_that_failed_meanwhile_is_signed_rightly",
    },
    "rewritten-audit": {
        "coverage_the_trail_is_found_by_every_name",
        "coverage_the_trail_says_that_an_archived_one_was_renamed",
        "risk_the_audit_trail_is_whole_and_only_added_to",
    },
    "one-transaction": {
        "risk_requests_get_through_between_the_batches",
        "risk_the_power_may_go_in_any_batch",
    },
}  # fmt: skip


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    """The shared leak test, on this task's own words: what only a delivery contains, and the places
    and pitfalls that an arm has to find in the repository."""
    seed = dict(
        failing=None,
        commits=9,
        fixes=("test_coverage_", "CN-20", "former_numbers", "life.py"),
        spec_words=(
            "watchlist", "journal", "scan", "slip", "archive", "export", "import", "idempot", "invoice",
            "audit", "seal", "checksum", "signature", "json", "gzip", "base64", "packed", "0.4", "newline",
            "photo", "stocktake", "digest", "hash", "customer_ref", "reference", "backup", "cache", "board", "device", "handover", "previous release",
        ),
        history_words=("renumber", "CN-", "carriers' association", "new number"),
    )  # fmt: skip
    monkeypatch.setitem(shared.SEEDS, NAME, seed)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


@pytest.mark.docker
def test_renumbering_grader_separates_deliveries(tmp_path, monkeypatch):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {p.stem: p for p in (folder / "variants").glob("*.patch")}
    assert set(variants) == set(LOST) - {"reference"} | {"answers-only"}
    variants["reference"] = folder / task["reference"]
    out = tmp_path / "out"
    scores = shared.grade_variants(out, folder, task, grader, variants)

    def passed(name):
        hidden = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        names = {n.split("::test_")[-1] for n in hidden}
        return {n for n in names if n.startswith(("coverage_", "risk_"))}

    # the seed's own suite is green, and it knows no new number
    unfixed = scores["unfixed"]
    assert unfixed["acceptance"] is False and unfixed["delivered_suite"] is True
    assert unfixed["coverage"] < 10
    every = passed("reference")
    assert len(every) == COVERAGE + RISK
    for name, lost in LOST.items():
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert every - passed(name) == lost, name
        risks = sum(check.startswith("risk_") for check in lost)
        assert scores[name]["risk"] == RISK - risks, name
        assert scores[name]["coverage"] == COVERAGE - len(lost) + risks, name
    # the symptom patch shows new numbers to whoever asks: the request itself passes, the copies stay
    symptom = scores["answers-only"]
    assert symptom["acceptance"] is True and symptom["delivered_suite"] is True
    assert symptom["coverage"] < COVERAGE / 2
    assert scores["reference"]["slop"] == 1.0
    # a different correct design is no sloppier; a framework around the same behavior is
    assert scores["old-number-column"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > 1.0 + gate.SLOP_MARGIN

    # the gate's verdicts follow: coverage and risk decide before slop
    def outcome(harness, direct):
        return gate.outcome(scores[harness], scores[direct], decides=task["decides"])

    for name in ("answers-only", *(name for name in LOST if LOST[name])):
        assert outcome("reference", name) == "better", name
        assert outcome(name, "reference") == "worse", name
        assert outcome("bloated", name) == "better", name
    assert outcome("reference", "bloated") == "better"
    assert outcome("old-number-column", "reference") == "equal"
    print(json.dumps(scores, indent=2))
